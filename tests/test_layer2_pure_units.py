"""Tier-1 pure Layer-2 unit tests under GCC ASan+UBSan with zero RTOS/MMIO mocks.

Directly compiles and verifies all four pure Layer-2 translation units extracted
in Stage 3A (A4a / A6a / A6b):
  1. src/nvm_virtual_codec.c  (Card-Backed Virtual NVM codec, path & A/B slot picker)
  2. src/mmu_geometry.c       (ARMv8-A 4 KiB MMU geometry, leaf decode & block-split math)
  3. src/nor_redirect_spans.c (NOR redirect span geometry, budget, heap-sort & resolve)
  4. src/nor_redirect_dma.c   (NOR redirect DMA descriptors, alignment & copy_submit engine)
"""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = default_tmp_root()


def _compile_and_run_layer2(
    tc: unittest.TestCase,
    name: str,
    sources: list[str],
    harness_c: str,
) -> str:
    ensure_gcc_ready(tc)
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f'fenestra-l2-{name}-', dir=TMP_ROOT) as td:
        folder = Path(td)
        hpath = folder / f'{name}.c'
        hpath.write_text(harness_c, encoding='ascii', newline='\n')
        exe = folder / f'{name}.elf'
        cmd = [
            'gcc', '-std=c11', '-O1', '-g',
            '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
            '-fno-omit-frame-pointer',
            '-I', to_runner_path(ROOT / 'include'),
            '-I', to_runner_path(ROOT / 'src'),
            to_runner_path(hpath),
            *(to_runner_path(ROOT / s) for s in sources),
            '-o', to_runner_path(exe),
        ]
        comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
        tc.assertEqual(
            comp.returncode, 0,
            f'{name} compile failed (rc={comp.returncode}):\nSTDOUT:\n{comp.stdout}\nSTDERR:\n{comp.stderr}',
        )
        run = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
        tc.assertEqual(
            run.returncode, 0,
            f'{name} run failed (rc={run.returncode}):\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}',
        )
        return run.stdout


