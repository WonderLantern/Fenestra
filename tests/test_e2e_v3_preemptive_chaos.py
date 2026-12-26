"""CI test suite for Engine 3D: instruction-quantum preemptive Unicorn ARM64 chaos & race convergence.

Exercises standalone zero-firmware (`--synthetic`) full-binary PIE builds (`0x401fd000` Frozen Card
Loader + `BOOT.BIN` + `P_<TAG6>.BIN` + ABI-1 EL0 / ABI-2 Native Resident `.wlm` + FNOR `.nor`) across
all 5 camera targets (`zr-c110`, `zr-c200`, `z9-c532`, `z9-c533`, `z63-c201`) under randomized
17..257-instruction quantum preemption with hardware `CLREX` exclusive-monitor clearing, lower-EL
`fx_port_private_irq` (`VBAR_EL1 + 0x480`) continuation preemptions, OOM & Card I/O fault injection,
and concurrent `SHUTDOWN -> mid-stop SHUTDOWN_CANCEL -> resume -> SHUTDOWN` thrashing.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))
if str(ROOT / 'emulation') not in sys.path:
    sys.path.insert(0, str(ROOT / 'emulation'))

import platform_profiles as pp
import run_binary_chaos_preempt as chaos


class PreemptiveBinaryChaosTests(unittest.TestCase):
    report: dict = {}
    tmp_ctx: tempfile.TemporaryDirectory | None = None

    @classmethod
    def setUpClass(cls) -> None:
        seed_spec = os.environ.get('FENESTRA_CHAOS_SEEDS', '4').strip() or '4'
        seeds = chaos.parse_seed_spec(seed_spec)
        jobs = min(16, os.cpu_count() or 1)
        cls.tmp_ctx = tempfile.TemporaryDirectory(
            prefix='fx_chaos_ut_',
            dir=chaos.e2e._default_tmp_root(),
        )
        cls.report = chaos.run_chaos_campaign(
            synthetic=True,
            seeds_per_target=seeds,
            require_all_targets=True,
            jobs=jobs,
            work_dir=Path(cls.tmp_ctx.name),
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if cls.tmp_ctx is not None:
            cls.tmp_ctx.cleanup()
            cls.tmp_ctx = None

    def test_planted_race_negative_and_clrex_positive_controls(self) -> None:
        st = self.report['planted_race_self_test']
        self.assertTrue(st['passed'])
        expected = st['expected_increments']
        self.assertGreater(expected, 0)
        # Negative control A: non-atomic RMW counter MUST lose updates under preemption
        self.assertGreater(st['planted_nonatomic_lost_updates'], 0)
        self.assertLess(st['planted_nonatomic_counter'], expected)
        # Positive control B: atomic LDAXR/STLXR preserves exact count despite real CLREX retries
        self.assertEqual(st['atomic_ldaxr_stlxr_counter'], expected)
        self.assertGreater(st['clrex_induced_stlxr_retries'], 0)
        # Negative/Positive control C: unlocked multi-word tears; blocking RTOS mutex prevents tearing
        self.assertGreater(st['planted_broken_lock_torn_reads'], 0)
        self.assertEqual(st['mutex_protected_torn_reads'], 0)
        self.assertGreater(st['mutex_contentions_observed'], 0)
        self.assertEqual(st['event_wait_timeout_rc'], (-50) & 0xFFFFFFFFFFFFFFFF)
        self.assertGreater(st['total_clrex_executed'], 50)

    def test_seed_spec_parser(self) -> None:
        self.assertEqual(chaos.parse_seed_spec('4'), [0, 1, 2, 3])
        self.assertEqual(chaos.parse_seed_spec('2..5'), [2, 3, 4, 5])
        self.assertEqual(chaos.parse_seed_spec('7-9'), [7, 8, 9])
        self.assertEqual(chaos.parse_seed_spec('1, 4, 8'), [1, 4, 8])
        with self.assertRaises(ValueError):
            chaos.parse_seed_spec('0')

    def test_deadlock_detector_catches_recursive_and_cyclic_locks(self) -> None:
        assert self.tmp_ctx is not None
        base_tmp = Path(self.tmp_ctx.name)
        arts = chaos.e2e.build_synthetic_artifacts(
            'zr-c110', base_tmp / 'core', base_tmp / 'dl_probe_zr',
        )
        vm = chaos.PreemptiveChaosUnicornVM(arts, seed=99)
        t_a = vm.spawn_thread(name='dl_a', entry=chaos.HALT_ADDR)
        t_b = vm.spawn_thread(name='dl_b', entry=chaos.HALT_ADDR)

        # 1. Same-thread recursive GUI_MUTEX acquisition MUST raise DeadlockError
        vm._cur_thread = t_a
        self.assertTrue(vm._acquire_blocking_mutex(('gui', 0xA03000000), allow_recursive=False))
        with self.assertRaises(chaos.DeadlockError):
            vm._acquire_blocking_mutex(('gui', 0xA03000000), allow_recursive=False)

        # 2. Two-thread lock-order inversion cycle (t_a holds M1 & wants M2; t_b holds M2 & wants M1)
        vm._cur_thread = t_b
        self.assertTrue(vm._acquire_blocking_mutex(('rtos_mtx', 2), allow_recursive=False))
        self.assertFalse(vm._acquire_blocking_mutex(('gui', 0xA03000000), allow_recursive=False))
        vm._cur_thread = t_a
        with self.assertRaises(chaos.DeadlockError):
            vm._acquire_blocking_mutex(('rtos_mtx', 2), allow_recursive=False)

    def test_shutdown_100pct_oom_still_revokes_nor_override(self) -> None:
        assert self.tmp_ctx is not None
        base_tmp = Path(self.tmp_ctx.name)
        oom_dir = base_tmp / 'oom_nor_zr200'
        arts = chaos.e2e.build_synthetic_artifacts('zr-c200', base_tmp / 'core', oom_dir)
        bundle = chaos.prepare_target_chaos_bundle(arts, oom_dir)
        vm = chaos.PreemptiveChaosUnicornVM(arts, seed=1001, quanta_range=(17, 257))
        for cpath, cbytes in bundle['card_files'].items():
            vm.seed_card_file(cpath, cbytes)

        msg_va = chaos.CHAOS_SCRATCH_VA
        vm.uc.mem_write(msg_va, b'\x00' * 64)
        vm._w32(msg_va + 32, vm.port['EVT_CREATE_2ND'])
        sysc_t = vm.spawn_thread(name='sysc', entry=vm.boot_site, arg0=msg_va, arg1=0)
        vm.run_preemptive_scheduler(stop_predicate=lambda: sysc_t['done'], max_quanta=200_000, el0_irq_prob=0.0)

        vm._w64(vm.port['PAGE_ROOTS'] + 2 * 8, chaos.PAGE_ARRAY_BASE)
        vm.uc.mem_write(msg_va, b'\x00' * 64)
        vm._w32(msg_va + 32, vm.port['EVT_APP_READY'])
        vm.reset_thread_call(sysc_t, vm.boot_site, msg_va, 0)
        vm.run_preemptive_scheduler(
            stop_predicate=lambda: sysc_t['done'] and vm._r32(chaos.CHAOS_SHM_VA + 4) == 1,
            max_quanta=80_000,
            el0_irq_prob=0.25,
        )

        nor_ptr_site = vm.info['resource']['site']
        chk_t = vm.spawn_thread(name='nor_chk', entry=nor_ptr_site, arg0=1)
        vm.run_preemptive_scheduler(stop_predicate=lambda: chk_t['done'], max_quanta=5_000, el0_irq_prob=0.0)
        active_ptr = chk_t['regs'][vm._a64.UC_ARM64_REG_X0]
        self.assertNotEqual(active_ptr, vm.nor_res1_cache_va)
        self.assertEqual(bytes(vm.uc.mem_read(active_ptr, 16)), bundle['wlms']['nor_replacement'])

        # Force 100% permanent HEAP_ALLOCATE OOM throughout EVT_SHUTDOWN teardown!
        vm.chaos_faults_armed = True
        vm.oom_prob = 1.0
        vm.uc.mem_write(msg_va, b'\x00' * 64)
        vm._w32(msg_va + 32, vm.port['EVT_SHUTDOWN'])
        vm.reset_thread_call(sysc_t, vm.boot_site, msg_va, 0)
        vm.run_preemptive_scheduler(stop_predicate=lambda: sysc_t['done'], max_quanta=100_000, el0_irq_prob=0.25)

        vm.reset_thread_call(chk_t, nor_ptr_site, 1)
        vm.run_preemptive_scheduler(stop_predicate=lambda: chk_t['done'], max_quanta=5_000, el0_irq_prob=0.0)
        revoked_ptr = chk_t['regs'][vm._a64.UC_ARM64_REG_X0]
        self.assertEqual(revoked_ptr, vm.nor_res1_cache_va)
        self.assertNotIn('A:\\FENESTRA\\B_3816AE.FLG', vm.card_files)

    def test_all_five_targets_preemptive_chaos_and_shutdown_cancel(self) -> None:
        self.assertEqual(self.report['schema'], 'fenestra.preemptive-chaos-report/v1')
        self.assertEqual(self.report['mode'], 'synthetic-zero-firmware')
        self.assertFalse(self.report['physical_qualified'])
        self.assertEqual(self.report['quantum_instructions'], [17, 257])

        expected_targets = sorted(pp.PROFILES, key=lambda k: pp.PROFILES[k].get('order', 999))
        self.assertEqual(list(self.report['targets'].keys()), expected_targets)
        self.assertEqual(self.report['summary']['total_failed'], 0)
        self.assertGreaterEqual(self.report['summary']['total_target_seed_runs'], 20)

        for target, trep in self.report['targets'].items():
            with self.subTest(target=target):
                self.assertGreaterEqual(trep['seeds_executed'], 4)
                self.assertEqual(trep['seeds_passed'], trep['seeds_executed'])
                tot = trep['totals']
                self.assertGreater(tot['context_switches'], 1_000)
                self.assertGreaterEqual(tot['clrex_executed'], tot['context_switches'])
                self.assertGreater(tot['el0_eret_entries'], 20)
                self.assertGreater(tot['el0_irq_preemptions'], 0)
                self.assertGreater(tot['broker_published'], 0)
                self.assertGreater(tot['broker_acquired'], 0)
                self.assertGreater(tot['v2_ui_updates'], 0)
                self.assertGreater(tot['v2_doc_commits'], 0)
                self.assertGreater(tot['scene_submits'], 0)
                self.assertGreater(tot['scene_draws'], 0)
                self.assertGreater(tot['ptp_roundtrips'], 0)
                self.assertGreater(tot['nvm_nor_cycles'], 0)
                self.assertGreater(tot['injected_oom'], 0)
                self.assertGreater(tot['injected_card_io_errors'], 0)

        md = chaos.render_chaos_markdown(self.report)
        self.assertIn('Fenestra v3 Preemptive Unicorn ARM64 Chaos', md)
        for target in expected_targets:
            self.assertIn(f'`{target}`', md)


if __name__ == '__main__':
    unittest.main()
