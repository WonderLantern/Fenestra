"""Host C and preimage-inspector unit tests for the DataService NVM persistence guard,
boot-time-only activation lifecycle, and decoupled USB Debug contracts."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'host'))

import inspect_nvm_guard as nvm_mod  # noqa: E402
from platform_profiles import BASE  # noqa: E402


HOST_C_HARNESS = r"""
#define _CRT_SECURE_NO_WARNINGS
#include "fenestra_nvm_guard.h"
#include <assert.h>
#include <stdint.h>

static int g_active = 0;
static int test_active(void) { return g_active; }

static int in_list(uint32_t id, const uint32_t *list, uint32_t count) {
    for (uint32_t i = 0u; i < count; ++i)
        if (list[i] == id) return 1;
    return 0;
}

static void check_target(const uint64_t *masks, uint32_t words, const uint32_t *ids, uint32_t count) {
    FxNvmGuard g = { test_active, masks, words, 0u };
    g_active = 0;
    for (uint32_t id = 0u; id <= words * 64u + 2u; ++id)
        assert(fx_nvm_guard_should_block(&g, id) == 0);
    g_active = 1;
    for (uint32_t id = 0u; id < words * 64u; ++id)
        assert(fx_nvm_guard_should_block(&g, id) == in_list(id, ids, count));
    assert(fx_nvm_guard_should_block(&g, words * 64u) == 0);
    assert(fx_nvm_guard_should_block(&g, 255u) == 0);
    assert(fx_nvm_guard_should_block(&g, UINT32_MAX) == 0);
    /* fail_closed_above=1 blocks IDs beyond mask_words*64 when active. */
    FxNvmGuard strict = { test_active, masks, words, 1u };
    assert(fx_nvm_guard_should_block(&strict, words * 64u) == 1);
    assert(fx_nvm_guard_should_block(&strict, UINT32_MAX) == 1);
}