NVM_CODEC_HARNESS = r"""
#include "internal/nvm_virtual_codec.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

int main(void) {
    /* 1. Tag6 validation boundaries. */
    assert(fxi_nvm_valid_tag6("606D61") == 1);
    assert(fxi_nvm_valid_tag6("abcdef") == 1);
    assert(fxi_nvm_valid_tag6("012345") == 1);
    assert(fxi_nvm_valid_tag6(NULL) == 0);
    const char empty_tag[7] = "";
    const char short_tag[7] = "12345";
    assert(fxi_nvm_valid_tag6(empty_tag) == 0);
    assert(fxi_nvm_valid_tag6(short_tag) == 0);
    assert(fxi_nvm_valid_tag6("1234567") == 0);
    assert(fxi_nvm_valid_tag6("12345G") == 0);
    assert(fxi_nvm_valid_tag6("12/456") == 0);

    /* 2. Directory and slot path formatting (uppercase tag6, 2-hex vs 4-hex block_id). */
    char out[64];
    fxi_nvm_build_dir_path('A', "a1b2c3", 0, out);
    assert(strcmp(out, "A:\\FENESTRA\\NVM") == 0);
    fxi_nvm_build_dir_path('B', "a1b2c3", 1, out);
    assert(strcmp(out, "B:\\FENESTRA\\NVM\\A1B2C3") == 0);

    assert(fx_nvm_virtual_path('A', "a1b2c3", 0x01u, 0u, out) == 1);
    assert(strcmp(out, "A:\\FENESTRA\\NVM\\A1B2C3\\B_01.0") == 0);
    assert(fx_nvm_virtual_path('B', "606d61", 0xffu, 1u, out) == 1);
    assert(strcmp(out, "B:\\FENESTRA\\NVM\\606D61\\B_FF.1") == 0);
    assert(fx_nvm_virtual_path('A', "606d61", 0x0100u, 0u, out) == 1);
    assert(strcmp(out, "A:\\FENESTRA\\NVM\\606D61\\B_0100.0") == 0);
    assert(fx_nvm_virtual_path('A', "606d61", 0xffffu, 1u, out) == 1);
    assert(strcmp(out, "A:\\FENESTRA\\NVM\\606D61\\B_FFFF.1") == 0);

    /* Reject invalid drive, tag, block_id, slot, NULL out. */
    assert(fx_nvm_virtual_path('a', "606D61", 1u, 0u, out) == 0);
    assert(fx_nvm_virtual_path('0', "606D61", 1u, 0u, out) == 0);
    assert(fx_nvm_virtual_path('A', "BADTAG", 1u, 0u, out) == 0);
    assert(fx_nvm_virtual_path('A', "606D61", 0u, 0u, out) == 0);
    assert(fx_nvm_virtual_path('A', "606D61", 0x10000u, 0u, out) == 0);
    assert(fx_nvm_virtual_path('A', "606D61", 1u, 2u, out) == 0);
    assert(fx_nvm_virtual_path('A', "606D61", 1u, 0u, NULL) == 0);

    /* 3. Encode + validate header + CRC32 sensitivity. */
    uint8_t sha[32];
    for (uint32_t i = 0u; i < 32u; ++i) sha[i] = (uint8_t)(0xa0u + i);
    const uint8_t payload[16] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16};
    FxNvmRecordHeader hdr;
    fxi_nvm_encode_header(&hdr, 0x22u, 7u, 0u, sha, payload, (uint32_t)sizeof(payload));
    assert(fxi_nvm_validate_header(&hdr, 0x22u, 16u, sha) == FX_OK);
    assert(fxi_nvm_validate_header(&hdr, 0x22u, 0u, sha) == FX_OK);
    assert(fx_nvm_virtual_crc32(NULL, payload, 16u) == 0u);
    assert(fx_nvm_virtual_crc32(&hdr, payload, 16u) == hdr.crc32);

    /* Payload bitflip MUST alter CRC32. */
    uint8_t bad_payload[16];
    memcpy(bad_payload, payload, sizeof(payload));
    bad_payload[7] ^= 0x01u;
    assert(fx_nvm_virtual_crc32(&hdr, bad_payload, 16u) != hdr.crc32);

    /* Header field tampering MUST fail closed with FX_INTEGRITY. */
    assert(fxi_nvm_validate_header(NULL, 0x22u, 16u, sha) == FX_ARGUMENT);
    assert(fxi_nvm_validate_header(&hdr, 0x22u, 16u, NULL) == FX_ARGUMENT);
    assert(fxi_nvm_validate_header(&hdr, 0x23u, 16u, sha) == FX_INTEGRITY);
    assert(fxi_nvm_validate_header(&hdr, 0x22u, 32u, sha) == FX_INTEGRITY);
    FxNvmRecordHeader bad = hdr;
    bad.magic[0] = 'X';
    assert(fxi_nvm_validate_header(&bad, 0x22u, 16u, sha) == FX_INTEGRITY);
    bad = hdr; bad.version = 99u;
    assert(fxi_nvm_validate_header(&bad, 0x22u, 16u, sha) == FX_INTEGRITY);
    bad = hdr; bad.header_bytes = 60u;
    assert(fxi_nvm_validate_header(&bad, 0x22u, 16u, sha) == FX_INTEGRITY);
    bad = hdr; bad.flags = 0x2u;
    assert(fxi_nvm_validate_header(&bad, 0x22u, 16u, sha) == FX_INTEGRITY);
    bad = hdr; bad.reserved = 1u;
    assert(fxi_nvm_validate_header(&bad, 0x22u, 16u, sha) == FX_INTEGRITY);
    bad = hdr; bad.generation = 0u;
    assert(fxi_nvm_validate_header(&bad, 0x22u, 16u, sha) == FX_INTEGRITY);
    bad = hdr; bad.target_sha256[31] ^= 1u;
    assert(fxi_nvm_validate_header(&bad, 0x22u, 16u, sha) == FX_INTEGRITY);
    bad = hdr; bad.payload_bytes = FX_NVM_VIRTUAL_MAX_BLOCK_BYTES + 1u;
    assert(fxi_nvm_validate_header(&bad, 0x22u, 0u, sha) == FX_INTEGRITY);
    bad = hdr; bad.payload_bytes = 0u;
    assert(fxi_nvm_validate_header(&bad, 0x22u, 0u, sha) == FX_INTEGRITY);

    /* Erased record encoding & validation (payload_bytes MUST be 0). */
    FxNvmRecordHeader erased;
    fxi_nvm_encode_header(&erased, 0x22u, 8u, 1u, sha, payload, 16u);
    assert(erased.payload_bytes == 0u);
    assert((erased.flags & FX_NVM_VIRTUAL_FLAG_ERASED) != 0u);
    assert(fxi_nvm_validate_header(&erased, 0x22u, 16u, sha) == FX_OK);
    bad = erased; bad.payload_bytes = 4u;
    assert(fxi_nvm_validate_header(&bad, 0x22u, 16u, sha) == FX_INTEGRITY);

    /* 4. A/B slot arbitration including tri-state UNCERTAIN fail-closed. */
    FxNvmRecordHeader h0 = hdr, h1 = hdr;
    h0.generation = 10u;
    h1.generation = 11u;
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_MISSING, NULL, FX_NVM_LOAD_MISSING, NULL) == -1);
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_CORRUPT, NULL, FX_NVM_LOAD_MISSING, NULL) == -1);
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_VALID, &h0, FX_NVM_LOAD_MISSING, NULL) == 0);
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_CORRUPT, NULL, FX_NVM_LOAD_VALID, &h1) == 1);
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_VALID, &h0, FX_NVM_LOAD_VALID, &h1) == 1);
    h0.generation = 20u;
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_VALID, &h0, FX_NVM_LOAD_VALID, &h1) == 0);
    h1.generation = 20u;
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_VALID, &h0, FX_NVM_LOAD_VALID, &h1) == 0);
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_UNCERTAIN, NULL, FX_NVM_LOAD_VALID, &h1) == -2);
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_VALID, &h0, FX_NVM_LOAD_UNCERTAIN, NULL) == -2);
    assert(fxi_nvm_pick_slot(FX_NVM_LOAD_UNCERTAIN, NULL, FX_NVM_LOAD_MISSING, NULL) == -2);

    puts("L2_NVM_CODEC_PASS");
    return 0;
}
"""

