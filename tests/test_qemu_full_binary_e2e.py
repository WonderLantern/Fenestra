"""4-core ARMv8-A EL1/EL0 SMP QEMU (-M virt) full-binary E2E regression suite.

Executes unmodified production AArch64 Fenestra v3 binaries (Frozen Card Loader
at 0x401fd000 + BOOT.BIN + P_<TAG6>.BIN + ABI-1 EL0 .wlm + ABI-2 SMP Resident
.wlm + external FNOR .nor SOLID shadow-page remap) across all 5 registered
EXPEED 7 camera profiles on stock ``qemu-system-aarch64 -M virt -cpu cortex-a53 -smp 4``
with strict ``PA != VA`` dual ``TTBR0_EL1`` roots and preemptive GICv2 timer IRQs.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from _native_runner import default_tmp_root, tool_available
import platform_profiles as pp
import run_qemu_virt_full_binary_e2e as qfull

CANONICAL_CORE_ABI_SHA256 = '29107a6f00b285b5c412e02740a1e482e1f20909751a599a98a1414c836d1bba'


def _toolchain_ready() -> bool:
    return bool(
        shutil.which('clang')
        and shutil.which('ld.lld')
        and tool_available('qemu-system-aarch64')
    )


class QemuVirtFullBinaryE2ETests(unittest.TestCase):
    def _require_or_skip(self) -> None:
        if _toolchain_ready():
            return
        if (
            os.environ.get('FENESTRA_STRICT_TESTS') == '1'
            or os.environ.get('FENESTRA_REQUIRE_QEMU') == '1'
        ):
            self.fail('clang, ld.lld, and qemu-system-aarch64 are required in strict mode')
        self.skipTest('clang, ld.lld, or qemu-system-aarch64 unavailable')

    def test_planted_pa_ne_va_hardware_data_abort_negative_control(self) -> None:
        self._require_or_skip()
        report = qfull.run_campaign(
            targets=['zr-c110'],
            synthetic=True,
            require_all_targets=True,
            self_test_pa_only=True,
        )
        self.assertEqual(report['targets']['zr-c110']['self_test_pa_ne_va'], True)

    def test_all_5_camera_profiles_4core_smp_full_binary_lifecycle(self) -> None:
        self._require_or_skip()
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fx_test_qemu_full_', dir=tmp_root) as td:
            work_dir = Path(td)
            report = qfull.run_campaign(
                synthetic=True,
                require_all_targets=True,
                work_dir=work_dir,
            )
            self.assertEqual(report['schema'], 'fenestra.qemu-virt-full-binary-e2e/v1')
            self.assertEqual(report['mode'], 'synthetic-zero-firmware')
            self.assertEqual(report['core']['abi'], 4)
            self.assertEqual(report['core']['core_abi_sha256'], CANONICAL_CORE_ABI_SHA256)

            expected_targets = set(pp.PROFILES.keys())
            self.assertEqual(set(report['targets'].keys()), expected_targets)

            for target, row in report['targets'].items():
                with self.subTest(target=target):
                    self.assertGreater(row['loader_bytes'], 0)
                    self.assertLessEqual(row['loader_bytes'], 8192)
                    self.assertLessEqual(row['port_bytes'], 32768)
                    self.assertLessEqual(row['port_core_imports'], 25)
                    self.assertIs(row['pa_ne_va_verified'], True)
                    self.assertEqual(row['private_roots'], 2)
                    self.assertGreaterEqual(row['routes_patched'], 25)
                    self.assertGreaterEqual(row['el0_entries'], 2)
                    self.assertGreaterEqual(row['el0_exits'], 2)
                    self.assertGreaterEqual(row['el0_hw_irq_preemptions'], 1)
                    self.assertIs(row['el0_svc_fault_ec15'], True)
                    self.assertIs(row['el0_dabort_fault_ec24'], True)
                    self.assertGreaterEqual(row['frame_broker_published'], 32)
                    self.assertGreaterEqual(row['frame_broker_latest'], 8)
                    self.assertGreaterEqual(row['frame_broker_ordered'], 16)
                    self.assertGreaterEqual(row['frame_broker_churn'], 8)
                    self.assertIs(row['ui_v2_utf8_verified'], True)
                    self.assertIs(row['nor_solid_page_remap_and_revoke'], True)
                    self.assertIs(row['nor_solid_ddr_inplace_and_revoke'], True)
                    self.assertIs(row['two_tier_cold_boot_verified'], True)
                    self.assertIs(row['about_7row_and_easter_egg_verified'], True)
                    self.assertEqual(row['ptp_vendor_ops_verified'], 9)
                    self.assertEqual(row['ptp_negotiated_payload_limit'], 262144)
                    self.assertEqual(row['pool1_leaked_bytes'], 0)
                    self.assertEqual(row['open_handles'], 0)
                    self.assertEqual(len(row['core_timer_irqs']), 4)
                    for core_idx, irqs in enumerate(row['core_timer_irqs']):
                        self.assertGreater(irqs, 0, f'{target} core {core_idx} took 0 hardware timer IRQs')

            # Positive failure control: corrupting BOOT.BIN payload inside the 4-core QEMU guest
            # MUST make the unmodified 0x401fd000 Frozen Card Loader stop at FX_BOOT_STAGE_LOADER_READ
            # (stage 1) before any Port validation. Require the guest-side failure marker so a host
            # or WSL infrastructure failure (missing ROM image, staging error) cannot pass this check.
            bios_path = work_dir / 'rtos/pflash_stub.bin'
            rtos_elf = work_dir / 'rtos/micro_rtos.elf'
            arts = qfull.b2e.build_synthetic_artifacts('zr-c110', work_dir / 'core', work_dir / 'neg_ctrl')
            bad_boot = bytearray(arts['boot_bin'])
            bad_boot[-64] ^= 0xFF
            arts_corrupt = dict(arts, boot_bin=bytes(bad_boot))
            with self.assertRaises(RuntimeError) as ctx:
                qfull.run_qemu_target(arts_corrupt, bios_path, rtos_elf, work_dir / 'neg_run')
            self.assertIn(
                'QEMU_FULL_E2E_FAIL: fuzz_bad_crc32_did_not_fail_closed detail=0x000000010000000a',
                str(ctx.exception),
            )


if __name__ == '__main__':
    unittest.main()