int main(void) {
    const uint64_t all_ones[2] = { UINT64_MAX, UINT64_MAX };
    FxNvmGuard no_cb = { 0, all_ones, 2u, 1u };
    assert(fx_nvm_guard_should_block(0, 0x11u) == 0);
    assert(fx_nvm_guard_should_block(&no_cb, 0x11u) == 0);

    const uint32_t zr_ids[] = { 0x03u, 0x08u, 0x0eu, 0x0fu, 0x10u, 0x11u, 0x12u, 0x4eu, 0x51u, 0x57u, 0x59u };
    const uint32_t z9_ids[] = { 0x07u, 0x0du, 0x0eu, 0x0fu, 0x10u, 0x11u, 0x4bu, 0x4fu, 0x53u };
    const uint32_t z63_ids[] = { 0x07u, 0x0du, 0x0eu, 0x0fu, 0x10u, 0x11u, 0x4cu, 0x4fu, 0x54u, 0x56u, 0x58u };
    const uint64_t zr_masks[2] = { UINT64_C(0x000000000007c108), UINT64_C(0x0000000002824000) };
    const uint64_t z9_masks[2] = { UINT64_C(0x000000000003e080), UINT64_C(0x0000000000088800) };
    const uint64_t z63_masks[2] = { UINT64_C(0x000000000003e080), UINT64_C(0x0000000001509000) };
    check_target(zr_masks, 2u, zr_ids, 11u);
    check_target(z9_masks, 2u, z9_ids, 9u);
    check_target(z63_masks, 2u, z63_ids, 11u);

    /* Multi-word (>128) block IDs work without ABI change. */
    const uint32_t wide_ids[] = { 1u, 130u, 257u };
    const uint64_t wide_masks[5] = { UINT64_C(1) << 1, 0u, UINT64_C(1) << 2, 0u, UINT64_C(1) << 1 };
    check_target(wide_masks, 5u, wide_ids, 3u);
    return 0;
}
"""


def find_compiler() -> str | None:
    for name in ('clang', 'gcc', 'cc'):
        found = shutil.which(name)
        if found:
            return found
    return None


def make_synthetic_image(target: str) -> bytearray:
    spec = nvm_mod.SPECS[target]
    max_end = max(
        spec['write_schema_site'] + 16,
        spec['read_schema_site'] + 16,
        spec['write_block_site'] + 16,
        spec['read_block_site'] + 16,
        spec['erase_block_site'] + 16,
        spec['block_table'] + spec['block_table_count'] * 0x20,
    ) - BASE
    buf = bytearray(max_end)
    for prefix in ('write_schema', 'read_schema', 'write_block', 'read_block', 'erase_block'):
        off = spec[f'{prefix}_site'] - BASE
        buf[off:off + 16] = bytes.fromhex(spec[f'{prefix}_sig'])
    tbl_off = spec['block_table'] - BASE
    for idx, bid in enumerate(spec['block_ids']):
        struct.pack_into('<QQQQ', buf, tbl_off + (idx + 1) * 0x20, bid, 0xa03f00000 + idx * 0x100, 0x100, 0)
    return buf


class NvmGuardTests(unittest.TestCase):
    def test_host_c_mask_evaluation(self) -> None:
        cc = find_compiler()
        if not cc:
            self.skipTest('no host C compiler on PATH')
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            harness = tmp_path / 'test_nvm.c'
            exe = tmp_path / ('test_nvm.exe' if os.name == 'nt' else 'test_nvm')
            harness.write_text(HOST_C_HARNESS, encoding='ascii')
            cmd = [
                cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                '-I', str(ROOT / 'include'),
                str(ROOT / 'src' / 'nvm_guard.c'), str(harness),
                '-o', str(exe),
            ]
            subprocess.run(cmd, check=True, cwd=ROOT)
            subprocess.run([str(exe)], check=True, cwd=ROOT)

    def test_block_id_masks_and_range_validation(self) -> None:
        self.assertEqual(nvm_mod.block_id_masks(nvm_mod.SPECS['zr-c110']['block_ids']),
                         (0x000000000007c108, 0x0000000002824000))
        self.assertEqual(nvm_mod.block_id_masks(nvm_mod.SPECS['z9-c532']['block_ids']),
                         (0x000000000003e080, 0x0000000000088800))
        self.assertEqual(nvm_mod.block_id_masks(nvm_mod.SPECS['z63-c201']['block_ids']),
                         (0x000000000003e080, 0x0000000001509000))
        with self.assertRaises(ValueError):
            nvm_mod.block_id_masks((0,))
        self.assertEqual(nvm_mod.block_id_masks((128,)), (0, 0, 1))
        with self.assertRaises(ValueError):
            nvm_mod.block_id_masks((nvm_mod.MAX_BLOCK_ID,))
        with self.assertRaises(ValueError):
            nvm_mod.inspect_nvm_guard('unknown-target', b'')

    def test_inspector_preimage_and_table_mismatch_rejected(self) -> None:
        for target in ('zr-c110', 'z9-c532', 'z63-c201'):
            spec = nvm_mod.SPECS[target]
            img = make_synthetic_image(target)
            res = nvm_mod.inspect_nvm_guard(target, bytes(img))
            self.assertEqual(
                (res['mask_lo'], res['mask_hi']),
                nvm_mod.block_id_masks(spec['block_ids']),
            )
            for prefix in ('write_schema', 'read_schema', 'write_block', 'read_block', 'erase_block'):
                bad = bytearray(img)
                bad[spec[f'{prefix}_site'] - BASE + 4] ^= 0x01
                with self.assertRaises(ValueError):
                    nvm_mod.inspect_nvm_guard(target, bytes(bad))
            # Adding an unreviewed persistent DataService block ID fails closed.
            extra = bytearray(img)
            tbl_off = spec['block_table'] - BASE
            struct.pack_into('<QQQQ', extra, tbl_off + 0x40 * 0x20, 0x2a, 0xa04000000, 0x40, 0)
            with self.assertRaises(ValueError):
                nvm_mod.inspect_nvm_guard(target, bytes(extra))
            # Dropping an expected persistent block ID fails closed.
            missing = bytearray(img)
            struct.pack_into('<QQQQ', missing, tbl_off + 0x20, 0, 0, 0, 0)
            with self.assertRaises(ValueError):
                nvm_mod.inspect_nvm_guard(target, bytes(missing))

    def test_boot_only_and_usb_decoupling_contracts(self) -> None:
        for sub in ('include', 'src'):
            for p in (ROOT / sub).rglob('*'):
                if p.suffix in ('.c', '.h'):
                    text = p.read_text(encoding='utf-8')
                    self.assertNotIn('FX_START_ACTIVATE', text, f'stale FX_START_ACTIVATE in {p}')
                    self.assertNotIn('FX_BOOT_ACTIVATE', text, f'stale FX_BOOT_ACTIVATE in {p}')
        zr_worker = (ROOT / 'src/platform/zr_c110/demo_worker.c').read_text(encoding='utf-8')
        zr_startup = (ROOT / 'src/platform/zr_c110/startup.c').read_text(encoding='utf-8')
        zr_cap_menu = (ROOT / 'src/platform/zr_c110/capture_menu.c').read_text(encoding='utf-8')
        zr_cap_quick = (ROOT / 'src/platform/zr_c110/capture_quick.c').read_text(encoding='utf-8')
        z9_menu = (ROOT / 'src/platform/z9_c532/menu.c').read_text(encoding='utf-8')
        z63_menu = (ROOT / 'src/platform/z63_c201/menu.c').read_text(encoding='utf-8')
        self.assertNotIn('fx_c110_ptp_poll(', zr_worker)
        self.assertIn('fx_c110_ptp_poll(', zr_startup)
        self.assertIn('fx_port_nvm_guard_latch();', zr_worker)
        self.assertIn('fx_port_nvm_guard_latch();', z9_menu)
        self.assertIn('fx_port_nvm_guard_latch();', z63_menu)
        self.assertNotIn('fx_c110_menu_ptp_active', zr_cap_menu)
        self.assertNotIn('fx_c110_menu_ptp_active', zr_cap_quick)
        self.assertIn('fx_c110_menu_modules_active', zr_cap_menu)
        self.assertIn('fx_c110_menu_modules_active', zr_cap_quick)
        z9_ptp_fn = z9_menu.split('int fx_z9_menu_ptp_active(void) {', 1)[1].split('}', 1)[0]
        self.assertNotIn('s->activation', z9_ptp_fn)
        z63_ptp_fn = z63_menu.split('int fx_z63_menu_ptp_active(void) {', 1)[1].split('}', 1)[0]
        self.assertNotIn('s->activation', z63_ptp_fn)
        zr_menu = (ROOT / 'src/platform/zr_c110/menu.c').read_text(encoding='utf-8')
        zr_ptp_fn = zr_menu.split('int fx_c110_menu_ptp_active(void) {', 1)[1].split('}', 1)[0]
        self.assertNotIn('s->demo', zr_ptp_fn)


if __name__ == '__main__':
    unittest.main()
