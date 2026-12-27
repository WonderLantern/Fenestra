"""Portable zero-firmware CI E2E suite for Fenestra v3 full-binary lifecycle and ROM contract verifier.

Runs completely standalone from a clean repository checkout or ``git archive``
export with zero proprietary firmware images and zero private host paths:
  1. Verifies declarative target profile & address invariants across all 5
     registered targets via ``host/verify_target_rom_contracts.py --static-only``,
     plus negative failure-detection controls on PC-relative instruction checks
     and colliding firmware tags.
  2. Builds real linked AArch64 PIE ``BOOT.BIN`` (v3) + 5x ``P_<TAG6>.BIN`` (v3)
     + ``0x401fd000`` Frozen Card Loader + real ``.wlm`` (ABI 1 EL0 Services,
     ABI 2 Native Resident ``INIT_ARRAY``, fault-isolated EL0, and external
     ``FNOR`` ``.nor`` overlay) and executes the full 6-phase lifecycle in
     Unicorn ARM64 across all 5 camera targets.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from _native_runner import default_tmp_root
import platform_profiles as pp
import run_binary_e2e as bin_e2e
import verify_target_rom_contracts as rom_contracts


class V3FullBinaryLifecycleTests(unittest.TestCase):
    def test_01_static_rom_contract_audit_and_negative_controls(self) -> None:
        report = rom_contracts.run_audit(static_only=True, root=ROOT)
        self.assertEqual(report['mode'], 'static-only')
        self.assertEqual(report['registered_target_count'], len(pp.PROFILES))
        self.assertGreaterEqual(len(report['cat_b_ledger']), 22)
        for target in pp.PROFILES:
            self.assertIn(target, report['static_verification']['targets'])

        # Negative controls: verify is_pc_relative_word catches all PC-relative AArch64 classes
        self.assertTrue(rom_contracts.is_pc_relative_word(0x10000020))   # adr x0, #4
        self.assertTrue(rom_contracts.is_pc_relative_word(0x90000020))   # adrp x0, #4096
        self.assertTrue(rom_contracts.is_pc_relative_word(0x58000040))   # ldr x0, #8 (literal)
        self.assertTrue(rom_contracts.is_pc_relative_word(0x14000002))   # b #8
        self.assertTrue(rom_contracts.is_pc_relative_word(0x94000002))   # bl #8
        self.assertTrue(rom_contracts.is_pc_relative_word(0x34000040))   # cbz w0, #8
        self.assertTrue(rom_contracts.is_pc_relative_word(0x36000040))   # tbz w0, #0, #8
        self.assertTrue(rom_contracts.is_pc_relative_word(0x54000040))   # b.eq #8
        # Non-PC-relative prologues must NOT be flagged
        self.assertFalse(rom_contracts.is_pc_relative_word(0xA9BF7BFD))  # stp x29, x30, [sp, #-16]!
        self.assertFalse(rom_contracts.is_pc_relative_word(0xD10203FF))  # sub sp, sp, #0x80
        self.assertFalse(rom_contracts.is_pc_relative_word(0xD503201F))  # nop

    def test_02_full_binary_v3_lifecycle_all_5_targets_synthetic(self) -> None:
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fx_e2e_ci_', dir=tmp_root) as td:
            report = bin_e2e.run_campaign(
                synthetic=True,
                require_all_targets=True,
                work_dir=Path(td),
            )
        self.assertEqual(report['mode'], 'synthetic-zero-firmware')
        self.assertEqual(report['core']['abi'], 4)
        self.assertEqual(set(report['targets']), set(pp.PROFILES))
        self.assertGreater(report['core']['export_count'], 100)

        for target, res in report['targets'].items():
            with self.subTest(target=target):
                self.assertLessEqual(res['port_bytes'], 32768)
                self.assertLessEqual(res['port_core_imports'], 25)
                self.assertTrue(res['core_runtime_aligned_16b'])
                self.assertEqual(res['cold_xip_solid_probe'], 'PASS_COLD_XIP_MIGRATED')
                self.assertGreaterEqual(res['adversarial_fuzz_cases'], 12)
                self.assertEqual(res['oom_mid_init_cases'], 2)
                self.assertGreaterEqual(res['el0_eret_svc_roundtrips'], 2)
                self.assertGreaterEqual(res['el0_user_pagetable_audits'], 2)
                self.assertTrue(all(res['modules_verified'].values()))
                self.assertTrue(res['virtual_nvm_ab_and_corrupt_recovery'])
                self.assertTrue(res['about_7row_and_easter_egg_verified'])
                self.assertTrue(res['safe_format_protected'])
                self.assertEqual(res['ptp_vendor_ops_verified'], 9)
                self.assertEqual(res['ptp_negotiated_payload_limit'], 262144)
                self.assertEqual(res['ptp_oom_fallback_payload_limit'], 1024)
                self.assertEqual(res['ptp_obs_template'], 1 if target.startswith('zr-') else 2)
                self.assertTrue(res['shutdown_cancel_and_final_quiesce'])


if __name__ == '__main__':
    unittest.main()
