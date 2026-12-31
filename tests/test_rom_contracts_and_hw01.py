"""Tier-0/Tier-1 tests for 5-ROM target contracts & HW-01 OSCOM POOL D-cache coherence."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))

import platform_profiles as pp
import verify_target_rom_contracts as vtrc


def _strict_toolchain_required(*env_names: str) -> bool:
    for name in ('FENESTRA_STRICT_TESTS', *env_names):
        if os.environ.get(name, '').strip().lower() in ('1', 'true', 'yes', 'on'):
            return True
    return False


SYNTHETIC_OSCOM_POOL_C = r"""
#include <stdint.h>

typedef struct {
    uintptr_t addr;
    uint32_t bytes;
    uint8_t used;
} Node;

typedef struct {
    uint8_t initialized;
    uint64_t base;
    uint32_t bytes;
    uint32_t ignore_zero_free;
    Node free_nodes[64];
    Node alloc_nodes[64];
} PoolState;

static PoolState g_pool;

int syn_pool_init(uint64_t base, uint32_t bytes, uint32_t ignore_zero_free) {
    for (unsigned i = 0; i < 64; ++i) {
        g_pool.free_nodes[i].used = 0;
        g_pool.alloc_nodes[i].used = 0;
    }
    g_pool.base = base;
    g_pool.bytes = bytes;
    g_pool.ignore_zero_free = ignore_zero_free;
    g_pool.free_nodes[0].addr = (uintptr_t)base;
    g_pool.free_nodes[0].bytes = bytes;
    g_pool.free_nodes[0].used = 1u;
    g_pool.initialized = 1u;
    return 1;
}

void *syn_pool_alloc(uint32_t req) {
    if (!g_pool.initialized) return 0;
    uint32_t aligned = (req + 0x3fu) & ~0x3fu;
    int best = -1;
    for (int i = 0; i < 64; ++i) {
        if (!g_pool.free_nodes[i].used || g_pool.free_nodes[i].bytes < aligned) continue;
        if (best < 0 || g_pool.free_nodes[i].bytes < g_pool.free_nodes[best].bytes ||
            (g_pool.free_nodes[i].bytes == g_pool.free_nodes[best].bytes &&
             g_pool.free_nodes[i].addr < g_pool.free_nodes[best].addr)) {
            best = i;
        }
    }
    if (best < 0) return 0;
    int aidx = -1;
    for (int i = 0; i < 64; ++i) {
        if (!g_pool.alloc_nodes[i].used) { aidx = i; break; }
    }
    if (aidx < 0) return 0;
    uintptr_t out = g_pool.free_nodes[best].addr;
    g_pool.alloc_nodes[aidx].addr = out;
    g_pool.alloc_nodes[aidx].bytes = aligned;
    g_pool.alloc_nodes[aidx].used = 1u;
    if (g_pool.free_nodes[best].bytes == aligned) {
        g_pool.free_nodes[best].used = 0u;
    } else {
        g_pool.free_nodes[best].addr += aligned;
        g_pool.free_nodes[best].bytes -= aligned;
    }
    return (void *)out;
}

void syn_pool_free(void *ptr) {
    if (!g_pool.initialized || !ptr) return;
    uintptr_t addr = (uintptr_t)ptr;
    if (g_pool.ignore_zero_free && addr == (uintptr_t)g_pool.base) return;
    uint32_t bytes = 0u;
    for (int i = 0; i < 64; ++i) {
        if (g_pool.alloc_nodes[i].used && g_pool.alloc_nodes[i].addr == addr) {
            bytes = g_pool.alloc_nodes[i].bytes;
            g_pool.alloc_nodes[i].used = 0u;
            break;
        }
    }
    if (!bytes) return;
    for (int merged = 1; merged;) {
        merged = 0;
        for (int i = 0; i < 64; ++i) {
            if (!g_pool.free_nodes[i].used) continue;
            if (g_pool.free_nodes[i].addr + g_pool.free_nodes[i].bytes == addr) {
                addr = g_pool.free_nodes[i].addr;
                bytes += g_pool.free_nodes[i].bytes;
                g_pool.free_nodes[i].used = 0u;
                merged = 1;
            } else if (addr + bytes == g_pool.free_nodes[i].addr) {
                bytes += g_pool.free_nodes[i].bytes;
                g_pool.free_nodes[i].used = 0u;
                merged = 1;
            }
        }
    }
    for (int i = 0; i < 64; ++i) {
        if (!g_pool.free_nodes[i].used) {
            g_pool.free_nodes[i].addr = addr;
            g_pool.free_nodes[i].bytes = bytes;
            g_pool.free_nodes[i].used = 1u;
            return;
        }
    }
}

