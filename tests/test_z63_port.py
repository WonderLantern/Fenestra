"""Clean-room Z6III C2.01 port contract and negative-case inspector tests."""
from __future__ import annotations

import os
from pathlib import Path
import struct
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))
sys.path.insert(0, str(ROOT / 'emulation'))

import inspect_card_format as icf  # noqa: E402
import inspect_nor_access as ina  # noqa: E402
import inspect_nor_cpu as inc  # noqa: E402
import inspect_nor_resource as inr  # noqa: E402
import inspect_nvm_guard as ing  # noqa: E402
import locate_profile as lp  # noqa: E402
import native_font_sites as nfs  # noqa: E402
import native_ui_dispatch_sites as uid  # noqa: E402
from platform_profiles import BASE, PROFILES, firmware_tag, load, validate_target_descriptors  # noqa: E402

def _z63_fw_path() -> Path | None:
    env = os.environ.get('FENESTRA_TEST_Z63_FW')
    if not env:
        return None
    p = Path(env)
    return p if p.is_file() else None


class Z63PortContractTests(unittest.TestCase):
    def test_profile_uses_direct_prfile2_and_clean_metadata(self) -> None:
        validate_target_descriptors()
        p = PROFILES['z63-c201']
        self.assertEqual(p['model'], 'Nikon Z6III')
        self.assertEqual(p['version'], 'C 2.01')
        self.assertEqual(firmware_tag(p['sha256']), 'D78E4D')
        self.assertEqual(p['ddr_range'], (0xa00000000, 0xa40000000))
        self.assertEqual(p['port']['EVT_SHUTDOWN'], 8)
        self.assertEqual(p['port']['EVT_SHUTDOWN_CANCEL'], 9)
        self.assertEqual(p['port']['SETUP_PAGE_ID'], 690)
        self.assertEqual(p['build']['record_identity'], 630201)
        # Direct PrFILE2 wrappers (never async FILESRV IPC 0x402e3674..0x402e38bc).
        expected_card = {
            'CARD_OPEN': 0x402e61e0,
            'CARD_CLOSE': 0x402e6240,
            'CARD_READ': 0x402e63b0,
            'CARD_WRITE': 0x402e6474,
            'CARD_UNLINK': 0x402e673c,
            'CARD_DIR_OPEN': 0x402e695c,
            'CARD_DIR_NEXT': 0x402e6a0c,
            'CARD_DIR_CLOSE': 0x402e6a5c,
        }
        for key, addr in expected_card.items():
            self.assertEqual(p['port'][key], addr, key)
        self.assertEqual(p['functions']['camera.card.seek64'], 0x402e65d8)
        self.assertEqual(icf.SPECS['z63-c201']['format_mbr_site'], 0x402eb784)
        self.assertNotEqual(icf.SPECS['z63-c201']['format_mbr_site'], 0x402e4d60)
        self.assertEqual(inc.PROFILES['z63-c201']['worker'], 0x40ca86fc)
        self.assertEqual(inc.PROFILES['z63-c201']['irq_disable'], 0x40c0a0dc)
        self.assertEqual(len(inr.PROFILES['z63-c201']['latched']), 4)
        self.assertEqual(len(inr.PROFILES['z63-c201']['direct_latched']), 4)

    def test_z63_port_sources_have_no_z9_or_async_ipc_leftovers(self) -> None:
        z6_dir = ROOT / 'src' / 'platform' / 'z63_c201'
        files = sorted(p for p in z6_dir.iterdir() if p.is_file())
        self.assertEqual(len(files), 7)
        banned = (
            'FZ9W', 'FZ9S', 'z9_period_ms', 'z9_budget_ms', 'C 5.32', 'C5.32',
            '42ea8928', 'C201403f1588', '0x402e3674', '0x402e36d4', '0x402e3774',
            '0x402e37e0', '0x402e38bc', '0x402e4d60', '0x880000000',
        )
        for p in files:
            text = p.read_text(encoding='utf-8')
            for token in banned:
                self.assertNotIn(token, text, f'{token} found in {p.name}')
        hal = (z6_dir / 'hal_profile.c').read_text(encoding='utf-8')
        state_h = (ROOT / 'src' / 'platform' / 'common' / 'port_state.h').read_text(encoding='utf-8')
        self.assertIn('FxNativeEvent navigation[18];', state_h)
        self.assertIn('.nav_compact_prefix = 14u', hal)
        self.assertIn('.nav_compact_terminal_index = 55u', hal)
        self.assertIn('0x4040a4b0u', hal)
        self.assertIn('0x404087acu', hal)

    def test_inspectors_pass_and_reject_corrupted_z63_firmware(self) -> None:
        fw_path = _z63_fw_path()
        if fw_path is None:
            self.skipTest('Z6III C2.01 firmware image not available locally')
        _, data = load('z63-c201', fw_path)
        cf = icf.inspect_card_format('z63-c201', data)
        self.assertEqual(cf['format_site'], 0x402e6b8c)
        self.assertEqual(cf['format_mbr_site'], 0x402eb784)
        ng = ing.inspect_nvm_guard('z63-c201', data)
        self.assertEqual(len(ng['block_ids']), 11)
        self.assertEqual(sum(sz for _, _, sz in ng['replay_blocks']), 1349164)
        nr = inr.verify_nor_resource('z63-c201', data)
        self.assertEqual(len(nr['latched_slots']), 8)
        self.assertEqual(nr['copy_alt_ram'], [0x840000000, 0x8c0000000])
        nc = inc.verify_nor_cpu('z63-c201', data)
        self.assertEqual(len(nc['protected_ranges']), 7)
        na = ina.verify_nor_access('z63-c201', data)
        self.assertEqual(na['request_mutex'], hex(0xa03054d58))
        uid.verify_original('z63-c201', data)
        nfs.verify_original('z63-c201', data)
        loc = lp.locate_profile(data)
        cmp = lp.compare_against_target(loc, 'z63-c201')
        self.assertTrue(cmp['matched'])
        self.assertEqual(cmp['verified_fields'], 57)

        # Negative case 1 (Audit #1): pointing format_mbr_site at wrong function (0x402e4d60) must fail.
        orig_mbr = icf.SPECS['z63-c201']['format_mbr_site']
        try:
            icf.SPECS['z63-c201']['format_mbr_site'] = 0x402e4d60
            with self.assertRaises(ValueError):
                icf.inspect_card_format('z63-c201', data)
        finally:
            icf.SPECS['z63-c201']['format_mbr_site'] = orig_mbr

        # Negative case 2 (Audit #1): removing 0x80005010 load in format_mbr_site must fail.
        bad_mbr = bytearray(data)
        off_5010 = 0x402eb784 + 0x1c - BASE
        struct.pack_into('<I', bad_mbr, off_5010, 0xd503201f)  # nop
        with self.assertRaises(ValueError):
            icf.inspect_card_format('z63-c201', bytes(bad_mbr))

        # Negative case 3 (Audit #5): altering copy() uncached DDR window (0x840000000) must fail.
        bad_alt = bytearray(data)
        struct.pack_into('<I', bad_alt, 0x40caab5c + 0x28 - BASE, 0xd503201f)  # nop movk x9, #8, lsl #32
        with self.assertRaises(ValueError):
            inr.verify_nor_resource('z63-c201', bytes(bad_alt))

        # Negative case 4 (Audit #2): corrupting CMOS or direct-latched slot binding must fail.
        bad_cmos = bytearray(data)
        struct.pack_into('<I', bad_cmos, 0x4116d0a0 - BASE, 0xd503201f)
        with self.assertRaises(ValueError):
            inr.verify_nor_resource('z63-c201', bytes(bad_cmos))
        bad_direct = bytearray(data)
        struct.pack_into('<I', bad_direct, 0x40d7b658 - BASE, 0xd503201f)
        with self.assertRaises(ValueError):
            inr.verify_nor_resource('z63-c201', bytes(bad_direct))

        # Negative case 5 (Audit #6): dropping veneer protection from extra_protected must fail XIP closure.
        orig_extra = inc.PROFILES['z63-c201']['extra_protected']
        try:
            inc.PROFILES['z63-c201']['extra_protected'] = orig_extra[1:]
            with self.assertRaises(ValueError):
                inc.verify_nor_cpu('z63-c201', data)
        finally:
            inc.PROFILES['z63-c201']['extra_protected'] = orig_extra


if __name__ == '__main__':
    unittest.main()