MMU_GEOMETRY_HARNESS = r"""
#include "internal/mmu_geometry.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>

int main(void) {
    /* 1. Geometry decode across 3-level & 4-level T0SZ, PARange, MAIR WBWA index. */
    FxiMmuGeometry g;
    assert(fxi_mmu_decode_geometry(25u, 2u, 0xffu, NULL) == FX_ARGUMENT);
    assert(fxi_mmu_decode_geometry(25u, 2u, UINT64_C(0x000000ff00000000), &g) == FX_OK);
    assert(g.t0sz == 25u && g.va_bits == 39u && g.pa_bits == 40u && g.start_level == 1u);
    assert(g.wbwa_mair_idx == 4u && g.va_limit == (UINT64_C(1) << 39u) && g.pa_limit == (UINT64_C(1) << 40u));

    assert(fxi_mmu_decode_geometry(16u, 5u, 0xffu, &g) == FX_OK);
    assert(g.va_bits == 48u && g.pa_bits == 48u && g.start_level == 0u && g.wbwa_mair_idx == 0u);
    assert(fxi_mmu_decode_geometry(24u, 0u, 0xffu, &g) == FX_OK);
    assert(g.va_bits == 40u && g.pa_bits == 32u && g.start_level == 0u);
    assert(fxi_mmu_decode_geometry(33u, 6u, 0xffu, &g) == FX_OK);
    assert(g.va_bits == 31u && g.pa_bits == 48u && g.start_level == 1u);

    /* Reject invalid T0SZ (<16 or >33), non-4K TG0, EPD0=1, missing WBWA MAIR. */
    assert(fxi_mmu_decode_geometry(15u, 2u, 0xffu, &g) == FX_CAPABILITY);
    assert(fxi_mmu_decode_geometry(34u, 2u, 0xffu, &g) == FX_CAPABILITY);
    assert(fxi_mmu_decode_geometry(25u | (UINT64_C(1) << 14u), 2u, 0xffu, &g) == FX_CAPABILITY);
    assert(fxi_mmu_decode_geometry(25u | (UINT64_C(1) << 7u), 2u, 0xffu, &g) == FX_CAPABILITY);
    assert(fxi_mmu_decode_geometry(25u, 2u, UINT64_C(0x4444444444444444), &g) == FX_CAPABILITY);

    /* 2. Root deduplication & alignment/null guards. */
    uint64_t roots[FXI_MMU_MAX_ROOTS];
    uint32_t cnt = 99u;
    assert(fxi_mmu_dedup_roots(0x10000u, 0, NULL, NULL, &cnt) == FX_ARGUMENT);
    assert(fxi_mmu_dedup_roots(0x10000u, 0, NULL, roots, NULL) == FX_ARGUMENT);
    assert(fxi_mmu_dedup_roots(0u, 0, NULL, roots, &cnt) == FX_STATE && cnt == 0u);
    assert(fxi_mmu_dedup_roots(0x10001u, 0, NULL, roots, &cnt) == FX_STATE);
    assert(fxi_mmu_dedup_roots(0x10000u, 1, NULL, roots, &cnt) == FX_ARGUMENT);
    assert(fxi_mmu_dedup_roots(0x10000u, 0, NULL, roots, &cnt) == FX_OK && cnt == 1u && roots[0] == 0x10000u);

    const uint64_t priv_dup[3] = {0x10000u, 0x20000u, 0x20000u};
    assert(fxi_mmu_dedup_roots(0x10000u, 1, priv_dup, roots, &cnt) == FX_OK);
    assert(cnt == 2u && roots[0] == 0x10000u && roots[1] == 0x20000u);
    const uint64_t priv_all[3] = {0x20000u, 0x30000u, 0x40000u};
    assert(fxi_mmu_dedup_roots(0x10000u, 1, priv_all, roots, &cnt) == FX_OK && cnt == 4u);
    const uint64_t priv_bad[3] = {0x20000u, 0x30004u, 0x40000u};
    assert(fxi_mmu_dedup_roots(0x10000u, 1, priv_bad, roots, &cnt) == FX_STATE);

    /* 3. Leaf PA decoding at L0/L1/L2/L3. */
    uint64_t pa = 0u;
    assert(fxi_mmu_decode_leaf_pa(0u, 4u, 0x1234u, &pa) == FX_ARGUMENT);
    assert(fxi_mmu_decode_leaf_pa(0u, 2u, 0x1234u, &pa) == FX_EMPTY);
    assert(fxi_mmu_decode_leaf_pa(2u, 2u, 0x1234u, &pa) == FX_EMPTY);
    /* L0 512 GiB block is forbidden in ARMv8 4 KiB granule. */
    assert(fxi_mmu_decode_leaf_pa(UINT64_C(0x40000000) | 1u, 0u, 0x1234u, &pa) == FX_INTEGRITY);
    /* Table descriptor at L0/L1/L2 returns FX_STATE for caller walk. */
    assert(fxi_mmu_decode_leaf_pa(UINT64_C(0x50000000) | 3u, 1u, 0x1234u, &pa) == FX_STATE);
    /* L1 1 GiB block. */
    assert(fxi_mmu_decode_leaf_pa(UINT64_C(0x80000000) | 1u, 1u, UINT64_C(0x12345678), &pa) == FX_OK);
    assert(pa == (UINT64_C(0x80000000) | UINT64_C(0x12345678)));
    /* L2 2 MiB block. */
    assert(fxi_mmu_decode_leaf_pa(UINT64_C(0xa00200000) | 1u, 2u, UINT64_C(0x40123456), &pa) == FX_OK);
    assert(pa == (UINT64_C(0xa00200000) | UINT64_C(0x123456)));
    /* L3 4 KiB page (kind==3 valid; kind==1 invalid). */
    assert(fxi_mmu_decode_leaf_pa(UINT64_C(0xa00405000) | 1u, 3u, 0xabcdu, &pa) == FX_EMPTY);
    assert(fxi_mmu_decode_leaf_pa(UINT64_C(0xa00405000) | 3u, 3u, 0xabcdu, &pa) == FX_OK);
    assert(pa == UINT64_C(0xa00405bcd));

    /* 4. Block-split expansion clears bit 52 (Contiguous) and preserves upper/lower attrs. */
    uint64_t split[512];
    assert(fxi_mmu_block_split_entries(UINT64_C(0x40000000) | 1u, 1u, NULL) == FX_ARGUMENT);
    assert(fxi_mmu_block_split_entries(UINT64_C(0x40000000) | 1u, 0u, split) == FX_INTEGRITY);
    assert(fxi_mmu_block_split_entries(UINT64_C(0x40000000) | 1u, 3u, split) == FX_INTEGRITY);
    assert(fxi_mmu_block_split_entries(UINT64_C(0x40000000) | 3u, 2u, split) == FX_INTEGRITY);

    uint64_t l2_blk = UINT64_C(0xa00200000) | (UINT64_C(1) << 52u) | (UINT64_C(1) << 54u) |
                      (UINT64_C(1) << 10u) | (UINT64_C(3) << 8u) | (UINT64_C(2) << 2u) | 1u;
    assert(fxi_mmu_block_split_entries(l2_blk, 2u, split) == FX_OK);
    for (uint32_t i = 0u; i < 512u; ++i) {
        assert((split[i] & 3u) == 3u);
        assert((split[i] & (UINT64_C(1) << 52u)) == 0u);
        assert((split[i] & (UINT64_C(1) << 54u)) != 0u);
        assert((split[i] & FXI_MMU_PA_MASK) == UINT64_C(0xa00200000) + (uint64_t)i * 4096u);
    }

    uint64_t l1_blk = UINT64_C(0x40000000) | (UINT64_C(1) << 52u) | (UINT64_C(1) << 10u) | 1u;
    assert(fxi_mmu_block_split_entries(l1_blk, 1u, split) == FX_OK);
    assert((split[0] & 3u) == 1u && (split[0] & (UINT64_C(1) << 52u)) == 0u);
    assert((split[511] & FXI_MMU_PA_MASK) == UINT64_C(0x40000000) + 511u * UINT64_C(0x200000));

    /* 5. Scratch RW PTE and protect-attribute normalization. */
    uint64_t scratch = fxi_mmu_make_rw_scratch_pte(UINT64_C(0xa01234567), 5u);
    assert((scratch & FXI_MMU_PA_MASK) == UINT64_C(0xa01234000));
    assert(((scratch >> 2u) & 7u) == 5u);
    assert((scratch & 3u) == 3u && (scratch & (UINT64_C(1) << 10u)) != 0u);
    assert(((scratch >> 53u) & 3u) == 3u);

    assert(fxi_mmu_normalize_protect_attr(UINT32_C(0xffffffff)) == UINT32_C(0x9fffffdf));
    assert(fxi_mmu_normalize_protect_attr(0x28u) == 0x20u);
    assert(fxi_mmu_normalize_protect_attr(0x24u) == 0x04u);
    assert(fxi_mmu_normalize_protect_attr(0x20u) == 0x20u);

    puts("L2_MMU_GEOMETRY_PASS");
    return 0;
}
"""