int32_t syn_pool_offset(const void *ptr) {
    uintptr_t addr = (uintptr_t)ptr;
    if (!g_pool.initialized || addr < (uintptr_t)g_pool.base) return -1;
    uint64_t delta = (uint64_t)addr - g_pool.base;
    if (delta >= g_pool.bytes) return -1;
    return (int32_t)delta;
}

int syn_pool_init_zr(uint64_t base, uint32_t bytes) { return syn_pool_init(base, bytes, 1u); }
int syn_pool_init_z9(uint64_t base, uint32_t bytes) { return syn_pool_init(base, bytes, 0u); }
"""


class TestRomContractsAndHw01(unittest.TestCase):
    def _require_aarch64_unicorn(self) -> tuple[str, str, str, str]:
        tools = tuple(shutil.which(t) for t in ('clang', 'ld.lld', 'llvm-objcopy', 'llvm-nm'))
        try:
            import unicorn  # noqa: F401
            has_uc = True
        except ImportError:
            has_uc = False
        if not all(tools) or not has_uc:
            if _strict_toolchain_required('FENESTRA_REQUIRE_CLANG', 'FENESTRA_REQUIRE_LLVM', 'FENESTRA_REQUIRE_UNICORN'):
                self.fail('AArch64 clang/lld/llvm-objcopy/llvm-nm and unicorn are required under strict test mode')
            self.skipTest('AArch64 LLVM toolchain or unicorn unavailable')
        return tools  # type: ignore[return-value]

    def test_static_target_profiles_and_cat_b_ledger(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            json_out = Path(td) / 'audit.json'
            md_out = Path(td) / 'audit.md'
            rc = vtrc.main(['--static-only', '--json-out', str(json_out), '--markdown-out', str(md_out)])
            self.assertEqual(rc, 0)
            report = json.loads(json_out.read_text(encoding='utf-8'))
            md_text = md_out.read_text(encoding='utf-8')
        self.assertEqual(report['mode'], 'static-only')
        self.assertFalse(report['physical_qualified'])
        self.assertEqual(report['registered_target_count'], 5)
        self.assertEqual(report['static_verification']['target_count'], 5)
        self.assertEqual(len(report['static_verification']['unique_tags']), 5)
        self.assertEqual(len(report['cat_b_ledger']), 22)
        hw01_rows = [row for row in report['cat_b_ledger'] if row['id'] == 'HW-01']
        self.assertEqual(len(hw01_rows), 1)
        self.assertIn('dc ivac', hw01_rows[0]['repo_status'])
        self.assertIn('# Fenestra 5-Firmware Stock-ROM Disassembly & Category-B Contract Audit', md_text)

    def test_synthetic_oscom_pool_unicorn_64b_stride_out_of_line_and_coalesce(self) -> None:
        cc, ld, objcopy, nm = self._require_aarch64_unicorn()
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            src = tdir / 'syn_pool.c'
            obj = tdir / 'syn_pool.o'
            lds = tdir / 'syn_pool.ld'
            elf = tdir / 'syn_pool.elf'
            raw = tdir / 'syn_pool.bin'
            src.write_text(SYNTHETIC_OSCOM_POOL_C, encoding='utf-8')
            lds.write_text(
                'SECTIONS {\n'
                '  . = 0x40200000;\n'
                '  .text : { *(.text*) }\n'
                '  .rodata : { *(.rodata*) }\n'
                '  . = 0xa03060000;\n'
                '  .bss : { *(.bss*) *(COMMON) }\n'
                '}\n',
                encoding='utf-8',
            )
            subprocess.check_call([
                cc, '--target=aarch64-none-elf', '-std=c11', '-O2', '-mcmodel=large', '-ffreestanding',
                '-fno-builtin', '-mgeneral-regs-only', '-fno-stack-protector',
                '-c', str(src), '-o', str(obj),
            ])
            subprocess.check_call([
                ld, '-m', 'aarch64elf', '-T', str(lds), '--entry=syn_pool_init', str(obj), '-o', str(elf),
            ])
            subprocess.check_call([
                objcopy, '-O', 'binary', '--only-section=.text', '--only-section=.rodata',
                str(elf), str(raw),
            ])
            syms = {}
            for line in subprocess.check_output([nm, '--defined-only', str(elf)], text=True).splitlines():
                parts = line.split()
                if len(parts) == 3:
                    syms[parts[2]] = int(parts[0], 16)
            code_bytes = raw.read_bytes()

        for init_sym, pool_base, pool_bytes, expect_zero_ignored in (
            ('syn_pool_init_zr', 0xA15C00000, 0xFFF000, True),
            ('syn_pool_init_z9', 0xA0F000000, 0x7FF000, False),
        ):
            proof = vtrc.execute_oscom_pool_unicorn(
                code_bytes,
                base_va=0x40200000,
                pool_base=pool_base,
                pool_bytes=pool_bytes,
                init_fn=syms[init_sym],
                alloc_fn=syms['syn_pool_alloc'],
                free_fn=syms['syn_pool_free'],
                offset_fn=syms['syn_pool_offset'],
                stub_vas=set(),
                expected_zero_offset_ignored=expect_zero_ignored,
            )
            self.assertEqual(proof['in_band_header_bytes'], 0)
            self.assertEqual(proof['in_band_bytes_after_free_coalesce'], 0)
            self.assertTrue(proof['all_64b_aligned'])
            self.assertTrue(proof['coalesced_matches_slot1'])
            self.assertEqual(proof['zero_offset_release_ignored'], expect_zero_ignored)
            stride_by_req = {row['req_bytes']: row['actual_stride'] for row in proof['strides']}
            self.assertEqual(stride_by_req[1], 64)
            self.assertEqual(stride_by_req[64], 64)
            self.assertEqual(stride_by_req[65], 128)
            self.assertEqual(stride_by_req[96], 128)
            self.assertEqual(stride_by_req[129], 192)
            self.assertEqual(stride_by_req[256], 256)
            self.assertEqual(stride_by_req[0x1800], 0x1800)

    def test_native_linux_hw01_dcache_coherence_even_and_odd_96b_ring_slots(self) -> None:
        self._require_aarch64_unicorn()
        res = vtrc.run_hw01_dcache_coherence_unicorn(ROOT)
        self.assertEqual(res['total_dc_civac'], 0)
        self.assertEqual(res['rx_slot_ivac_counts'], [1, 1, 2, 2])
        self.assertEqual(res['nc_fastpath_cache_ops'], 0)
        self.assertTrue(res['tx_clean_flushed_to_dram'])
        self.assertTrue(res['shared_fxl3_roundtrip_ok'])
        self.assertTrue(res['all_rx_packets_exact'])

    def test_hw01_dcache_simulator_detects_partial_line_dc_civac_clobber(self) -> None:
        self._require_aarch64_unicorn()
        with self.assertRaisesRegex(AssertionError, r'stale dirty RTOS cacheline clobbered Linux MT_NORMAL_NC RX'):
            vtrc.run_hw01_dcache_coherence_unicorn(ROOT, force_partial_civac_bug=True)

    def test_optional_stock_5rom_full_disassembly_and_unicorn_audit(self) -> None:
        fw_map = vtrc.resolve_firmware_inputs()
        if set(fw_map) != set(pp.PROFILES):
            self.skipTest('pinned firmware images not all supplied in FENESTRA_FW_* environment')
        report = vtrc.run_audit(fw_map, require_all_targets=True)
        self.assertEqual(report['mode'], 'stock-rom-disassembly')
        self.assertEqual(len(report['rom_targets']), 5)
        for target, row in report['rom_targets'].items():
            pool_proof = row['cat_b_proofs']['oscom_linux_pool']['unicorn_pool_proof']
            self.assertEqual(pool_proof['in_band_header_bytes'], 0, target)
            self.assertTrue(pool_proof['all_64b_aligned'], target)
            self.assertTrue(pool_proof['coalesced_matches_slot1'], target)
            ptp_buf = row['cat_b_proofs']['ptp_data_buffer']
            self.assertEqual(ptp_buf['capacity_bytes'], 0x1FFFF8, target)
            self.assertTrue(ptp_buf['pure_immediate_pre_usb_safe'], target)
            self.assertTrue(ptp_buf['payload_64b_aligned'], target)
            self.assertTrue(ptp_buf['send_enforces_stock_buf_ptr'], target)


if __name__ == '__main__':
    unittest.main()
