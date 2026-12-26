"""Stage-4 Core closure tests: module.c, exec.c, loader.c, and stream.c.

Exercises uncovered defensive, boundary, MMU page-table walk, init-array,
pinned/self-verified loader error/cleanup, and shared-memory stream corruption
paths under ASan+UBSan.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

_ENV_ROOT = os.environ.get('FENESTRA_TEST_ROOT', '').strip()
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)

TMP_ROOT = default_tmp_root()


def _build_and_run(
    td: Path,
    name: str,
    srcs: list[Path],
    harness: str,
    extra_cflags: list[str] | None = None,
) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    cmd = [
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        *(extra_cflags or []),
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        to_runner_path(c_path),
        *(to_runner_path(s) for s in srcs),
        '-o', to_runner_path(exe_path),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_path)], capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class Stage4LoaderExecClosureTests(unittest.TestCase):
    def test_module_preflight_nor_decl_overlap_and_init_array(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#define _GNU_SOURCE
#include "fenestra_module.h"
#include "fenestra_services.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put64(uint8_t *p, uint64_t v) {
    put32(p, (uint32_t)v);
    put32(p + 4u, (uint32_t)(v >> 32));
}

typedef struct {
    uint32_t version;
    uint32_t header_bytes;
    uint32_t entry_abi;
    uint32_t header_flags;
    uint32_t init_off;
    uint32_t init_cnt;
    uint32_t nor_flags;
    uint32_t nor_file_bytes;
    uint32_t nor_mem_bytes;
    int include_nor_seg;
    int include_ro_init_seg;
    uint64_t init_val0;
    uint64_t init_val1;
} PkgSpec;

static uint32_t build_pkg(uint8_t *buf, uint32_t cap, const uint8_t fw[32], const PkgSpec *sp) {
    memset(buf, 0, cap);
    uint32_t seg_count = 1u + (sp->include_ro_init_seg ? 1u : 0u) + (sp->include_nor_seg ? 1u : 0u);
    uint32_t tables_end = sp->header_bytes + seg_count * 24u;
    uint32_t code_off = (tables_end + 15u) & ~15u;
    uint32_t code_len = 16u;
    uint32_t ro_off = code_off + code_len;
    uint32_t ro_len = sp->include_ro_init_seg ? 32u : 0u;
    uint32_t nor_off = ro_off + ro_len;
    uint32_t nor_len = sp->include_nor_seg ? sp->nor_file_bytes : 0u;
    uint32_t total = nor_off + nor_len;
    assert(total <= cap);

    memcpy(buf, "FENESTRA", 8u);
    put32(buf + 8u, sp->version);
    put32(buf + 12u, sp->header_bytes);
    put32(buf + 16u, FX_ABI);
    put32(buf + 20u, FX_ISA_AARCH64);
    memcpy(buf + 24u, fw, 32u);
    put32(buf + 88u, total);
    put32(buf + 92u, 16384u);
    put32(buf + 96u, 0u);
    put32(buf + 100u, seg_count);
    put32(buf + 104u, 0u);
    put64(buf + 108u, FX_SDK_QUERY);
    put32(buf + 116u, sp->entry_abi);
    if (sp->version == 3u) {
        put32(buf + 120u, FX_MODULE_STACK_DEFAULT);
        put32(buf + 124u, FX_MODULE_STACK_DEFAULT);
    }
    if (sp->header_bytes > FX_MODULE_HEADER) {
        put64(buf + 128u, 0u);
        put32(buf + 136u, sp->header_flags);
        put32(buf + 140u, 0u);
        if (sp->header_bytes >= FX_MODULE_HEADER_EXT_INIT) {
            put32(buf + 152u, sp->init_off);
            put32(buf + 156u, sp->init_cnt);
        }
    }

    uint32_t si = 0u;
    /* Seg 0: RX code at image 0 */
    uint8_t *s0 = buf + sp->header_bytes + si++ * 24u;
    put32(s0 + 0u, 0u);
    put32(s0 + 4u, code_off);
    put32(s0 + 8u, code_len);
    put32(s0 + 12u, code_len);
    put32(s0 + 16u, FX_READ | FX_EXECUTE);
    put32(s0 + 20u, 4096u);
    /* Write host-native RET instruction at image offset 0 */
#if defined(__x86_64__)
    buf[code_off + 0u] = 0xc3u;
#elif defined(__aarch64__)
    put32(buf + code_off, 0xd65f03c0u);
#endif

    if (sp->include_ro_init_seg) {
        uint8_t *s1 = buf + sp->header_bytes + si++ * 24u;
        put32(s1 + 0u, 4096u);
        put32(s1 + 4u, ro_off);
        put32(s1 + 8u, ro_len);
        put32(s1 + 12u, ro_len);
        put32(s1 + 16u, FX_READ);
        put32(s1 + 20u, 4096u);
        put64(buf + ro_off + 0u, sp->init_val0);
        put64(buf + ro_off + 8u, sp->init_val1);
    }
    if (sp->include_nor_seg) {
        uint8_t *s2 = buf + sp->header_bytes + si++ * 24u;
        put32(s2 + 0u, 8192u);
        put32(s2 + 4u, nor_off);
        put32(s2 + 8u, sp->nor_file_bytes);
        put32(s2 + 12u, sp->nor_mem_bytes);
        put32(s2 + 16u, sp->nor_flags);
        put32(s2 + 20u, 4096u);
    }
    uint8_t body_hash[32];
    fx_sha256(buf + FX_MODULE_HEADER, total - FX_MODULE_HEADER, body_hash);
    memcpy(buf + 56u, body_hash, 32u);
    return total;
}

int main(void) {
    uint8_t fw[32];
    memset(fw, 0x5a, sizeof(fw));
    uint8_t pkg[1024];
    FxModule mod;
    uint32_t entry_abi = 0u;
    int foreign = 0;

    /* 1. Valid native v4 extended header with INIT_ARRAY and valid FX_SEG_NOR_DECL */
    PkgSpec sp = {
        .version = 4u,
        .header_bytes = FX_MODULE_HEADER_EXT_INIT,
        .entry_abi = FX_MODULE_ENTRY_NATIVE,
        .header_flags = FX_MODULE_HEADER_FLAG_INIT_ARRAY,
        .init_off = 4096u,
        .init_cnt = 2u,
        .nor_flags = FX_READ | FX_SEG_NOR_DECL,
        .nor_file_bytes = 16u,
        .nor_mem_bytes = 16u,
        .include_nor_seg = 1,
        .include_ro_init_seg = 1,
        .init_val0 = 0u,
        .init_val1 = UINT64_MAX,
    };
    uint32_t sz = build_pkg(pkg, sizeof(pkg), fw, &sp);

    /* Preflight header happy path (L75) */
    assert(fx_module_preflight_header(pkg, sz, fw, FX_SDK_CAPS, &entry_abi, &foreign) == FX_OK);
    assert(entry_abi == FX_MODULE_ENTRY_NATIVE && foreign == 0);

    /* Preflight header bad size / header_bytes (L62) */
    assert(fx_module_preflight_header(pkg, sz + 4u, fw, FX_SDK_CAPS, NULL, NULL) == FX_BOUNDS);
    /* Preflight header bad ABI / ISA (L66) */
    uint8_t bad_hdr[FX_MODULE_HEADER];
    memcpy(bad_hdr, pkg, FX_MODULE_HEADER);
    put32(bad_hdr + 16u, FX_ABI + 99u);
    assert(fx_module_preflight_header(bad_hdr, sz, fw, FX_SDK_CAPS, NULL, NULL) == FX_CAPABILITY);

    /* Preflight metadata valid + unknown mandatory flag (L101) + init_array unaligned (L118/L120) + bad bounds (L143) */
    assert(fx_module_preflight_metadata(pkg, sz, sz, fw, FX_SDK_CAPS, &mod, &foreign) == FX_OK);
    assert(mod.init_array_offset == 4096u && mod.init_array_count == 2u);

    uint8_t bad_meta[1024];
    memcpy(bad_meta, pkg, sz);
    put32(bad_meta + 136u, FX_MODULE_HEADER_FLAG_INIT_ARRAY | (1u << 15));
    assert(fx_module_preflight_metadata(bad_meta, sz, sz, fw, FX_SDK_CAPS, &mod, NULL) == FX_CAPABILITY);
    /* Also hit inspect_core unknown mandatory flag (L198) with valid body hash */
    uint8_t h[32];
    fx_sha256(bad_meta + FX_MODULE_HEADER, sz - FX_MODULE_HEADER, h);
    memcpy(bad_meta + 56u, h, 32u);
    assert(fx_module_inspect(bad_meta, sz, fw, FX_SDK_CAPS, 16384u, &mod) == FX_CAPABILITY);

    /* Misaligned init_array_offset in both preflight_metadata (L118/L120) and inspect_core (L215/L217) */
    sp.init_off = 4097u;
    sz = build_pkg(pkg, sizeof(pkg), fw, &sp);
    assert(fx_module_preflight_metadata(pkg, sz, sz, fw, FX_SDK_CAPS, &mod, NULL) == FX_BOUNDS);
    assert(fx_module_inspect(pkg, sz, fw, FX_SDK_CAPS, 16384u, &mod) == FX_BOUNDS);
    sp.init_off = 4096u;

    /* Bad image/segment bounds in preflight_metadata (L143) and inspect_core (L243) */
    sz = build_pkg(pkg, sizeof(pkg), fw, &sp);
    put32(pkg + 100u, 0u);
    assert(fx_module_preflight_metadata(pkg, sz, sz, fw, FX_SDK_CAPS, &mod, NULL) == FX_BOUNDS);
    fx_sha256(pkg + FX_MODULE_HEADER, sz - FX_MODULE_HEADER, h);
    memcpy(pkg + 56u, h, 32u);
    assert(fx_module_inspect(pkg, sz, fw, FX_SDK_CAPS, 16384u, &mod) == FX_BOUNDS);

    /* FX_SEG_NOR_DECL checks (L266-267): writable NOR decl, file!=mem, <16B */
    sp.nor_flags = FX_READ | FX_WRITE | FX_SEG_NOR_DECL;
    sz = build_pkg(pkg, sizeof(pkg), fw, &sp);
    assert(fx_module_inspect(pkg, sz, fw, FX_SDK_CAPS, 16384u, &mod) == FX_BOUNDS);

    sp.nor_flags = FX_READ | FX_SEG_NOR_DECL;
    sp.nor_file_bytes = 12u;
    sp.nor_mem_bytes = 12u;
    sz = build_pkg(pkg, sizeof(pkg), fw, &sp);
    assert(fx_module_inspect(pkg, sz, fw, FX_SDK_CAPS, 16384u, &mod) == FX_BOUNDS);

    sp.nor_file_bytes = 16u;
    sp.nor_mem_bytes = 32u;
    sz = build_pkg(pkg, sizeof(pkg), fw, &sp);
    assert(fx_module_inspect(pkg, sz, fw, FX_SDK_CAPS, 16384u, &mod) == FX_BOUNDS);

    /* Restore valid NOR decl and inspect */
    sp.nor_file_bytes = 16u;
    sp.nor_mem_bytes = 16u;
    sz = build_pkg(pkg, sizeof(pkg), fw, &sp);
    assert(fx_module_inspect(pkg, sz, fw, FX_SDK_CAPS, 16384u, &mod) == FX_OK);

    /* Map executable page-aligned image buffer so we can test load + run_init_array */
    uint8_t *img = mmap(NULL, 16384u, PROT_READ | PROT_WRITE | PROT_EXEC,
                        MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    assert(img != MAP_FAILED);

    /* load_inspected_body bad inspected metadata (L339) */
    FxModule bad_mod = mod;
    bad_mod.segment_count = 0u;
    FxModule loaded;
    assert(fx_module_load_inspected(pkg, sz, &bad_mod, img, 16384u, &loaded) == FX_ARGUMENT);

    /* load_inspected_body unaligned / overlapping destination (L345) */
    assert(fx_module_load_inspected(pkg, sz, &mod, img + 1u, 12288u, &loaded) == FX_ARGUMENT);
    memcpy(img, pkg, sz);
    assert(fx_module_load_inspected(img, sz, &mod, img, 16384u, &loaded) == FX_ARGUMENT);

    /* fx_module_prepare overlapping/unaligned destination (L387) */
    uint8_t whole_digest[32];
    fx_sha256(pkg, sz, whole_digest);
    assert(fx_module_prepare(pkg, sz, whole_digest, fw, FX_SDK_CAPS, img + 8u, 12288u, &loaded) == FX_ARGUMENT);

    /* Valid load + sentinel-only init_array (0 and UINT64_MAX) -> L415..L435 FX_OK */
    assert(fx_module_load_inspected(pkg, sz, &mod, img, 16384u, &loaded) == FX_OK);
    assert(fx_module_run_init_array(&loaded, img) == FX_OK);

    /* Real executable constructor inside RX segment (offset 0 has native RET) */
    put64(img + 4096u, (uint64_t)(uintptr_t)img);
    put64(img + 4096u + 8u, UINT64_MAX);
    assert(fx_module_run_init_array(&loaded, img) == FX_OK);

    /* Reject constructor below image base */
    put64(img + 4096u, (uint64_t)(uintptr_t)img - 4u);
    assert(fx_module_run_init_array(&loaded, img) == FX_BOUNDS);

    /* Reject misaligned constructor inside RX segment (L425..L428) */
    put64(img + 4096u, (uint64_t)(uintptr_t)img + 1u);
    assert(fx_module_run_init_array(&loaded, img) == FX_BOUNDS);

    /* Reject constructor pointing into non-executable RO segment (hits in_segment L38 + L427-428) */
    put64(img + 4096u, (uint64_t)(uintptr_t)img + 4096u);
    assert(fx_module_run_init_array(&loaded, img) == FX_BOUNDS);

    /* Reject init_array table itself outside readable segment */
    FxModule oob_arr = loaded;
    oob_arr.init_array_offset = 12288u;
    assert(fx_module_run_init_array(&oob_arr, img) == FX_BOUNDS);

    munmap(img, 16384u);
    puts("MODULE_CLOSURE_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_mod_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(
                Path(td_str),
                'module_closure',
                [ROOT / 'src' / 'module.c', ROOT / 'src' / 'sha256.c', ROOT / 'src' / 'memory.c'],
                harness,
            )
            self.assertIn('MODULE_CLOSURE_PASS', out)

    def test_exec_plan_mmu_walk_blocks_and_aliases(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#define _POSIX_C_SOURCE 200809L
#include "fenestra_exec.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint64_t g_el = 4u, g_sctlr = 1u, g_ttbr0 = 0u, g_tcr = 0u, g_mair = 0xff00u;
static uint64_t g_bad_table_pa = UINT64_MAX;
static uint64_t g_arena_va = 0u, g_arena_pa = 0u;
static uint32_t g_arena_cap = 0u;

void fx_exec_test_sysregs(uint64_t *el, uint64_t *sctlr, uint64_t *ttbr0, uint64_t *tcr, uint64_t *mair) {
    *el = g_el;
    *sctlr = g_sctlr;
    *ttbr0 = g_ttbr0;
    *tcr = g_tcr;
    *mair = g_mair;
}

int fx_exec_test_translated(uint64_t va, uint64_t pa) {
    if (va == g_bad_table_pa && pa == g_bad_table_pa)
        return 0;
    if (va == pa)
        return 1;
    if (va >= g_arena_va && va < g_arena_va + g_arena_cap &&
        pa == g_arena_pa + (va - g_arena_va))
        return 1;
    return 0;
}

static uint64_t *alloc_table(void) {
    void *p = NULL;
    assert(posix_memalign(&p, 4096u, 4096u) == 0);
    memset(p, 0, 4096u);
    return (uint64_t *)p;
}

int main(void) {
    /* 1. fx_exec_plan: invalid perms (L26), conflicting same-page perms (L31), valid plan (L16, L47) */
    FxModule m;
    memset(&m, 0, sizeof(m));
    m.prepared = 1u;
    m.abi = FX_ABI;
    m.isa = FX_ISA_AARCH64;
    m.bytes = 8192u;
    m.entry_offset = 0u;
    m.segment_count = 1u;
    m.segments[0] = (FxSegment){.image_offset = 0u, .file_bytes = 64u, .memory_bytes = 64u,
                                .flags = FX_READ | FX_WRITE | FX_EXECUTE, .alignment = 4096u};
    uint64_t plan[8];
    assert(fx_exec_plan(&m, 0x200000u, 0x400000u, 8192u, plan, 8u) == FX_BOUNDS);

    m.segment_count = 2u;
    m.segments[0] = (FxSegment){.image_offset = 0u, .file_bytes = 64u, .memory_bytes = 64u,
                                .flags = FX_READ | FX_EXECUTE, .alignment = 4096u};
    m.segments[1] = (FxSegment){.image_offset = 128u, .file_bytes = 64u, .memory_bytes = 64u,
                                .flags = FX_READ | FX_WRITE, .alignment = 4096u};
    assert(fx_exec_plan(&m, 0x200000u, 0x400000u, 8192u, plan, 8u) == FX_INTEGRITY);

    m.segments[1].image_offset = 4096u;
    assert(fx_exec_plan(&m, 0x200000u, 0x400000u, 8192u, plan, 8u) == FX_OK);
    assert((plan[0] & FX_EXEC_PXN) == 0u);
    assert((plan[1] & FX_EXEC_PXN) != 0u);

    /* 2. Build 4-level page table (t0sz = 16 -> start_shift = 39, TTBR1 disabled bit 23 = 1) */
    uint64_t *l0 = alloc_table();
    uint64_t *l1 = alloc_table();
    uint64_t *l2 = alloc_table();
    uint64_t *l3 = alloc_table();

    g_arena_va = 0x200000u; /* L0[0] -> L1[0] -> L2[1] -> L3[0..1] */
    g_arena_pa = 0x400000u;
    g_arena_cap = 8192u;
    /* Use MAIR slot 1 = 0xff (non-zero WBWA index exercises rw_xn_for_mair & publish remap) */
    g_mair = UINT64_C(0x000000000000ff00);
    uint64_t rw_xn_s1 = (FX_EXEC_RW_XN & ~(UINT64_C(7) << 2)) | (UINT64_C(1) << 2);

    l0[0] = ((uint64_t)(uintptr_t)l1) | 3u;
    l1[0] = ((uint64_t)(uintptr_t)l2) | 3u;
    l2[1] = ((uint64_t)(uintptr_t)l3) | 3u;
    l3[0] = (g_arena_pa + 0u) | rw_xn_s1;
    l3[1] = (g_arena_pa + 4096u) | rw_xn_s1;

    g_ttbr0 = (uint64_t)(uintptr_t)l0;
    g_tcr = 16u | (UINT64_C(1) << 23); /* T0SZ=16 (4-level), EPD1=1 */

    uint64_t expected[4], staging[4];
    FxExecStorage st = {expected, staging, 4u};
    FxExecArena arena;

    /* Context failure checks (L126): SCTLR M=0, bad T0SZ, missing WBWA in MAIR */
    memset(&arena, 0, sizeof(arena));
    g_sctlr = 0u;
    assert(fx_exec_bind(&arena, g_arena_va, g_arena_pa, g_arena_cap, l3, st) == FX_CAPABILITY);
    g_sctlr = 1u;
    g_mair = 0u;
    assert(fx_exec_bind(&arena, g_arena_va, g_arena_pa, g_arena_cap, l3, st) == FX_CAPABILITY);
    g_mair = UINT64_C(0x000000000000ff00);

    /* aliases_walk: invalid L0 block entry (shift == 39, type == 1 -> L176 FX_INTEGRITY) */
    l0[1] = UINT64_C(0x8000000000) | 1u;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, g_arena_va, g_arena_pa, g_arena_cap, l3, st) == FX_INTEGRITY);
    l0[1] = 0u;

    /* aliases_walk: L2 block overlapping arena PA -> L177-178 FX_INTEGRITY */
    l2[2] = g_arena_pa | 1u;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, g_arena_va, g_arena_pa, g_arena_cap, l3, st) == FX_INTEGRITY);

    /* aliases_walk: L2 block NOT overlapping arena PA -> L179 continue! */
    l2[2] = UINT64_C(0x80000000) | 1u;

    /* aliases_walk: unreadable child table -> L182 FX_CAPABILITY */
    uint64_t *l3_bad = alloc_table();
    l2[3] = ((uint64_t)(uintptr_t)l3_bad) | 3u;
    g_bad_table_pa = (uint64_t)(uintptr_t)l3_bad;
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, g_arena_va, g_arena_pa, g_arena_cap, l3, st) == FX_CAPABILITY);
    g_bad_table_pa = UINT64_MAX;
    l2[3] = 0u;

    /* Clean bind + live + publish + tamper detection + revoke */
    memset(&arena, 0, sizeof(arena));
    assert(fx_exec_bind(&arena, g_arena_va, g_arena_pa, g_arena_cap, l3, st) == FX_OK);
    assert(fx_exec_live(&arena) == FX_OK);
    assert(fx_exec_publish(&arena, &m) == FX_OK);
    assert(((l3[0] >> 2) & 7u) == 1u); /* MAIR slot 1 preserved */
    assert((l3[0] & FX_EXEC_PXN) == 0u);
    assert(fx_exec_live(&arena) == FX_OK);

    /* Tamper check */
    uint64_t saved_pte = l3[0];
    l3[0] ^= (UINT64_C(1) << 6);
    assert(fx_exec_live(&arena) == FX_INTEGRITY);
    l3[0] = saved_pte;
    assert(fx_exec_revoke(&arena) == FX_OK);
    assert(l3[0] == 0u && l3[1] == 0u);

    free(l3_bad);
    free(l3);
    free(l2);
    free(l1);
    free(l0);
    puts("EXEC_CLOSURE_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_exec_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(
                Path(td_str),
                'exec_closure',
                [ROOT / 'src' / 'exec.c', ROOT / 'src' / 'memory.c'],
                harness,
                extra_cflags=['-DFX_EXEC_UNIT_TEST=1'],
            )
            self.assertIn('EXEC_CLOSURE_PASS', out)

    def test_loader_and_stream_fault_and_corruption_paths(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#define _POSIX_C_SOURCE 200809L
#include "fenestra_loader.h"
#include "fenestra_services.h"
#include "fenestra_sha256.h"
#include "fenestra_stream.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put64(uint8_t *p, uint64_t v) {
    put32(p, (uint32_t)v);
    put32(p + 4u, (uint32_t)(v >> 32));
}

typedef struct {
    const uint8_t *data;
    uint32_t len;
    int fail_read;
    int fail_close;
    uint32_t pos;
} FakeCard;

static int fc_open(void *c, const char *p, uint64_t *size) {
    (void)p;
    FakeCard *fc = c;
    fc->pos = 0u;
    if (size) *size = fc->len;
    return 0;
}
static int fc_read(void *c, uint8_t *dst, uint32_t n, uint32_t *got) {
    FakeCard *fc = c;
    if (fc->fail_read) { *got = 0u; return -1; }
    uint32_t rem = fc->len - fc->pos;
    uint32_t take = n < rem ? n : rem;
    memcpy(dst, fc->data + fc->pos, take);
    fc->pos += take;
    *got = take;
    return 0;
}
static int fc_close(void *c) {
    FakeCard *fc = c;
    return fc->fail_close ? -1 : 0;
}

static uint32_t make_valid_pkg(uint8_t *buf, uint32_t cap, const uint8_t fw[32]) {
    memset(buf, 0, cap);
    uint32_t code_off = FX_MODULE_HEADER + 24u;
    uint32_t total = code_off + 16u;
    memcpy(buf, "FENESTRA", 8u);
    put32(buf + 8u, 2u);
    put32(buf + 12u, FX_MODULE_HEADER);
    put32(buf + 16u, FX_ABI);
    put32(buf + 20u, FX_ISA_AARCH64);
    memcpy(buf + 24u, fw, 32u);
    put32(buf + 88u, total);
    put32(buf + 92u, 4096u);
    put32(buf + 96u, 0u);
    put32(buf + 100u, 1u);
    put32(buf + 104u, 0u);
    put64(buf + 108u, FX_SDK_QUERY);
    put32(buf + 116u, FX_MODULE_ENTRY_SERVICES);
    uint8_t *s0 = buf + FX_MODULE_HEADER;
    put32(s0 + 0u, 0u);
    put32(s0 + 4u, code_off);
    put32(s0 + 8u, 16u);
    put32(s0 + 12u, 16u);
    put32(s0 + 16u, FX_READ | FX_EXECUTE);
    put32(s0 + 20u, 4096u);
    uint8_t h[32];
    fx_sha256(buf + FX_MODULE_HEADER, total - FX_MODULE_HEADER, h);
    memcpy(buf + 56u, h, 32u);
    return total;
}

int main(void) {
    /* --- Part A: src/loader.c --- */
    uint8_t fw[32], raw[512], pkg_buf[512], pin[32];
    memset(fw, 0x33, sizeof(fw));
    uint32_t sz = make_valid_pkg(raw, sizeof(raw), fw);
    fx_sha256(raw, sz, pin);

    void *img_raw = NULL;
    assert(posix_memalign(&img_raw, 4096u, 4096u) == 0);
    uint8_t *img = (uint8_t *)img_raw;

    FakeCard fc = {.data = raw, .len = sz, .fail_read = 0, .fail_close = 0, .pos = 0u};
    FxCardIO io = {.context = &fc, .open = fc_open, .read = fc_read, .close = fc_close};
    FxLoader loader;
    fx_loader_init(&loader, FX_SDK_CAPS, 65536u);

    /* Argument rejection (L21) */
    assert(fx_loader_prepare(&loader, &io, "a.wlm", 0u, pin, fw, pkg_buf, sizeof(pkg_buf), img, 4096u, 10u, 100u) == FX_ARGUMENT);
    assert(fx_loader_prepare(&loader, &io, "a.wlm", sz, NULL, fw, pkg_buf, sizeof(pkg_buf), img, 4096u, 10u, 100u) == FX_ARGUMENT);

    /* Read failure + distinct close failure triggers double panic (L34) */
    fc.fail_read = 1;
    fc.fail_close = 1;
    assert(fx_loader_prepare(&loader, &io, "a.wlm", sz, pin, fw, pkg_buf, sizeof(pkg_buf), img, 4096u, 10u, 100u) == FX_IO);
    assert(loader.runtime.phase == FX_PANIC);
    assert(loader.runtime.fault_count >= 2u);

    /* Clean pinned prepare (L44) */
    fx_loader_init(&loader, FX_SDK_CAPS, 65536u);
    fc.fail_read = 0;
    fc.fail_close = 0;
    assert(fx_loader_prepare(&loader, &io, "a.wlm", sz, pin, fw, pkg_buf, sizeof(pkg_buf), img, 4096u, 10u, 100u) == FX_OK);
    assert(loader.module.prepared == 1u);

    /* fx_loader_activate invalid state (L120) */
    FxLoader empty_loader;
    fx_loader_init(&empty_loader, FX_SDK_CAPS, 65536u);
    assert(fx_loader_activate(&empty_loader, 20u) == FX_STATE);

    /* fx_loader_invoke argument/state/host-capability guards (L155-162) */
    FxModuleServices svcs = {0};
    int mod_rc = 99;
    assert(fx_loader_invoke(&loader, 1u, &svcs, 20u, &mod_rc) == FX_ARGUMENT);
    svcs.abi = FX_ABI;
    svcs.bytes = sizeof(svcs);
    assert(fx_loader_invoke(&empty_loader, 1u, &svcs, 20u, &mod_rc) == FX_STATE);
    assert(fx_loader_invoke(&loader, 1u, &svcs, 20u, &mod_rc) == FX_CAPABILITY);

    free(img_raw);

    /* --- Part B: src/stream.c (all 10 open lines) --- */
    uint32_t sbytes = 0u, sstride = 0u;
    assert(fx_stream_layout(4u, 64u, &sbytes, &sstride) == FX_OK);
    void *smem = NULL;
    assert(posix_memalign(&smem, 64u, sbytes) == 0);
    assert(fx_stream_init(smem, sbytes, 4u, 64u, 1u) == FX_OK);
    FxStream *st = (FxStream *)smem;
    FxStreamSpan span;

    /* 1. snapshot_geometry corruption (L34) */
    uint32_t orig_abi = st->abi;
    st->abi = 0xdeadbeefu;
    assert(fx_stream_produce(st, &span) == FX_ARGUMENT);
    st->abi = orig_abi;

    /* 2. Produce integrity fault: w < r (L75-77, L97) */
    atomic_store(&st->read, 5u);
    atomic_store(&st->written, 3u);
    assert(fx_stream_produce(st, &span) == FX_INTEGRITY);
    assert(atomic_load(&st->fault) == (uint32_t)FX_INTEGRITY);

    /* 3. Produce budget fault: w == UINT64_MAX (L99) */
    assert(fx_stream_init(smem, sbytes, 4u, 64u, 2u) == FX_OK);
    atomic_store(&st->read, UINT64_MAX - 1u);
    atomic_store(&st->written, UINT64_MAX);
    assert(fx_stream_produce(st, &span) == FX_BUDGET);
    assert(atomic_load(&st->fault) == (uint32_t)FX_BUDGET);

    /* 4. Consume integrity fault: w - r > slots (L170) */
    assert(fx_stream_init(smem, sbytes, 4u, 64u, 3u) == FX_OK);
    atomic_store(&st->read, 0u);
    atomic_store(&st->written, 9u);
    assert(fx_stream_consume(st, &span) == FX_INTEGRITY);
    assert(atomic_load(&st->fault) == (uint32_t)FX_INTEGRITY);

    /* 5. Produce 1 valid frame, then hit consumer_nonce == UINT64_MAX (L174) */
    assert(fx_stream_init(smem, sbytes, 4u, 64u, 4u) == FX_OK);
    assert(fx_stream_produce(st, &span) == FX_OK);
    memset(span.data, 0xaa, 16u);
    assert(fx_stream_commit(st, &span, 16u, 0u, 100u) == FX_OK);
    atomic_store(&st->consumer_nonce, UINT64_MAX);
    assert(fx_stream_consume(st, &span) == FX_BUDGET);
    assert(atomic_load(&st->fault) == (uint32_t)FX_BUDGET);

    /* 6. Corrupt frame header bytes > payload -> L176-177 FX_INTEGRITY */
    atomic_store(&st->consumer_nonce, 0u);
    atomic_store(&st->fault, 0u);
    FxStreamFrame *f0 = (FxStreamFrame *)((uint8_t *)st + FX_STREAM_HEADER);
    f0->bytes = 128u; /* > payload (64) */
    assert(fx_stream_consume(st, &span) == FX_INTEGRITY);
    assert(atomic_load(&st->fault) == (uint32_t)FX_INTEGRITY);

    free(smem);
    puts("LOADER_STREAM_CLOSURE_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_ldst_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(
                Path(td_str),
                'loader_stream_closure',
                [
                    ROOT / 'src' / 'loader.c',
                    ROOT / 'src' / 'card.c',
                    ROOT / 'src' / 'runtime.c',
                    ROOT / 'src' / 'module.c',
                    ROOT / 'src' / 'exec.c',
                    ROOT / 'src' / 'sha256.c',
                    ROOT / 'src' / 'memory.c',
                    ROOT / 'src' / 'stream.c',
                ],
                harness,
            )
            self.assertIn('LOADER_STREAM_CLOSURE_PASS', out)


if __name__ == '__main__':
    unittest.main()