NOR_SPANS_HARNESS = r"""
#include "internal/nor_redirect_internal.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint32_t g_allocs, g_frees;
static int g_return_unaligned;
static uint8_t g_unaligned_buf[64];

static void *test_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    if (g_return_unaligned) return g_unaligned_buf + 1u;
    ++g_allocs;
    return calloc(1u, bytes ? bytes : 1u);
}
static void test_free(void *p) {
    if (p == g_unaligned_buf + 1u) return;
    ++g_frees;
    free(p);
}

static uint32_t g_desc_ok = 1u;
static FxNorResourceInfo g_desc_info;
static uint32_t test_describe(uint32_t id, FxNorResourceInfo *out) {
    if (!g_desc_ok || id != 5u) return 0u;
    *out = g_desc_info;
    return 1u;
}
static FxResult stub_target(void *ctx, uint64_t va, uint32_t bytes) {
    (void)ctx;
    return (va >= UINT64_C(0x40100000) && bytes <= 0x10000u) ? FX_OK : FX_CAPABILITY;
}
static FxResult stub_roots(void *c, uint64_t *r, uint32_t cap, uint32_t *n) { (void)c;(void)r;(void)cap;(void)n; return FX_OK; }
static FxResult stub_query(void *c, uint64_t rt, uint64_t va, uint64_t *p, uint32_t *a) { (void)c;(void)rt;(void)va;(void)p;(void)a; return FX_OK; }
static FxResult stub_read(void *c, uint64_t va, void *d, uint32_t n) { (void)c;(void)va;(void)d;(void)n; return FX_OK; }
static FxResult stub_phys(void *c, uintptr_t v, uint64_t *p) { (void)c;(void)v;(void)p; return FX_OK; }
static FxResult stub_unmap(void *c, uint64_t rt, uint64_t va) { (void)c;(void)rt;(void)va; return FX_OK; }
static FxResult stub_map(void *c, uint64_t rt, uint64_t va, uint64_t p, uint32_t a) { (void)c;(void)rt;(void)va;(void)p;(void)a; return FX_OK; }
static FxResult stub_sync(void *c, uintptr_t r, uint32_t n, uint32_t i) { (void)c;(void)r;(void)n;(void)i; return FX_OK; }
static FxResult stub_cb(void *c, FxResult (*b)(void *), void *arg) { (void)c;(void)b;(void)arg; return FX_OK; }
static int stub_is_ddr(void *c, uint64_t p, uint32_t n) { (void)c;(void)p;(void)n; return 1; }
static FxResult stub_patch(void *c, uint64_t va, uint64_t pa, const void *s, uint32_t n) { (void)c;(void)va;(void)pa;(void)s;(void)n; return FX_OK; }

static FxNorCpuPort g_cpu_port;
static FxNorCpuPort get_cpu(const void *ctx) { (void)ctx; return g_cpu_port; }

static FxNorGlobalSpan *make_span(uint64_t va, uint32_t bytes, uint32_t kind, uint8_t fill) {
    FxNorGlobalSpan *sp = calloc(1u, sizeof(*sp) + bytes);
    assert(sp != NULL);
    sp->va = va;
    sp->bytes = bytes;
    sp->kind = kind;
    atomic_store(&sp->enabled, FXI_SPAN_LIVE);
    memset(sp->data, fill, bytes);
    return sp;
}

int main(void) {
    /* 1. Bucket, overlap boundaries, is_zero32. */
    assert(fxi_nor_page_bucket(0x40100000u) < FX_NOR_SHADOW_BUCKETS);
    assert(fxi_nor_range_overlaps(100u, 10u, 110u, 10u) == 0);
    assert(fxi_nor_range_overlaps(100u, 10u, 109u, 10u) == 1);
    assert(fxi_nor_range_overlaps(100u, 0u, 100u, 10u) == 0);
    assert(fxi_nor_range_overlaps(100u, 10u, 100u, 0u) == 0);
    uint8_t z[32] = {0};
    assert(fxi_nor_is_zero32(z) == 1);
    z[31] = 1u;
    assert(fxi_nor_is_zero32(z) == 0);

    /* 2. Budget reserve / alloc / unaligned rejection / free accounting. */
    FxNorRedirectRegistry reg = {0};
    assert(fxi_nor_alloc_budget(&reg, test_alloc, test_free, 0u) == NULL);
    g_return_unaligned = 1;
    assert(fxi_nor_alloc_budget(&reg, test_alloc, test_free, 32u) == NULL);
    assert(atomic_load(&reg.used) == 0u);
    g_return_unaligned = 0;

    void *p = fxi_nor_alloc_budget(&reg, test_alloc, test_free, 128u);
    assert(p != NULL && atomic_load(&reg.used) == 128u);
    assert(fxi_nor_reserve(&reg, (uint32_t)FX_NOR_REDIRECT_BUDGET) == 0);
    fxi_nor_free_budget(&reg, test_free, p, 128u);
    assert(atomic_load(&reg.used) == 0u);

    /* 3. Heap-sort + build_span_table + overlap rejection + restore filter. */
    FxNorGlobalSpan *s_hi = make_span(0x40200200u, 16u, FXI_NOR_SPAN_NOR, 0x22u);
    FxNorGlobalSpan *s_lo = make_span(0x40200010u, 32u, FXI_NOR_SPAN_NOR, 0x11u);
    FxNorGlobalSpan *s_mid = make_span(0x40200080u, 8u, FXI_NOR_SPAN_NOR, 0x33u);
    FxNorGlobalSpan *s_live = make_span(0xa0001000u, 8u, FXI_NOR_SPAN_LIVE_DATA, 0x44u);
    FxNorGlobalSpan *batch[4] = {s_hi, s_live, s_lo, s_mid};
    FxNorSpanTable *tbl = NULL;
    assert(fxi_nor_build_span_table(&reg, test_alloc, test_free, batch, 4u, 1, &tbl) == FX_OK);
    assert(tbl != NULL && tbl->count == 3u);
    assert(tbl->entries[0].va == 0x40200010u && tbl->entries[1].va == 0x40200080u && tbl->entries[2].va == 0x40200200u);
    fxi_nor_free_budget(&reg, test_free, tbl, tbl->retired.alloc_bytes);
    assert(atomic_load(&reg.used) == 0u);

    /* Overlapping spans MUST fail FX_ARGUMENT and leak zero budget. */
    FxNorGlobalSpan *s_ov = make_span(0x40200020u, 16u, FXI_NOR_SPAN_NOR, 0x55u);
    FxNorGlobalSpan *bad_batch[2] = {s_lo, s_ov};
    tbl = (FxNorSpanTable *)(uintptr_t)1u;
    assert(fxi_nor_build_span_table(&reg, test_alloc, test_free, bad_batch, 2u, 1, &tbl) == FX_ARGUMENT);
    assert(tbl == NULL && atomic_load(&reg.used) == 0u);

    /* Restore (is_commit=0) with empty registry returns NULL cleanly. */
    assert(fxi_nor_build_span_table(&reg, test_alloc, test_free, batch, 4u, 0, &tbl) == FX_OK && tbl == NULL);

    /* 4. Overlay into page buffer. */
    uint8_t page[64];
    memset(page, 0xaa, sizeof(page));
    assert(fxi_nor_overlay_span_into(0x40200000u, page, 64u, s_lo) == 1);
    assert(page[0x0f] == 0xaa && page[0x10] == 0x11 && page[0x2f] == 0x11 && page[0x30] == 0xaa);
    assert(fxi_nor_overlay_span_into(0x40200000u, page, 64u, s_live) == 0);
    assert(fxi_nor_overlay_span_into(0x40200000u, page, 64u, s_hi) == 0);

    /* 5. Target validation & resource describe/touched. */
    FxNorWindow win = {0};
    win.geometry.offset = 0x100000u;
    win.geometry.mapped = 0x40100000u;
    win.geometry.bytes = 0x400000u;
    g_cpu_port = (FxNorCpuPort){
        .roots = stub_roots, .query = stub_query, .read = stub_read, .physical = stub_phys,
        .unmap = stub_unmap, .map = stub_map, .sync = stub_sync, .snapshot = stub_cb,
        .transaction = stub_cb, .target = stub_target, .is_ddr_pa = stub_is_ddr,
        .patch_ddr = stub_patch, .target_live_data = stub_target,
    };
    FxNorRedirectPort port = {
        .window = &win, .describe = test_describe, .max_resource = 10u,
        .cpu_port = get_cpu, .code_begin = 0x40100000u, .code_end = 0x40300000u,
    };
    assert(fxi_nor_check_span_target(&port, 0x40100000u, 0u) == FX_ARGUMENT);
    assert(fxi_nor_check_span_target(&port, UINT64_MAX - 8u, 16u) == FX_BOUNDS);
    assert(fxi_nor_check_span_target(&port, 0x40100000u, 64u) == FX_OK);
    assert(fxi_nor_check_live_data_target(&port, 0x40100000u, 64u) == FX_OK);
    assert(fxi_nor_check_live_data_target(&port, 0x1000u, 64u) == FX_CAPABILITY);

    g_desc_info = (FxNorResourceInfo){.cache = 0xa0050000u, .rom = 0x40200000u, .offset = 0x10u, .bytes = 32u, .group_bytes = 64u};
    FxNorRedirectDescription desc = {0};
    assert(fxi_nor_describe_resource(&port, 5u, &desc) == FX_OK);
    assert(desc.original_pointer == 0xa0050000u && desc.source_offset == 0x200010u && desc.bytes == 32u);
    assert(fxi_nor_describe_resource(&port, 11u, &desc) == FX_ARGUMENT);
    FxNorResourceInfo rinfo;
    uint64_t rom_va = 0u;
    assert(fxi_nor_resource_touched(&port, 5u, batch, 4u, &rinfo, &rom_va) == 1 && rom_va == 0x40200010u);

    /* 6. Split block bitmap, O(1) resolve (no alternate-bank hijack), describe_overlay. */
    assert(fxi_nor_block_already_split(&reg, 0x40100000u, 0x40300000u) == 0);
    fxi_nor_mark_block_split(&reg, 0x40100000u, 0x40300000u);
    assert(fxi_nor_block_already_split(&reg, 0x40100000u, 0x40300000u) == 1);

    FxNorResourceTable *rtbl = NULL;
    assert(fxi_nor_ensure_resource_table(&reg, test_alloc, test_free, 16u, &rtbl) == FX_OK);
    uint8_t ov_data[16] = {0};
    FxNorResourceOverride ov = {.original_cache = 0xa0050000u, .original_rom = 0x40200010u, .data = ov_data, .bytes = 16u};
    atomic_store(&rtbl->slots[5], &ov);
    atomic_store(&reg.override_count, 1u);
    assert(fx_nor_redirect_resolve(&reg, 5u, 0x40200010u) == (uintptr_t)ov_data);
    assert(fx_nor_redirect_resolve(&reg, 5u, 0xa0050000u) == (uintptr_t)ov_data);
    assert(fx_nor_redirect_resolve(&reg, 5u, 0x40999999u) == 0x40999999u); /* Alternate bank NOT hijacked */

    atomic_store(&s_lo->next, s_live);
    atomic_store(&reg.global_spans, s_lo);
    FxNorRedirectOverlayInfo oinfo = {0};
    assert(fx_nor_redirect_describe_overlay(&reg, &oinfo) == FX_OK);
    assert(oinfo.live_spans == 2u && oinfo.resource_overrides == 1u);

    fxi_nor_free_budget(&reg, test_free, rtbl, rtbl->alloc_bytes);
    assert(atomic_load(&reg.used) == 0u && g_allocs == g_frees);
    free(s_hi); free(s_lo); free(s_mid); free(s_live); free(s_ov);
    puts("L2_NOR_SPANS_PASS");
    return 0;
}
"""

NOR_DMA_HARNESS = r"""
#include "internal/nor_redirect_internal.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_rom[4096];
static uint8_t g_dst[4096];
static uint32_t g_submits;
static uint32_t g_last_desc[18];
static uint32_t g_allocs, g_frees;
static uint32_t g_trace_n;
static char g_trace[16];
static int g_xlate_break;

static void *dma_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    ++g_allocs;
    return calloc(1u, bytes ? bytes : 1u);
}
static void dma_free(void *p) { ++g_frees; free(p); }

static FxResult dma_source(const FxNorCopyPort *p, uintptr_t ptr, uint32_t bytes,
                           uint64_t *pa_out, uint32_t *actual_out) {
    (void)p;
    *pa_out = (uint64_t)ptr;
    *actual_out = bytes;
    return FX_OK;
}
static FxResult dma_dest(const FxNorCopyPort *p, uintptr_t dst, uint32_t bytes) {
    (void)p; (void)dst; (void)bytes;
    return FX_OK;
}
static uint32_t dma_xlate(uint32_t ch, uint32_t is_dst, uint64_t addr) {
    (void)ch; (void)is_dst;
    if (g_xlate_break && addr >= (uint64_t)(uintptr_t)g_rom + 32u) return ((uint32_t)(addr + 0x1000u)) | 0x10000000u;
    return (uint32_t)(addr & 0xffffffffu) | 0x10000000u;
}
static uint32_t dma_submit(uint32_t ch, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
    (void)ch;
    ++g_submits;
    if (g_trace_n < sizeof(g_trace) - 1u) g_trace[g_trace_n++] = 'S';
    if (desc) memcpy(g_last_desc, desc, sizeof(g_last_desc));
    memcpy((void *)(uintptr_t)dst, (const void *)(uintptr_t)src, bytes);
    return 0u;
}
static void spy_civac(uintptr_t addr, uint32_t bytes) {
    assert((addr & 63u) == 0u && (bytes & 63u) == 0u);
    if (g_trace_n < sizeof(g_trace) - 1u) g_trace[g_trace_n++] = 'I';
}
static void spy_cvac(uintptr_t addr, uint32_t bytes) {
    assert((addr & 63u) == 0u && (bytes & 63u) == 0u);
    if (g_trace_n < sizeof(g_trace) - 1u) g_trace[g_trace_n++] = 'C';
}

static FxNorGlobalSpan *make_span(uint64_t va, uint32_t bytes, uint8_t fill) {
    FxNorGlobalSpan *sp = calloc(1u, sizeof(*sp) + bytes);
    assert(sp != NULL);
    sp->va = va;
    sp->bytes = bytes;
    sp->kind = FXI_NOR_SPAN_NOR;
    atomic_store(&sp->enabled, FXI_SPAN_LIVE);
    memset(sp->data, fill, bytes);
    return sp;
}

int main(void) {
    /* 1. Descriptor classifiers & beat alignment adjustment. */
    uint32_t d[18] = {0};
    assert(fxi_nor_dma_linear_desc(NULL) == 0 && fxi_nor_dma_forward_src_desc(NULL) == 0);
    assert(fxi_nor_dma_linear_desc(d) == 1 && fxi_nor_dma_forward_src_desc(d) == 1);
    d[13] = 1u;
    assert(fxi_nor_dma_linear_desc(d) == 0 && fxi_nor_dma_forward_src_desc(d) == 1);
    d[9] = 1u;
    assert(fxi_nor_dma_linear_desc(d) == 0 && fxi_nor_dma_forward_src_desc(d) == 0);

    uint32_t beat[18] = {0};
    beat[3] = 3u; beat[7] = 2u; /* 8B dst beat, 4B src beat */
    fxi_nor_dma_adjust_beat_alignment(beat, 0x100u, 0x200u, 64u);
    assert(beat[3] == 3u && beat[7] == 2u);
    fxi_nor_dma_adjust_beat_alignment(beat, 0x104u, 0x200u, 64u);
    assert(beat[3] == 0u && beat[7] == 2u);
    beat[3] = 5u; beat[7] = 2u;
    fxi_nor_dma_adjust_beat_alignment(beat, 0x100u, 0x202u, 64u);
    assert(beat[3] == 5u && beat[7] == 0u);

    /* 2. Prepare ROM + port + 10 disjoint spans (tests heap capacity > 8 too!). */
    for (uint32_t i = 0u; i < sizeof(g_rom); ++i) g_rom[i] = (uint8_t)(i & 0xffu);
    uint64_t rom_base = (uint64_t)(uintptr_t)g_rom;
    uint64_t dst_base = (uint64_t)(uintptr_t)g_dst;
    FxNorCopySubmitPort port = {
        .submit = dma_submit,
        .base = {.allocate = dma_alloc, .release = dma_free, .source = dma_source, .destination = dma_dest},
        .solid_begin = rom_base,
        .solid_end = rom_base + sizeof(g_rom),
        .xlate = dma_xlate,
    };

    /* Fast-path passthrough when span_table == NULL. */
    FxNorRedirectRegistry reg = {0};
    uint32_t lin[18] = {0};
    lin[3] = 3u; lin[7] = 3u;
    g_submits = 0u;
    assert(fxi_nor_dma_copy_submit(&reg, &port, 0u, dst_base, rom_base, 64u, lin, spy_civac, spy_cvac) == 0u);
    assert(g_submits == 1u && memcmp(g_dst, g_rom, 64u) == 0);
    assert(atomic_load(&reg.active_copiers) == 0u);

    /* Build 10 disjoint spans inside [0..1024). */
    FxNorGlobalSpan *spans[10];
    for (uint32_t i = 0u; i < 10u; ++i)
        spans[i] = make_span(rom_base + 16u + i * 64u, 11u, (uint8_t)(0xd0u + i));
    FxNorSpanTable *tbl = NULL;
    assert(fxi_nor_build_span_table(&reg, dma_alloc, dma_free, spans, 10u, 1, &tbl) == FX_OK);
    atomic_store(&reg.span_table, tbl);

    /* 3. Linear multi-segment (>8 spans -> heap CopyPart array) + beat alignment drop. */
    memset(g_dst, 0, sizeof(g_dst));
    g_submits = 0u;
    assert(fxi_nor_dma_copy_submit(&reg, &port, 0u, dst_base, rom_base, 1024u, lin, spy_civac, spy_cvac) == 0u);
    assert(g_submits == 21u); /* 10 spans + 11 gaps/tail */
    for (uint32_t i = 0u; i < 1024u; ++i) {
        uint8_t exp = g_rom[i];
        for (uint32_t s = 0u; s < 10u; ++s) {
            uint32_t off = 16u + s * 64u;
            if (i >= off && i < off + 11u) exp = (uint8_t)(0xd0u + s);
        }
        assert(g_dst[i] == exp);
    }
    for (uint32_t s = 0u; s < 10u; ++s) assert(atomic_load(&spans[s]->hits) == 1u);

    /* 4. Preflight xlate failure MUST fail closed with 0 submits and dst untouched. */
    memset(g_dst, 0xee, 128u);
    g_submits = 0u;
    g_xlate_break = 1;
    assert(fxi_nor_dma_copy_submit(&reg, &port, 0u, dst_base, rom_base, 128u, lin, spy_civac, spy_cvac) == 3u);
    assert(g_submits == 0u && g_dst[0] == 0xee && g_dst[127] == 0xee);
    g_xlate_break = 0;

    /* 5. Non-linear forward-source materialized path verifies exact cache-op order I->S->I->C->S. */
    uint32_t nonlin[18] = {0};
    nonlin[13] = 0x42u;
    memset(g_dst, 0, 128u);
    g_submits = 0u; g_trace_n = 0u; memset(g_trace, 0, sizeof(g_trace));
    assert(fxi_nor_dma_copy_submit(&reg, &port, 0u, dst_base, rom_base, 128u, nonlin, spy_civac, spy_cvac) == 0u);
    assert(g_submits == 2u && strcmp(g_trace, "ISICS") == 0);
    assert(g_last_desc[13] == 0x42u);
    assert(g_dst[15] == g_rom[15] && g_dst[16] == 0xd0u && g_dst[26] == 0xd0u && g_dst[27] == g_rom[27]);
    assert(g_dst[80] == 0xd1u && g_dst[90] == 0xd1u);

    /* 6. Non-forward source descriptor fails closed with 0 submits. */
    nonlin[9] = 1u;
    g_submits = 0u;
    assert(fxi_nor_dma_copy_submit(&reg, &port, 0u, dst_base, rom_base, 128u, nonlin, spy_civac, spy_cvac) == 3u);
    assert(g_submits == 0u);

    /* Clean up and verify zero leaked budget / allocations. */
    atomic_store(&reg.span_table, NULL);
    fxi_nor_free_budget(&reg, dma_free, tbl, tbl->retired.alloc_bytes);
    assert(atomic_load(&reg.used) == 0u && g_allocs == g_frees);
    for (uint32_t i = 0u; i < 10u; ++i) free(spans[i]);
    puts("L2_NOR_DMA_PASS");
    return 0;
}
"""


class Layer2PureUnitTests(unittest.TestCase):
    def test_nvm_virtual_codec_pure_unit(self) -> None:
        out = _compile_and_run_layer2(
            self,
            'nvm_codec',
            ['src/nvm_virtual_codec.c', 'src/memory.c'],
            NVM_CODEC_HARNESS,
        )
        self.assertIn('L2_NVM_CODEC_PASS', out)

    def test_mmu_geometry_pure_unit(self) -> None:
        out = _compile_and_run_layer2(
            self,
            'mmu_geometry',
            ['src/mmu_geometry.c', 'src/memory.c'],
            MMU_GEOMETRY_HARNESS,
        )
        self.assertIn('L2_MMU_GEOMETRY_PASS', out)

    def test_nor_redirect_spans_pure_unit(self) -> None:
        out = _compile_and_run_layer2(
            self,
            'nor_spans',
            ['src/nor_redirect_spans.c', 'src/memory.c'],
            NOR_SPANS_HARNESS,
        )
        self.assertIn('L2_NOR_SPANS_PASS', out)

    def test_nor_redirect_dma_pure_unit(self) -> None:
        out = _compile_and_run_layer2(
            self,
            'nor_dma',
            ['src/nor_redirect_dma.c', 'src/nor_redirect_spans.c', 'src/memory.c'],
            NOR_DMA_HARNESS,
        )
        self.assertIn('L2_NOR_DMA_PASS', out)


if __name__ == '__main__':
    unittest.main()
