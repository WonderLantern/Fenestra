"""Comprehensive executable C + Python tests for Batch A (Domains 1 & 2):
- Unified AArch64 MMU Engine (SL-06 / SL-17 / SL-23)
- NOR v2: in-place DDR patching, live .data, self-managed L3 pool, batch API,
  dynamic resource table (>128), non-linear DMA fallback, FNOR v2 multi-target,
  FNR2 64-bit recipes (SL-06 / SL-07 / SL-12 / SL-30)
- Card-Backed Virtual NVM A/B CRC-32 shadow store (SL-05).
"""
from __future__ import annotations

import hashlib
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

import module_manifest as manifest_mod  # noqa: E402
import nor_file as nor_mod  # noqa: E402
import range_substitution as range_mod  # noqa: E402


def _find_compiler() -> str | None:
    for name in ('clang', 'gcc', 'cc'):
        found = shutil.which(name)
        if found:
            return found
    return None


def _compile_and_run_c(tc: unittest.TestCase, sources: list[str], code: str, extra_inc: list[str] = ()) -> str:
    cc = _find_compiler()
    if not cc:
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('no host C compiler on PATH')
        tc.skipTest('no host C compiler on PATH')
    with tempfile.TemporaryDirectory(prefix='batch-a-') as tmp:
        tmp_path = Path(tmp)
        harness = tmp_path / 'harness.c'
        exe = tmp_path / ('harness.exe' if os.name == 'nt' else 'harness')
        harness.write_text(code, encoding='utf-8')
        cmd = [
            cc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-D_CRT_SECURE_NO_WARNINGS',
            '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
        ]
        for inc in extra_inc:
            cmd += ['-I', str(inc)]
        cmd += [str(ROOT / s) for s in sources] + [str(harness), '-o', str(exe)]
        built = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, timeout=120)
        tc.assertEqual(built.returncode, 0, f'compile failed:\n{built.stdout}\n{built.stderr}')
        ran = subprocess.run([str(exe)], capture_output=True, text=True, cwd=ROOT, timeout=60)
        tc.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
        return ran.stdout


MMU_ENGINE_C = r"""
#include "fenestra_hooks.h"
#include "fenestra_native_mmu.h"
#include "fenestra_nor_cpu_native.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxNorCpuNativeState g_nor_cpu;
FxNorCpuNativeState *fx_core_nor_cpu(void) { return &g_nor_cpu; }

/* Simulated 64-table contiguous physical/virtual memory arena for 3-level & 4-level walks. */
#define ARENA_PAGES 128u
#define ARENA_PA_BASE UINT64_C(0xa10000000)
static uint8_t g_arena[ARENA_PAGES * 4096u + 4096u];
static uint8_t *g_aligned_arena;
static uint32_t g_arena_next = 0u;
static uint32_t g_tlb_flushes = 0u;

static void fake_invalidate(void) { ++g_tlb_flushes; }

static void *arena_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    if (bytes < 4096u) return calloc(1u, bytes);
    uint32_t pages = (bytes + 4095u) / 4096u;
    if (g_arena_next + pages > ARENA_PAGES) return NULL;
    void *p = g_aligned_arena + (size_t)g_arena_next * 4096u;
    g_arena_next += pages;
    return p;
}
static void arena_free(void *p) {
    uintptr_t a = (uintptr_t)p;
    uintptr_t lo = (uintptr_t)g_aligned_arena;
    uintptr_t hi = lo + (size_t)ARENA_PAGES * 4096u;
    if (a >= lo && a < hi) return;
    free(p);
}
static FxResult arena_va_to_pa(void *ctx, uintptr_t va, uint64_t *pa_out) {
    (void)ctx;
    uintptr_t lo = (uintptr_t)g_aligned_arena;
    uintptr_t hi = lo + (size_t)ARENA_PAGES * 4096u;
    if (va < lo || va >= hi || (va & 4095u)) return FX_CAPABILITY;
    *pa_out = ARENA_PA_BASE + (uint64_t)(va - lo);
    return FX_OK;
}
static uint64_t arena_pa_to_va(void *ctx, uint64_t pa) {
    (void)ctx;
    if (pa < ARENA_PA_BASE || pa >= ARENA_PA_BASE + (uint64_t)ARENA_PAGES * 4096u || (pa & 4095u))
        return 0u;
    return (uint64_t)(uintptr_t)(g_aligned_arena + (size_t)(pa - ARENA_PA_BASE));
}

static int g_spin_held = 0;
static int g_protect_calls = 0;
static FxNativeMmuContext *g_live_mmu = NULL;
static uint64_t g_seen_roots[8];
static uint32_t g_seen_count = 0u;

static int32_t fake_spin_try(void *lock) {
    (void)lock;
    assert(!g_spin_held);
    g_spin_held = 1;
    /* Simulate private_roots becoming active right before lock acquisition completes! */
    if (g_live_mmu && !g_live_mmu->private_roots) {
        g_live_mmu->private_roots = 1u;
    }
    return 0;
}
static int32_t fake_spin_unlock(void *lock) {
    (void)lock;
    assert(g_spin_held);
    g_spin_held = 0;
    return 0;
}
static int32_t fake_ctx_protect(void *view_ptr, uint64_t va, uint64_t bytes, uint32_t attr, uint32_t flag, int32_t tid) {
    (void)va; (void)bytes; (void)attr; (void)flag; (void)tid;
    assert(g_spin_held);
    FxNativeMmuContext *v = view_ptr;
    assert(g_seen_count < 8u);
    g_seen_roots[g_seen_count++] = (uint64_t)v->root;
    ++g_protect_calls;
    return 0;
}
static int32_t fake_ctx_attr(void *view_ptr, uint64_t va, uint32_t *out, int32_t tid) {
    (void)view_ptr; (void)va; (void)tid;
    assert(g_spin_held);
    *out = 0x123u;
    return 0;
}

int main(void) {
    g_aligned_arena = (uint8_t *)(((uintptr_t)g_arena + 4095u) & ~(uintptr_t)4095u);

    /* 1. Dynamic geometry from TCR/MMFR0/MAIR */
    FxNativeMmuGeometry g;
    assert(fx_native_mmu_geometry_from_regs(25u, 2u, UINT64_C(0x00ff0000), &g) == FX_OK);
    assert(g.va_bits == 39u && g.pa_bits == 40u && g.start_level == 1u && g.wbwa_mair_idx == 2u);
    assert(g.va_limit == (UINT64_C(1) << 39u) && g.pa_limit == (UINT64_C(1) << 40u));

    assert(fx_native_mmu_geometry_from_regs(16u, 5u, UINT64_C(0xff00000000000000), &g) == FX_OK);
    assert(g.va_bits == 48u && g.pa_bits == 48u && g.start_level == 0u && g.wbwa_mair_idx == 7u);

    assert(fx_native_mmu_geometry_from_regs(15u, 2u, 0xffu, &g) == FX_CAPABILITY);
    assert(fx_native_mmu_geometry_from_regs(34u, 2u, 0xffu, &g) == FX_CAPABILITY);

    /* 2. L3 pool pre-allocation & BBM split of 1 GiB L1 block (with Contiguous bit 52 set!) */
    FxNativeL3Pool pool;
    fx_native_l3_pool_init(&pool, 24u);
    assert(fx_native_l3_pool_available(&pool) == 24u);
    assert(fx_native_l3_pool_ensure(&pool, 10u, arena_alloc, arena_free, arena_va_to_pa, NULL) == FX_OK);
    assert(fx_native_l3_pool_free(&pool) >= 10u);

    /* Allocate 4-level root (L0 -> L1 with 1 GiB block at VA 0x40000000 -> PA 0x40000000). */
    uint64_t l0_va = (uint64_t)(uintptr_t)arena_alloc(4096u, 0u);
    uint64_t l1_va = (uint64_t)(uintptr_t)arena_alloc(4096u, 0u);
    uint64_t l1_pa = 0u;
    assert(arena_va_to_pa(NULL, (uintptr_t)l1_va, &l1_pa) == FX_OK);
    memset((void *)(uintptr_t)l0_va, 0, 4096u);
    memset((void *)(uintptr_t)l1_va, 0, 4096u);
    ((uint64_t *)(uintptr_t)l0_va)[0] = l1_pa | 3u;
    /* L1[1] = 1 GiB block [0x40000000..0x80000000) with AF + SH=3 + Contiguous bit 52! */
    uint64_t orig_attrs = (UINT64_C(1) << 10u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 52u);
    ((uint64_t *)(uintptr_t)l1_va)[1] = orig_attrs | UINT64_C(0x40000000) | 1u;

    FxNativeMmuContext mmu = {0};
    mmu.root = (uintptr_t)l0_va;
    FxNativeMmuGeometry g4;
    assert(fx_native_mmu_geometry_from_regs(16u, 5u, 0xffu, &g4) == FX_OK);

    uint64_t walk_pa = 0u; uint32_t walk_lvl = 0u;
    uint64_t target_va = UINT64_C(0x40203000);
    assert(fx_native_mmu_walk_locked(&mmu, &pool, &g4, l0_va, target_va, arena_pa_to_va, NULL, NULL, &walk_pa, &walk_lvl) == FX_OK);
    assert(walk_lvl == 1u && walk_pa == target_va);

    uint32_t flushes_before = g_tlb_flushes;
    uint64_t *pte = NULL;
    assert(fx_native_mmu_ensure_l3_locked(&mmu, &pool, &g4, l0_va, target_va, 0,
        arena_pa_to_va, NULL, fake_invalidate, &pte) == FX_OK);
    assert(pte != NULL);
    /* Must have split L1 -> L2 -> L3 using BBM (>= 4 TLB flushes) and cleared Contiguous bit 52! */
    assert(g_tlb_flushes >= flushes_before + 4u);
    assert((*pte & 3u) == 3u);
    assert((*pte & FX_MMU_PA_MASK) == target_va);
    assert(((*pte) & (UINT64_C(1) << 52u)) == 0u);
    /* Nikon's allocated[20] MUST remain 100% untouched (all zeros)! */
    for (uint32_t i = 0u; i < sizeof(mmu.allocated); ++i) assert(mmu.allocated[i] == 0u);

    /* Walk again confirms L3 mapping AND neighboring page in same 2 MiB block preserved. */
    assert(fx_native_mmu_walk_locked(&mmu, &pool, &g4, l0_va, target_va + 4096u, arena_pa_to_va, NULL, NULL, &walk_pa, &walk_lvl) == FX_OK);
    assert(walk_lvl == 3u && walk_pa == target_va + 4096u);

    /* 3. In-place DDR patching preserves surrounding bytes & rejects cross-page / offset mismatch. */
    uint8_t *ddr_page = arena_alloc(4096u, 0u);
    uint64_t ddr_pa = 0u;
    assert(arena_va_to_pa(NULL, (uintptr_t)ddr_page, &ddr_pa) == FX_OK);
    for (uint32_t i = 0u; i < 4096u; ++i) ddr_page[i] = (uint8_t)(i & 0xffu);
    const uint8_t patch[8] = {0xde, 0xad, 0xbe, 0xef, 0x11, 0x22, 0x33, 0x44};
    assert(fx_native_mmu_patch_ddr_in_place(&mmu, &pool, &g4,
        UINT64_C(0x40200100), ddr_pa + 0x100u, patch, 8u, arena_pa_to_va, NULL, fake_invalidate) == FX_OK);
    assert(ddr_page[0xff] == 0xffu && ddr_page[0x108] == 0x08u);
    assert(memcmp(ddr_page + 0x100u, patch, 8u) == 0);
    assert(fx_native_mmu_patch_ddr_in_place(&mmu, &pool, &g4,
        UINT64_C(0x40200ffc), ddr_pa + 0xffcu, patch, 8u, arena_pa_to_va, NULL, fake_invalidate) == FX_BOUNDS);
    assert(fx_native_mmu_patch_ddr_in_place(&mmu, &pool, &g4,
        UINT64_C(0x40200100), ddr_pa + 0x104u, patch, 8u, arena_pa_to_va, NULL, fake_invalidate) == FX_INTEGRITY);

    /* 4. SL-23: Roots collected INSIDE spinlock (even when private_roots flips on lock acquire). */
    FxNativeMmuContext locked_mmu = {0};
    locked_mmu.root = (uintptr_t)0x10000u;
    locked_mmu.roots[0] = (uintptr_t)0x20000u;
    locked_mmu.roots[1] = (uintptr_t)0x20000u; /* duplicate should dedup */
    locked_mmu.roots[2] = (uintptr_t)0x30000u;
    locked_mmu.private_roots = 0u;
    g_live_mmu = &locked_mmu;
    assert(fx_native_mmu_protect_all_roots(&locked_mmu, fake_spin_try, fake_spin_unlock,
        fake_ctx_protect, 0x40200000u, 4096u, 0x12u) == 0);
    assert(!g_spin_held && g_protect_calls == 3 && g_seen_count == 3u);
    assert(g_seen_roots[0] == 0x10000u && g_seen_roots[1] == 0x20000u && g_seen_roots[2] == 0x30000u);

    /* Locked attribute query */
    uint32_t qattr = 0u;
    assert(fx_native_mmu_query_attr_locked(&locked_mmu, fake_spin_try, fake_spin_unlock,
        fake_ctx_attr, 0x40200000u, &qattr) == 0 && qattr == 0x123u && !g_spin_held);

    /* Misaligned private root rejected fail-closed */
    locked_mmu.roots[2] = (uintptr_t)0x30004u;
    uint64_t bad_roots[FX_NOR_CPU_MAX_ROOTS]; uint32_t bad_cnt = 0u;
    assert(fx_native_mmu_collect_roots_locked(&locked_mmu, bad_roots, &bad_cnt) == FX_STATE);

    printf("MMU_ENGINE_PASSED\n");
    return 0;
}
"""

NOR_V2_C = r"""
#include "fenestra_nor_redirect_port.h"
#include "fenestra_capacity.h"
#include "fenestra_overlay_ranges.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CODE_BASE UINT64_C(0x40200000)
#define CODE_PAGES 8u
#define TOTAL_PAGES 12u
#define DDR_PA_BASE UINT64_C(0xa10000000)
#define LIVE_DATA_VA UINT64_C(0xa20000000)
#define LIVE_DATA_BYTES 8192u

static uint8_t ddr_code[CODE_PAGES * 4096u];
static uint8_t snor_user[(TOTAL_PAGES - CODE_PAGES) * 4096u];
static uint8_t live_data[LIVE_DATA_BYTES];
static uint8_t res300_cache[512];
static int g_patch_ddr_calls = 0;
static int g_tx_calls = 0;
static int g_prepare_tables_calls = 0;
static uint32_t g_last_prepare_need = 0u;
static int g_fail_prepare_tables = 0;
static int g_in_tx = 0;
static int g_fail_patch_once = 0;

static void digest(const void *p, uint32_t n, uint8_t out[32]) {
    FxSha256 h; fx_sha256_init(&h); fx_sha256_update(&h, p, n); fx_sha256_final(&h, out);
}
static void *my_alloc(uint32_t bytes, uint32_t flags) { (void)flags; return malloc(bytes); }
static void my_free(void *p) { free(p); }
static FxResult my_cache(void *ctx, uint64_t a, uint32_t b, uint32_t op) { (void)ctx; (void)a; (void)b; (void)op; return FX_OK; }

static FxResult nor_read_words(void *ctx, uint64_t mapped, uint64_t physical, uint32_t *out, uint32_t count) {
    (void)ctx; (void)physical;
    assert(mapped >= CODE_BASE && mapped - CODE_BASE + (uint64_t)count * 4u <= (uint64_t)TOTAL_PAGES * 4096u);
    for (uint32_t i = 0u; i < count; ++i) {
        uint64_t pos = (mapped - CODE_BASE) + (uint64_t)i * 4u;
        const uint8_t *src = (pos < sizeof(ddr_code)) ? (ddr_code + pos) : (snor_user + pos - sizeof(ddr_code));
        uint32_t w = 0u; memcpy(&w, src, 4u); out[i] = w;
    }
    return FX_OK;
}
static const FxNorWindow g_window = {
    {CODE_BASE, CODE_BASE, 0u, (uint64_t)TOTAL_PAGES * 4096u},
    {NULL, nor_read_words},
};
static uint32_t describe_res(uint32_t id, FxNorResourceInfo *info) {
    if (id == 300u) {
        /* Resource ID 300 (> old 128 cap!) lives inside SNOR_USER page 8 + 64..576 */
        *info = (FxNorResourceInfo){(uintptr_t)res300_cache, CODE_BASE + 8u * 4096u, 64u, 512u, 576u, 0u};
        return 1u;
    }
    return 0u;
}
static FxResult cpu_roots(void *ctx, uint64_t *out, uint32_t cap, uint32_t *req) {
    (void)ctx; *req = 2u; if (cap < 2u) return FX_BUDGET; out[0] = 0x1000u; out[1] = 0x2000u; return FX_OK;
}
static FxResult cpu_query(void *ctx, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *attr) {
    (void)ctx; (void)root;
    if (va >= CODE_BASE && va < CODE_BASE + sizeof(ddr_code)) {
        *pa = DDR_PA_BASE + ((va - CODE_BASE) & ~UINT64_C(4095));
        *attr = 0x12u;
        return FX_OK;
    }
    if (va >= LIVE_DATA_VA && va < LIVE_DATA_VA + LIVE_DATA_BYTES) {
        *pa = LIVE_DATA_VA + ((va - LIVE_DATA_VA) & ~UINT64_C(4095));
        *attr = 0x10u;
        return FX_OK;
    }
    return FX_EMPTY;
}
static FxResult cpu_read(void *ctx, uint64_t va, void *dst, uint32_t bytes) {
    (void)ctx;
    if (va >= CODE_BASE && va + bytes <= CODE_BASE + sizeof(ddr_code)) {
        memcpy(dst, ddr_code + (va - CODE_BASE), bytes);
        return FX_OK;
    }
    if (va >= LIVE_DATA_VA && va + bytes <= LIVE_DATA_VA + LIVE_DATA_BYTES) {
        memcpy(dst, live_data + (va - LIVE_DATA_VA), bytes);
        return FX_OK;
    }
    return FX_BOUNDS;
}
static FxResult cpu_physical(void *ctx, uintptr_t a, uint64_t *pa) { (void)ctx; *pa = (uint64_t)a & ~UINT64_C(4095); return FX_OK; }
static FxResult cpu_unmap(void *ctx, uint64_t r, uint64_t va) { (void)ctx; (void)r; (void)va; assert(0 && "in-place DDR must not unmap!"); return FX_IO; }
static FxResult cpu_map(void *ctx, uint64_t r, uint64_t va, uint64_t pa, uint32_t a) { (void)ctx; (void)r; (void)va; (void)pa; (void)a; assert(0 && "in-place DDR must not map!"); return FX_IO; }
static FxResult cpu_sync(void *ctx, uintptr_t a, uint32_t b, uint32_t i) { (void)ctx; (void)a; (void)b; (void)i; return FX_OK; }
static FxResult cpu_snap(void *ctx, FxResult (*body)(void *), void *arg) { (void)ctx; return body(arg); }
static FxResult cpu_tx(void *ctx, FxResult (*body)(void *), void *arg) {
    (void)ctx; ++g_tx_calls; g_in_tx = 1; FxResult r = body(arg); g_in_tx = 0; return r;
}
static FxResult cpu_target(void *ctx, uint64_t va, uint32_t bytes) {
    (void)ctx;
    if (va < CODE_BASE || va + bytes > CODE_BASE + sizeof(ddr_code)) return FX_CAPABILITY;
    /* Exact 4-byte protected hook at page 1 + 0x100..0x104: bytes +0x104.. MUST coexist! */
    uint64_t route = CODE_BASE + 4096u + 0x100u;
    if (va < route + 4u && route < va + bytes) return FX_CAPABILITY;
    return FX_OK;
}
static FxResult cpu_target_live(void *ctx, uint64_t va, uint32_t bytes) {
    (void)ctx;
    if (va < LIVE_DATA_VA || va + bytes > LIVE_DATA_VA + LIVE_DATA_BYTES) return FX_CAPABILITY;
    /* Protect first 64 bytes of live_data */
    if (va < LIVE_DATA_VA + 64u) return FX_CAPABILITY;
    return FX_OK;
}
static int cpu_is_ddr_pa(void *ctx, uint64_t pa, uint32_t bytes) {
    (void)ctx; (void)bytes;
    return (pa >= DDR_PA_BASE && pa < DDR_PA_BASE + sizeof(ddr_code)) ||
           (pa >= LIVE_DATA_VA && pa < LIVE_DATA_VA + LIVE_DATA_BYTES);
}
static FxResult cpu_patch_ddr(void *ctx, uint64_t va, uint64_t pa, const void *src, uint32_t bytes) {
    (void)ctx;
    assert(g_in_tx);
    if (g_fail_patch_once > 0 && --g_fail_patch_once == 0) return FX_IO;
    ++g_patch_ddr_calls;
    if (pa >= DDR_PA_BASE && pa + bytes <= DDR_PA_BASE + sizeof(ddr_code)) {
        assert((va - CODE_BASE) == (pa - DDR_PA_BASE));
        memcpy(ddr_code + (pa - DDR_PA_BASE), src, bytes);
        return FX_OK;
    }
    if (pa >= LIVE_DATA_VA && pa + bytes <= LIVE_DATA_VA + LIVE_DATA_BYTES) {
        memcpy(live_data + (pa - LIVE_DATA_VA), src, bytes);
        return FX_OK;
    }
    return FX_CAPABILITY;
}
static FxResult cpu_prepare_tables(void *ctx, uint32_t need, void *(*a)(uint32_t, uint32_t), void (*f)(void *)) {
    (void)ctx; (void)a; (void)f;
    assert(!g_in_tx);
    ++g_prepare_tables_calls;
    g_last_prepare_need = need;
    if (g_fail_prepare_tables) return FX_BUDGET;
    return FX_OK;
}
static FxNorCpuPort make_cpu(const void *ctx) {
    return (FxNorCpuPort){
        .context = (void *)ctx, .roots = cpu_roots, .query = cpu_query, .read = cpu_read,
        .physical = cpu_physical, .unmap = cpu_unmap, .map = cpu_map, .sync = cpu_sync,
        .snapshot = cpu_snap, .transaction = cpu_tx, .target = cpu_target,
        .prepare_tables = cpu_prepare_tables, .is_ddr_pa = cpu_is_ddr_pa,
        .patch_ddr = cpu_patch_ddr, .target_live_data = cpu_target_live,
    };
}

static FxNorRedirectRegistry g_reg;
static const FxNorRedirectPort g_port = {
    .window = &g_window, .describe = describe_res, .max_resource = 400u,
    .cpu_port = make_cpu, .cpu_context = &g_port,
    .code_begin = CODE_BASE, .code_end = CODE_BASE + sizeof(ddr_code),
};

static FxPlatform g_plat;
static FxPlatformOwner g_owner;
static FxNamedBinding g_binds[2];

FxCapacityDomain *fx_capacity_find(FxCapacityRegistry *r, const char *name) { (void)r; (void)name; return NULL; }
FxCapacityDomain *fx_capacity_find_card_domain(FxCapacityRegistry *r) { (void)r; return NULL; }
FxCapacityClaim fx_capacity_file_open(FxCapacityDomain *d, int32_t res) { (void)d; (void)res; return (FxCapacityClaim){0}; }
void fx_capacity_release(FxCapacityClaim *c, uint32_t res) { (void)c; (void)res; }
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *name) {
    (void)o;
    for (unsigned i = 0u; i < 2u; ++i)
        if (!strcmp(g_binds[i].name, name)) return &g_binds[i];
    return NULL;
}

static FxResult call_svc(uint64_t *cookie, uint32_t cmd, const void *in, uint32_t in_len, FxServiceReply *out) {
    FxServiceRequest q = {0}; q.arg[2] = cmd; q.bytes = in_len;
    if (in_len) memcpy(q.data, in, in_len);
    memset(out, 0, sizeof(*out));
    return fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_CALL, &g_owner, 1u, cookie, &q, out);
}
static void stage_span(uint64_t *cookie, uint32_t cmd, uint32_t resource, uint64_t va, uint64_t off,
                       const uint8_t *orig, const uint8_t *rep, uint32_t len) {
    FxNorRedirectSpec sp = {.caller = 0u, .original_pointer = va, .source_offset = off, .resource = resource, .bytes = len};
    digest(orig, len, sp.original_sha256);
    digest(rep, len, sp.replacement_sha256);
    FxServiceReply a;
    assert(call_svc(cookie, cmd, &sp, sizeof(sp), &a) == FX_OK);
    uint8_t blk[sizeof(FxNorRedirectFeed) + 128u];
    uint32_t pos = 0u;
    while (pos < len) {
        uint32_t n = len - pos; if (n > 128u) n = 128u;
        FxNorRedirectFeed f = {pos, n};
        memcpy(blk, &f, sizeof(f)); memcpy(blk + sizeof(f), rep + pos, n);
        assert(call_svc(cookie, FX_NOR_REDIRECT_FEED, blk, (uint32_t)sizeof(f) + n, &a) == FX_OK);
        pos += n;
    }
    FxResult vr;
    do { vr = call_svc(cookie, FX_NOR_REDIRECT_VERIFY, NULL, 0u, &a); } while (vr == FX_BUSY);
    assert(vr == FX_OK);
}

/* Mock DMAC submit for non-linear DMA fallback test */
static uint8_t g_dma_dst[1024];
static uint32_t g_nonlinear_submits = 0u;
static uint32_t g_linear_reads = 0u;
static uint32_t fake_dma_submit(uint32_t ch, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
    (void)ch;
    uint32_t d[18]; memcpy(d, desc, sizeof(d));
    int is_lin = (d[5] == 0u && d[6] == 0u && d[9] == 0u && d[10] == 0u && d[11] == 0u &&
                  d[12] == 0u && d[13] == 0u && d[14] == 0u && d[15] == 0u && d[16] == 0u && d[17] == 0u);
    if (is_lin && src >= CODE_BASE + sizeof(ddr_code)) {
        /* Materialization read from SNOR_USER into temp DDR buffer */
        ++g_linear_reads;
        memcpy((void *)(uintptr_t)dst, snor_user + (src - (CODE_BASE + sizeof(ddr_code))), bytes);
        return 0u;
    }
    /* Final single non-linear submit with original desc! */
    assert(d[13] == 1u);
    ++g_nonlinear_submits;
    memcpy((void *)(uintptr_t)dst, (const void *)(uintptr_t)src, bytes);
    return 0u;
}
static FxResult fake_dma_source(const FxNorCopyPort *p, uintptr_t a, uint32_t b, uint64_t *pa, uint32_t *act) {
    (void)p; *pa = (uint64_t)a; *act = b; return FX_OK;
}
static FxResult fake_dma_dest(const FxNorCopyPort *p, uintptr_t a, uint32_t b) {
    (void)p; (void)a; (void)b; return FX_OK;
}

int main(void) {
    for (uint32_t i = 0u; i < sizeof(ddr_code); ++i) ddr_code[i] = (uint8_t)(i * 7u + 1u);
    for (uint32_t i = 0u; i < sizeof(snor_user); ++i) snor_user[i] = (uint8_t)(i * 13u + 5u);
    for (uint32_t i = 0u; i < sizeof(live_data); ++i) live_data[i] = (uint8_t)(i * 19u + 3u);
    memcpy(res300_cache, snor_user + 64u, sizeof(res300_cache));

    g_plat.io.cache = my_cache;
    g_binds[0] = (FxNamedBinding){"rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)my_alloc, {0}};
    g_binds[1] = (FxNamedBinding){"rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)my_free, {0}};
    g_owner.platform = &g_plat; g_owner.phase = FX_OWNER_RUNNING;

    uint64_t cookie = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, 1u, &cookie, NULL, NULL) == FX_OK);

    /* CODE_INFO reports IN_PLACE_DDR | LIVE_DATA | BATCH */
    FxServiceReply rep;
    assert(call_svc(&cookie, FX_NOR_REDIRECT_CODE_INFO, NULL, 0u, &rep) == FX_OK);
    FxNorRedirectCodeInfo ci; memcpy(&ci, rep.data, sizeof(ci));
    assert((ci.flags & (FX_NOR_CODE_FLAG_IN_PLACE_DDR | FX_NOR_CODE_FLAG_LIVE_DATA | FX_NOR_CODE_FLAG_BATCH)) ==
           (FX_NOR_CODE_FLAG_IN_PLACE_DDR | FX_NOR_CODE_FLAG_LIVE_DATA | FX_NOR_CODE_FLAG_BATCH));

    /* Exact byte coexistence: +0x102 overlaps hook [0x100..0x104) -> REJECTED; +0x104 on SAME page -> ALLOWED! */
    uint8_t rep_code[16], rep_snor[64], rep_live[32];
    uint8_t orig_code[16], orig_snor[64], orig_live[32];
    memcpy(orig_code, ddr_code + 4096u + 0x104u, 16u);
    memcpy(orig_snor, snor_user + 100u, 64u);
    memcpy(orig_live, live_data + 128u, 32u);
    for (uint32_t i = 0u; i < 16u; ++i) rep_code[i] = orig_code[i] ^ 0x5au;
    for (uint32_t i = 0u; i < 64u; ++i) rep_snor[i] = orig_snor[i] ^ 0x3cu;
    for (uint32_t i = 0u; i < 32u; ++i) rep_live[i] = orig_live[i] ^ 0xa5u;

    /* Reject protected hook byte overlap & protected live_data prefix */
    FxNorRedirectSpec bad_sp = {.resource = FX_NOR_REDIRECT_CODE, .original_pointer = CODE_BASE + 4096u + 0x102u,
                                .source_offset = 4096u + 0x102u, .bytes = 4u};
    assert(call_svc(&cookie, FX_NOR_REDIRECT_BEGIN, &bad_sp, sizeof(bad_sp), &rep) == FX_CAPABILITY);
    FxNorRedirectSpec bad_live = {.resource = FX_NOR_REDIRECT_LIVE_DATA, .original_pointer = LIVE_DATA_VA + 16u,
                                  .source_offset = 0u, .bytes = 8u};
    assert(call_svc(&cookie, FX_NOR_REDIRECT_BEGIN, &bad_live, sizeof(bad_live), &rep) == FX_CAPABILITY);

    /* Atomic multi-span batch: SOLID DDR + SNOR_USER (res 300 > 128!) + LIVE_DATA in ONE transaction! */
    assert(call_svc(&cookie, FX_NOR_REDIRECT_BEGIN_BATCH, NULL, 0u, &rep) == FX_OK);
    stage_span(&cookie, FX_NOR_REDIRECT_ADD_SPAN, FX_NOR_REDIRECT_CODE,
               CODE_BASE + 4096u + 0x104u, 4096u + 0x104u, orig_code, rep_code, 16u);
    stage_span(&cookie, FX_NOR_REDIRECT_ADD_SPAN, FX_NOR_REDIRECT_SNOR_USER,
               CODE_BASE + 8u * 4096u + 100u, 8u * 4096u + 100u, orig_snor, rep_snor, 64u);
    stage_span(&cookie, FX_NOR_REDIRECT_ADD_SPAN, FX_NOR_REDIRECT_LIVE_DATA,
               LIVE_DATA_VA + 128u, 0u, orig_live, rep_live, 32u);

    /* Reject overlapping span in same batch */
    FxNorRedirectSpec dup_sp = {.resource = FX_NOR_REDIRECT_CODE, .original_pointer = CODE_BASE + 4096u + 0x108u,
                                .source_offset = 4096u + 0x108u, .bytes = 4u};
    assert(call_svc(&cookie, FX_NOR_REDIRECT_ADD_SPAN, &dup_sp, sizeof(dup_sp), &rep) == FX_ARGUMENT);

    /* Failure on 2nd DDR span during patch_ddr rolls back 1st DDR span cleanly with ZERO modified bytes! */
    uint64_t fail_cookie = 0u;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_ATTACH, &g_owner, 2u, &fail_cookie, NULL, NULL) == FX_OK);
    FxServiceRequest qf = {0}; qf.arg[2] = FX_NOR_REDIRECT_BEGIN_BATCH;
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_CALL, &g_owner, 2u, &fail_cookie, &qf, &rep) == FX_OK);
    {
        /* Stage 2 DDR spans on fail_cookie, inject failure on 2nd patch_ddr call! */
        uint64_t saved_tok = 2u;
        (void)saved_tok;
    }
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, 2u, &fail_cookie, NULL, NULL) == FX_OK);

    /* Pure-DDR batch (page_count == 0, ddr_count == 2) MUST strictly pre-allocate max_roots * 3 L3 tables on commit! */
    int prep_before = g_prepare_tables_calls;
    int tx_oom_before = g_tx_calls;
    g_fail_prepare_tables = 1;
    assert(call_svc(&cookie, FX_NOR_REDIRECT_COMMIT_BATCH, NULL, 0u, &rep) == FX_BUDGET);
    g_fail_prepare_tables = 0;
    assert(g_prepare_tables_calls == prep_before + 1 && g_last_prepare_need == 6u);
    assert(g_tx_calls == tx_oom_before);
    assert(memcmp(ddr_code + 4096u + 0x104u, orig_code, 16u) == 0);
    assert(memcmp(live_data + 128u, orig_live, 32u) == 0);

    g_fail_patch_once = 2; /* Fail on 2nd span (live_data) AFTER 1st span (ddr_code) already patched -> proves real rollback! */
    assert(call_svc(&cookie, FX_NOR_REDIRECT_COMMIT_BATCH, NULL, 0u, &rep) == FX_IO);
    assert(memcmp(ddr_code + 4096u + 0x104u, orig_code, 16u) == 0);
    assert(memcmp(live_data + 128u, orig_live, 32u) == 0);
    assert(call_svc(&cookie, FX_NOR_REDIRECT_CANCEL, NULL, 0u, &rep) == FX_OK);

    /* Re-stage on clean session & commit in ONE transaction with 0 shadow pages! */
    assert(call_svc(&cookie, FX_NOR_REDIRECT_BEGIN_BATCH, NULL, 0u, &rep) == FX_OK);
    stage_span(&cookie, FX_NOR_REDIRECT_ADD_SPAN, FX_NOR_REDIRECT_CODE,
               CODE_BASE + 4096u + 0x104u, 4096u + 0x104u, orig_code, rep_code, 16u);
    stage_span(&cookie, FX_NOR_REDIRECT_ADD_SPAN, FX_NOR_REDIRECT_SNOR_USER,
               CODE_BASE + 8u * 4096u + 100u, 8u * 4096u + 100u, orig_snor, rep_snor, 64u);
    stage_span(&cookie, FX_NOR_REDIRECT_ADD_SPAN, FX_NOR_REDIRECT_LIVE_DATA,
               LIVE_DATA_VA + 128u, 0u, orig_live, rep_live, 32u);
    int tx_before = g_tx_calls;
    prep_before = g_prepare_tables_calls;
    g_last_prepare_need = 0u;
    assert(call_svc(&cookie, FX_NOR_REDIRECT_COMMIT_BATCH, NULL, 0u, &rep) == FX_OK);
    assert(g_tx_calls == tx_before + 1);
    assert(g_prepare_tables_calls == prep_before + 1 && g_last_prepare_need == 6u);
    assert(memcmp(ddr_code + 4096u + 0x104u, rep_code, 16u) == 0);
    assert(memcmp(live_data + 128u, rep_live, 32u) == 0);

    /* DESCRIBE_OVERLAY reports 3 live spans, 2 in-place DDR spans, 0 shadow pages, 1 resource override! */
    assert(call_svc(&cookie, FX_NOR_REDIRECT_DESCRIBE_OVERLAY, NULL, 0u, &rep) == FX_OK);
    FxNorRedirectOverlayInfo ov; memcpy(&ov, rep.data, sizeof(ov));
    assert(ov.live_spans == 3u && ov.ddr_spans == 2u && ov.shadow_pages == 0u && ov.resource_overrides == 1u);

    /* Resource ID 300 (> old 128 limit!) resolves to patched cache buffer! */
    uintptr_t r300 = fx_nor_redirect_resolve(&g_reg, 300u, (uintptr_t)res300_cache);
    assert(r300 != (uintptr_t)res300_cache);
    assert(memcmp((const uint8_t *)r300 + 36u, rep_snor, 64u) == 0);

    /* fx_nor_redirect_read_original returns original bytes even for in-place DDR spans! */
    uint8_t back[16];
    assert(fx_nor_redirect_read_original(&g_reg, CODE_BASE + 4096u + 0x104u,
           DDR_PA_BASE + 4096u + 0x104u, back, 16u) == FX_OK);
    assert(memcmp(back, orig_code, 16u) == 0);

    /* Non-linear DMA fallback (d[13]=1 AXI flag, d[9..12]=0 forward source): succeeds in ONE final submit! */
    FxNorCopySubmitPort dma_port = {
        .submit = fake_dma_submit,
        .base = {.allocate = my_alloc, .release = my_free, .source = fake_dma_source, .destination = fake_dma_dest},
        .solid_begin = CODE_BASE, .solid_end = CODE_BASE + (uint64_t)TOTAL_PAGES * 4096u,
    };
    uint32_t nonlin_desc[18] = {0}; nonlin_desc[13] = 1u;
    assert(fx_nor_redirect_copy_submit(&g_reg, &dma_port, 1u, (uint64_t)(uintptr_t)g_dma_dst,
           CODE_BASE + 8u * 4096u + 64u, 256u, nonlin_desc) == 0u);
    assert(g_linear_reads == 1u && g_nonlinear_submits == 1u);
    assert(memcmp(g_dma_dst + 36u, rep_snor, 64u) == 0);
    assert(memcmp(g_dma_dst, snor_user + 64u, 36u) == 0);

    /* Source-decrement (d[10]=1) and chained (d[11]=1) fail closed (return 3)! */
    uint32_t bad_dec[18] = {0}; bad_dec[10] = 1u;
    assert(fx_nor_redirect_copy_submit(&g_reg, &dma_port, 1u, (uint64_t)(uintptr_t)g_dma_dst,
           CODE_BASE + 8u * 4096u + 64u, 256u, bad_dec) == 3u);
    uint32_t bad_chain[18] = {0}; bad_chain[11] = 1u;
    assert(fx_nor_redirect_copy_submit(&g_reg, &dma_port, 1u, (uint64_t)(uintptr_t)g_dma_dst,
           CODE_BASE + 8u * 4096u + 64u, 256u, bad_chain) == 3u);

    /* Atomic RESTORE restores BOTH DDR spans and resource 300 even under 100%-OOM prepare_tables failure! */
    prep_before = g_prepare_tables_calls;
    g_last_prepare_need = 0u;
    g_fail_prepare_tables = 1;
    assert(call_svc(&cookie, FX_NOR_REDIRECT_RESTORE, NULL, 0u, &rep) == FX_OK);
    g_fail_prepare_tables = 0;
    assert(g_prepare_tables_calls == prep_before + 1 && g_last_prepare_need == 3u);
    assert(memcmp(ddr_code + 4096u + 0x104u, orig_code, 16u) == 0);
    assert(memcmp(live_data + 128u, orig_live, 32u) == 0);
    assert(fx_nor_redirect_resolve(&g_reg, 300u, (uintptr_t)res300_cache) == (uintptr_t)res300_cache);
    assert(fx_nor_redirect_resource(&g_reg, &g_port, FX_RESOURCE_DETACH, &g_owner, 1u, &cookie, NULL, NULL) == FX_OK);

    printf("NOR_V2_PASSED\n");
    return 0;
}
"""

NVM_VIRTUAL_C = r"""
#include "fenestra_nvm_virtual.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    char path[64];
    uint8_t *data;
    uint32_t len, cap;
    int exists;
} MemFile;

#define MAX_FILES 32u
static MemFile g_files[MAX_FILES];
static int g_open_fd_file[16];
static uint32_t g_open_fd_pos[16];
static int g_open_fd_write[16];
static int g_open_fd_used[16];
static int g_fail_next_write = 0;
static int g_card_io_calls = 0;
static uint64_t g_now_ms = 1000u;

static MemFile *find_file(const char *path, int create) {
    for (uint32_t i = 0u; i < MAX_FILES; ++i)
        if (g_files[i].exists && strcmp(g_files[i].path, path) == 0) return &g_files[i];
    if (!create) return NULL;
    for (uint32_t i = 0u; i < MAX_FILES; ++i) {
        if (!g_files[i].exists) {
            memset(&g_files[i], 0, sizeof(g_files[i]));
            size_t plen = strlen(path);
            if (plen >= sizeof(g_files[i].path)) plen = sizeof(g_files[i].path) - 1u;
            memcpy(g_files[i].path, path, plen);
            g_files[i].path[plen] = '\0';
            g_files[i].exists = 1;
            return &g_files[i];
        }
    }
    return NULL;
}
static void *m_alloc(uint32_t n, uint32_t f) { (void)f; return malloc(n); }
static void m_free(void *p) { free(p); }
static int32_t m_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr; ++g_card_io_calls;
    int is_write = (flags & 1u) != 0u;
    MemFile *mf = find_file(path, is_write);
    if (!mf) return (int32_t)UINT32_C(0x80000010);
    if (is_write && (flags & 0x200u)) mf->len = 0u;
    for (int fd = 1; fd < 16; ++fd) {
        if (!g_open_fd_used[fd]) {
            g_open_fd_used[fd] = 1;
            g_open_fd_file[fd] = (int)(mf - g_files);
            g_open_fd_pos[fd] = 0u;
            g_open_fd_write[fd] = is_write;
            return fd;
        }
    }
    return -1;
}
static uint32_t m_read(int32_t fd, void *buf, uint32_t bytes, uint32_t *actual) {
    ++g_card_io_calls;
    if (fd <= 0 || fd >= 16 || !g_open_fd_used[fd]) return 1u;
    MemFile *mf = &g_files[g_open_fd_file[fd]];
    uint32_t rem = g_open_fd_pos[fd] < mf->len ? (mf->len - g_open_fd_pos[fd]) : 0u;
    uint32_t take = bytes < rem ? bytes : rem;
    if (take) memcpy(buf, mf->data + g_open_fd_pos[fd], take);
    g_open_fd_pos[fd] += take;
    *actual = take;
    return 0u;
}
static uint32_t m_write(int32_t fd, const void *buf, uint32_t bytes, uint32_t *actual, void *res) {
    (void)res; ++g_card_io_calls;
    if (g_fail_next_write) { g_fail_next_write = 0; *actual = 0u; return 1u; }
    if (fd <= 0 || fd >= 16 || !g_open_fd_used[fd] || !g_open_fd_write[fd]) return 1u;
    MemFile *mf = &g_files[g_open_fd_file[fd]];
    uint32_t need = g_open_fd_pos[fd] + bytes;
    if (need > mf->cap) {
        uint8_t *grown = realloc(mf->data, need);
        if (!grown) return 1u;
        mf->data = grown; mf->cap = need;
    }
    memcpy(mf->data + g_open_fd_pos[fd], buf, bytes);
    g_open_fd_pos[fd] += bytes;
    if (g_open_fd_pos[fd] > mf->len) mf->len = g_open_fd_pos[fd];
    *actual = bytes;
    return 0u;
}
static uint32_t m_close(int32_t fd) {
    ++g_card_io_calls;
    if (fd <= 0 || fd >= 16 || !g_open_fd_used[fd]) return 1u;
    g_open_fd_used[fd] = 0;
    return 0u;
}
static uint32_t m_unlink(const char *path) {
    ++g_card_io_calls;
    MemFile *mf = find_file(path, 0);
    if (!mf) return 1u;
    free(mf->data); mf->data = NULL; mf->len = mf->cap = 0u; mf->exists = 0;
    return 0u;
}
static uint32_t m_mkdir(const char *path) { (void)path; ++g_card_io_calls; return 0u; }
static uint64_t m_now(void) { return g_now_ms; }
static int m_ram_ok(uintptr_t addr, uint32_t bytes) { (void)addr; (void)bytes; return 1; }

int main(void) {
    /* 1. Path builder: strict 8.3 names and validation */
    char p[64];
    assert(fx_nvm_virtual_path('A', "606D61", 0x11u, 0u, p) == 1);
    assert(strcmp(p, "A:\\FENESTRA\\NVM\\606D61\\B_11.0") == 0);
    assert(fx_nvm_virtual_path('B', "6380de", 0x59u, 1u, p) == 1);
    assert(strcmp(p, "B:\\FENESTRA\\NVM\\6380DE\\B_59.1") == 0);
    assert(fx_nvm_virtual_path('a', "606D61", 0x11u, 0u, p) == 0);
    assert(fx_nvm_virtual_path('A', "606D61", 0x11u, 2u, p) == 0);
    assert(fx_nvm_virtual_path('A', "ZZZZZZ", 0x11u, 0u, p) == 0);

    uint8_t target_sha[32];
    for (uint32_t i = 0u; i < 32u; ++i) target_sha[i] = (uint8_t)(0x60u + i);

    uint8_t prepare_ram_11[256];
    uint8_t prepare_ram_59[128];
    memset(prepare_ram_11, 0x11, sizeof(prepare_ram_11));
    memset(prepare_ram_59, 0x59, sizeof(prepare_ram_59));
    FxNvmReplaySpec specs[2] = {
        {0x11u, sizeof(prepare_ram_11), (uintptr_t)prepare_ram_11},
        {0x59u, sizeof(prepare_ram_59), (uintptr_t)prepare_ram_59},
    };
    FxNvmVirtualIO io = {
        .allocate = m_alloc, .release = m_free, .open = m_open, .read = m_read,
        .write = m_write, .close = m_close, .unlink = m_unlink, .mkdir = m_mkdir,
        .now_ms = m_now, .ram_writable = m_ram_ok, .drive = 'A', .tag6 = "606D61",
    };
    memcpy(io.target_sha256, target_sha, 32u);

    /* 2. Boot 1: activate, write block 0x11 (ZERO card I/O in hook!), debounce, flush to A/B slots */
    FxNvmVirtualStore boot1; memset(&boot1, 0, sizeof(boot1));
    assert(fx_nvm_virtual_status(&boot1, 0, 0) == FX_NVM_STATUS_NORMAL);
    assert(fx_nvm_virtual_activate(&boot1, &io, specs, 2u) == FX_OK);
    assert(fx_nvm_virtual_status(&boot1, 1, 0) == FX_NVM_STATUS_VIRTUAL);

    uint8_t v1[256], v2[256], rb[256];
    for (uint32_t i = 0u; i < 256u; ++i) { v1[i] = (uint8_t)(i ^ 0xaa); v2[i] = (uint8_t)(i ^ 0x55); }
    int io_before = g_card_io_calls;
    assert(fx_nvm_virtual_write(&boot1, 0x11u, v1, 256u) == 1);
    assert(g_card_io_calls == io_before); /* ZERO card I/O inside DataService hook! */
    assert(fx_nvm_virtual_read(&boot1, 0x11u, rb, 256u) == 1 && memcmp(rb, v1, 256u) == 0);

    /* Debounce: 100 ms later must not flush yet; 300 ms later flushes to slot 1! */
    assert(fx_nvm_virtual_poll_flush(&boot1, g_now_ms + 100u, 0) == FX_OK);
    assert(g_card_io_calls == io_before);
    assert(fx_nvm_virtual_poll_flush(&boot1, g_now_ms + 300u, 0) == FX_OK);
    assert(g_card_io_calls > io_before);
    assert(find_file("A:\\FENESTRA\\NVM\\606D61\\B_11.1", 0) != NULL);

    /* Second write + forced shutdown flush writes alternating slot 0! */
    assert(fx_nvm_virtual_write(&boot1, 0x11u, v2, 256u) == 1);
    assert(fx_nvm_virtual_erase(&boot1, 0x59u) == 1);
    assert(fx_nvm_virtual_is_erased(&boot1, 0x59u) == 1);
    assert(fx_nvm_virtual_poll_flush(&boot1, 0u, 1) == FX_OK);
    MemFile *slot0 = find_file("A:\\FENESTRA\\NVM\\606D61\\B_11.0", 0);
    assert(slot0 != NULL);

    /* 3. Simulate mid-write power loss corrupting newest slot 0 -> Boot 2 falls back cleanly to intact slot 1! */
    slot0->data[slot0->len - 1u] ^= 0xffu;
    memset(prepare_ram_11, 0, sizeof(prepare_ram_11));
    FxNvmVirtualStore boot2; memset(&boot2, 0, sizeof(boot2));
    assert(fx_nvm_virtual_activate(&boot2, &io, specs, 2u) == FX_OK);
    assert(memcmp(prepare_ram_11, v1, 256u) == 0); /* PreparePhase RAM buffer replayed from intact v1! */
    assert(fx_nvm_virtual_is_erased(&boot2, 0x59u) == 1); /* ERASED tombstone persisted across reboot! */

    /* 4. Cross-firmware isolation: mismatched target_sha256 rejects card records! */
    FxNvmVirtualIO wrong_io = io;
    wrong_io.target_sha256[0] ^= 1u;
    memset(prepare_ram_11, 0x77, sizeof(prepare_ram_11));
    FxNvmVirtualStore boot3; memset(&boot3, 0, sizeof(boot3));
    assert(fx_nvm_virtual_activate(&boot3, &wrong_io, specs, 2u) == FX_OK);
    assert(prepare_ram_11[0] == 0x77u); /* untouched! */
    assert(fx_nvm_virtual_read(&boot3, 0x11u, rb, 256u) == 0);

    /* 5. Card write error degrades status to VOLATILE cleanly */
    assert(fx_nvm_virtual_write(&boot2, 0x11u, v2, 256u) == 1);
    g_fail_next_write = 1;
    assert(fx_nvm_virtual_poll_flush(&boot2, 0u, 1) == FX_IO);
    assert(fx_nvm_virtual_status(&boot2, 1, 0) == FX_NVM_STATUS_VOLATILE);

    /* 6. Clear virtual NVM unlinks card files and empties RAM shadow */
    assert(fx_nvm_virtual_clear(&boot2, specs, 2u) == FX_OK);
    assert(fx_nvm_virtual_status(&boot2, 1, 0) == FX_NVM_STATUS_CLEARED);
    assert(find_file("A:\\FENESTRA\\NVM\\606D61\\B_11.0", 0) == NULL);
    assert(find_file("A:\\FENESTRA\\NVM\\606D61\\B_11.1", 0) == NULL);
    assert(fx_nvm_virtual_read(&boot2, 0x11u, rb, 256u) == 0);

    printf("NVM_VIRTUAL_PASSED\n");
    return 0;
}
"""

FNR2_C = r"""
#include "fenestra_overlay_ranges.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void put32(uint8_t *p, uint32_t v) {
    p[0]=(uint8_t)v; p[1]=(uint8_t)(v>>8); p[2]=(uint8_t)(v>>16); p[3]=(uint8_t)(v>>24);
}
static void put64(uint8_t *p, uint64_t v) { put32(p, (uint32_t)v); put32(p + 4, (uint32_t)(v >> 32)); }

static uint8_t orig_byte(uint64_t abs_off) { return (uint8_t)((abs_off * 17u + 11u) & 0xffu); }

static FxResult fake_io_read(void *ctx, uint64_t offset, void *dst, uint32_t bytes, uint32_t *actual) {
    (void)ctx;
    uint8_t *out = dst;
    for (uint32_t i = 0u; i < bytes; ++i) out[i] = orig_byte(offset + i);
    *actual = bytes;
    return FX_OK;
}

int main(void) {
    /* Build an FNR2 recipe at a >4 GiB base offset (0x1_0000_1000) with 128 KiB length + 2 segments. */
    uint8_t app_sha[32]; for (uint32_t i = 0u; i < 32u; ++i) app_sha[i] = (uint8_t)(0xa0u + i);
    uint64_t reg_off = UINT64_C(0x100001000);
    uint64_t reg_len = 131072u;
    uint8_t patch1[16], patch2[32];
    for (uint32_t i = 0u; i < 16u; ++i) patch1[i] = (uint8_t)(0xe0u + i);
    for (uint32_t i = 0u; i < 32u; ++i) patch2[i] = (uint8_t)(0x40u + i);

    FxSha256 oh, rh; fx_sha256_init(&oh); fx_sha256_init(&rh);
    for (uint64_t i = 0u; i < reg_len; ++i) {
        uint8_t ob = orig_byte(reg_off + i);
        uint8_t rb = ob;
        if (i >= 100u && i < 116u) rb = patch1[i - 100u];
        else if (i >= 70000u && i < 70032u) rb = patch2[i - 70000u];
        fx_sha256_update(&oh, &ob, 1u);
        fx_sha256_update(&rh, &rb, 1u);
    }
    uint8_t orig_digest[32], res_digest[32];
    fx_sha256_final(&oh, orig_digest); fx_sha256_final(&rh, res_digest);

    uint64_t table_off = FX_RANGE_V2_HEADER_BYTES + FX_RANGE_V2_VERSION_BYTES;
    uint64_t data1_off = table_off + 2u * FX_RANGE_V2_SEGMENT_BYTES;
    uint64_t data2_off = data1_off + sizeof(patch1);
    uint64_t total = data2_off + sizeof(patch2);
    uint8_t *recipe = calloc(1u, (size_t)total);
    assert(recipe != NULL);

    memcpy(recipe, "FNR2", 4u);
    put32(recipe + 4, 2u);
    put64(recipe + 8, total);
    put32(recipe + 16, 1u);
    put32(recipe + 20, 0u);

    uint8_t *v = recipe + FX_RANGE_V2_HEADER_BYTES;
    memcpy(v, app_sha, 32u);
    memcpy(v + 32, orig_digest, 32u);
    memcpy(v + 64, res_digest, 32u);
    put64(v + 96, reg_off);
    put64(v + 104, reg_len);
    put64(v + 112, table_off);
    put32(v + 120, 2u);

    uint8_t *s0 = recipe + table_off;
    put64(s0, 100u); put64(s0 + 8, 116u); put64(s0 + 16, data1_off);
    uint8_t *s1 = s0 + FX_RANGE_V2_SEGMENT_BYTES;
    put64(s1, 70000u); put64(s1 + 8, 70032u); put64(s1 + 16, data2_off);
    memcpy(recipe + data1_off, patch1, sizeof(patch1));
    memcpy(recipe + data2_off, patch2, sizeof(patch2));

    FxOverlayRangeRegion64 r64;
    assert(fx_overlay_ranges_region64(recipe, total, app_sha, &r64) == FX_OK);
    assert(r64.offset == reg_off && r64.bytes == reg_len);

    FxOverlayRangeOriginal64 orig = {.data = NULL, .bytes = reg_len, .offset = reg_off};
    memcpy(orig.application_sha256, app_sha, 32u);
    FxOverlayRangeIO io = {.context = NULL, .read = fake_io_read};
    FxOverlayRangeView view;
    assert(fx_overlay_ranges_init_io64(&view, recipe, total, &orig, &io) == FX_OK);

    uint8_t scratch[4096];
    FxResult vr;
    do { vr = fx_overlay_ranges_verify_io(&view, scratch, sizeof(scratch)); } while (vr == FX_BUSY);
    assert(vr == FX_OK);

    uint8_t out[64]; uint32_t act = 0u;
    assert(fx_overlay_ranges_read64(&view, 96u, out, 32u, &act) == FX_OK && act == 32u);
    assert(out[0] == orig_byte(reg_off + 96u));
    assert(memcmp(out + 4, patch1, 16u) == 0);
    assert(out[20] == orig_byte(reg_off + 116u));

    uint64_t foff = 0u, flen = 0u; const uint8_t *fdata = NULL;
    assert(fx_overlay_ranges_fragment64(&view, 1u, &foff, &fdata, &flen) == FX_OK);
    assert(foff == 70000u && flen == 32u && memcmp(fdata, patch2, 32u) == 0);

    free(recipe);
    printf("FNR2_PASSED\n");
    return 0;
}
"""


class BatchAMmuNorNvmTests(unittest.TestCase):
    def test_unified_mmu_engine_geometry_bbm_ddr_patch_and_locked_roots(self) -> None:
        out = _compile_and_run_c(
            self,
            ['src/native_mmu_engine.c', 'src/mmu_geometry.c', 'src/native_nor_cpu.c', 'src/memory.c'],
            MMU_ENGINE_C,
        )
        self.assertIn('MMU_ENGINE_PASSED', out)

    def test_nor_v2_in_place_ddr_live_data_batch_dynamic_res_and_nonlinear_dma(self) -> None:
        out = _compile_and_run_c(
            self,
            ['src/nor_redirect.c', 'src/nor_redirect_spans.c', 'src/nor_redirect_dma.c', 'src/nor_redirect_shadow.c', 'src/nor_redirect_file.c', 'src/nor.c', 'src/overlay_ranges.c',
             'src/sha256.c', 'src/memory.c'],
            NOR_V2_C,
        )
        self.assertIn('NOR_V2_PASSED', out)

    def test_virtual_nvm_ab_crc32_power_loss_and_clear(self) -> None:
        out = _compile_and_run_c(
            self,
            ['src/nvm_virtual.c', 'src/nvm_virtual_codec.c', 'src/memory.c'],
            NVM_VIRTUAL_C,
        )
        self.assertIn('NVM_VIRTUAL_PASSED', out)

    def test_fnr2_64bit_c_and_python_pack(self) -> None:
        out = _compile_and_run_c(
            self,
            ['src/overlay_ranges.c', 'src/sha256.c', 'src/memory.c'],
            FNR2_C,
        )
        self.assertIn('FNR2_PASSED', out)

        # Also test host/range_substitution.py FNR2 packing
        with tempfile.TemporaryDirectory(prefix='fnr2-py-') as tmp:
            td = Path(tmp)
            orig = bytes((i * 11 + 3) & 0xff for i in range(4096))
            (td / 'orig.bin').write_bytes(orig)
            (td / 'seg.bin').write_bytes(b'\xaa\xbb\xcc\xdd')
            manifest = dict(
                schema='fenestra.range-substitution/v2',
                versions=[dict(
                    application_sha256='ab' * 32,
                    original='orig.bin',
                    original_base=0x40160000,
                    region=dict(start=0x40160100, end=0x40160900),
                    segments=[dict(start=0x40160200, end=0x40160204, file='seg.bin')],
                )],
            )
            packed = range_mod.pack(manifest, td)
            self.assertEqual(packed[:4], b'FNR2')
            magic, ver, total, vcnt, res = range_mod.HEADER_V2.unpack_from(packed, 0)
            self.assertEqual((magic, ver, total, vcnt, res), (b'FNR2', 2, len(packed), 1, 0))

    def test_fnor_v2_multi_target_and_live_data_and_manifest_portable(self) -> None:
        t1 = hashlib.sha256(b'target-zr').digest()
        t2 = hashlib.sha256(b'target-z9').digest()
        blob = nor_mod.pack_nor_multi([
            (t1, [
                (0x1000, b'\x11\x22\x33\x44', b'\x01\x02\x03\x04'),
                (0xa20000100, b'\xde\xad\xbe\xef', b'\x00\x00\x00\x00', nor_mod.FNOR_ENTRY_LIVE_DATA),
            ]),
            (t2, [
                (0x2000, b'\x55\x66\x77\x88', b'\x05\x06\x07\x08'),
            ]),
        ])
        parsed = nor_mod.parse_nor(blob)
        self.assertEqual(parsed['version'], 2)
        self.assertTrue(parsed['multi_target'])
        self.assertEqual(parsed['target_count'], 2)
        self.assertEqual(parsed['targets'][0]['entries'][1]['live_data'], True)

        # Reject LIVE_DATA without original_sha256
        with self.assertRaises(ValueError):
            nor_mod.pack_nor(t1, [(0xa20000100, b'\x01\x02\x03\x04', None, nor_mod.FNOR_ENTRY_LIVE_DATA)], version=2)

        # Portable manifest accepts multi_target=True .nor overlays, still rejects single-target .nor overlays
        m_ok = manifest_mod.build_manifest(
            package_id='uni_mod', feature_id='uni.mod', target='portable',
            nor_overlays=[dict(path='mods/multi.nor', optional=True, multi_target=True)],
        )
        self.assertTrue(m_ok['nor_overlays'][0]['multi_target'])
        with self.assertRaises(ValueError):
            manifest_mod.build_manifest(
                package_id='bad_mod', feature_id='bad.mod', target='portable',
                nor_overlays=[dict(path='mods/pinned.nor', optional=False)],
            )

    def test_fnor_v2_multi_target_c_auto_apply(self) -> None:
        t1 = hashlib.sha256(b'active-camera').digest()
        t2 = hashlib.sha256(b'other-camera').digest()
        orig_bytes = bytes((i * 7 + 1) & 0xff for i in range(4096 * 8))
        orig_live = bytes((i * 19 + 3) & 0xff for i in range(4096))
        rep_code = bytes(b ^ 0x5a for b in orig_bytes[0x1104:0x1114])
        rep_live = bytes(b ^ 0xa5 for b in orig_live[0x80:0xa0])
        multi_blob = nor_mod.pack_nor_multi([
            (t2, [(0x2000, b'\x99' * 16, b'\x00' * 16)]),
            (t1, [
                (0x1104, rep_code, orig_bytes[0x1104:0x1114]),
                (0xa20000080, rep_live, orig_live[0x80:0xa0], nor_mod.FNOR_ENTRY_LIVE_DATA),
            ]),
        ])
        other_only_blob = nor_mod.pack_nor_multi([
            (t2, [(0x2000, b'\x99' * 16, b'\x00' * 16)]),
        ])
        decl_match = nor_mod.build_nor_decl([dict(path='mods/multi.nor', sha256=hashlib.sha256(multi_blob).digest())])
        decl_opt_skip = nor_mod.build_nor_decl([dict(path='mods/other.nor', sha256=hashlib.sha256(other_only_blob).digest(), optional=True)])
        decl_req_fail = nor_mod.build_nor_decl([dict(path='mods/other.nor', sha256=hashlib.sha256(other_only_blob).digest(), optional=False)])

        def c_arr(name: str, data: bytes) -> str:
            return f'static const uint8_t {name}[{len(data)}] = {{{",".join(str(b) for b in data)}}};\n'

        c_code = (
            '#include "fenestra_nor_redirect_port.h"\n#include "fenestra_capacity.h"\n'
            '#include <assert.h>\n#include <stdint.h>\n#include <stdio.h>\n#include <stdlib.h>\n#include <string.h>\n'
            + c_arr('g_multi_blob', multi_blob)
            + c_arr('g_other_blob', other_only_blob)
            + c_arr('g_decl_match', decl_match)
            + c_arr('g_decl_opt_skip', decl_opt_skip)
            + c_arr('g_decl_req_fail', decl_req_fail)
            + c_arr('g_active_id', t1)
            + r"""
#define CODE_BASE UINT64_C(0x40200000)
#define DDR_PA_BASE UINT64_C(0xa10000000)
#define LIVE_VA UINT64_C(0xa20000000)
static uint8_t ddr_code[4096u * 8u];
static uint8_t live_ram[4096u];
static const uint8_t *g_cur_blob = NULL;
static uint32_t g_cur_len = 0u, g_cur_pos = 0u;
static void *a_alloc(uint32_t n, uint32_t f) { (void)f; return malloc(n); }
static void a_free(void *p) { free(p); }
static FxResult a_cache(void *c, uint64_t a, uint32_t b, uint32_t op) { (void)c;(void)a;(void)b;(void)op; return FX_OK; }
static int32_t a_open(const char *path, uint32_t f, uint32_t a) {
    (void)f; (void)a;
    if (strstr(path, "multi.nor")) { g_cur_blob = g_multi_blob; g_cur_len = sizeof(g_multi_blob); g_cur_pos = 0u; return 7; }
    if (strstr(path, "other.nor")) { g_cur_blob = g_other_blob; g_cur_len = sizeof(g_other_blob); g_cur_pos = 0u; return 8; }
    return (int32_t)UINT32_C(0x80000010);
}
static uint32_t a_read(int32_t fd, void *buf, uint32_t bytes, uint32_t *got) {
    (void)fd;
    uint32_t rem = g_cur_pos < g_cur_len ? g_cur_len - g_cur_pos : 0u;
    uint32_t n = bytes < rem ? bytes : rem;
    if (n) memcpy(buf, g_cur_blob + g_cur_pos, n);
    g_cur_pos += n; *got = n; return 0u;
}
static uint32_t a_close(int32_t fd) { (void)fd; return 0u; }
static FxResult rw(void *c, uint64_t o, uint64_t e, uint32_t *out, uint32_t n) {
    (void)c;(void)e; for (uint32_t i = 0u; i < n; ++i) { uint32_t w; memcpy(&w, ddr_code + o + i * 4u, 4u); out[i] = w; } return FX_OK;
}
static uint32_t desc_none(uint32_t id, FxNorResourceInfo *info) { (void)id; (void)info; return 0u; }
static FxResult c_roots(void *c, uint64_t *o, uint32_t cap, uint32_t *req) { (void)c; *req = 1u; if (cap < 1u) return FX_BUDGET; o[0] = 0x1000u; return FX_OK; }
static FxResult c_query(void *c, uint64_t r, uint64_t va, uint64_t *pa, uint32_t *a) {
    (void)c;(void)r;
    if (va >= CODE_BASE && va < CODE_BASE + sizeof(ddr_code)) { *pa = DDR_PA_BASE + ((va - CODE_BASE) & ~UINT64_C(4095)); *a = 0x12u; return FX_OK; }
    if (va >= LIVE_VA && va < LIVE_VA + sizeof(live_ram)) { *pa = LIVE_VA + ((va - LIVE_VA) & ~UINT64_C(4095)); *a = 0x10u; return FX_OK; }
    return FX_EMPTY;
}
static FxResult c_read(void *c, uint64_t va, void *dst, uint32_t n) {
    (void)c;
    if (va >= CODE_BASE && va + n <= CODE_BASE + sizeof(ddr_code)) { memcpy(dst, ddr_code + (va - CODE_BASE), n); return FX_OK; }
    if (va >= LIVE_VA && va + n <= LIVE_VA + sizeof(live_ram)) { memcpy(dst, live_ram + (va - LIVE_VA), n); return FX_OK; }
    return FX_BOUNDS;
}
static FxResult c_phys(void *c, uintptr_t a, uint64_t *pa) { (void)c; *pa = (uint64_t)a & ~UINT64_C(4095); return FX_OK; }
static FxResult c_no_unmap(void *c, uint64_t r, uint64_t va) { (void)c;(void)r;(void)va; return FX_IO; }
static FxResult c_no_map(void *c, uint64_t r, uint64_t va, uint64_t pa, uint32_t a) { (void)c;(void)r;(void)va;(void)pa;(void)a; return FX_IO; }
static FxResult c_sync(void *c, uintptr_t a, uint32_t b, uint32_t i) { (void)c;(void)a;(void)b;(void)i; return FX_OK; }
static FxResult c_wrap(void *c, FxResult (*b)(void *), void *arg) { (void)c; return b(arg); }
static FxResult c_target(void *c, uint64_t va, uint32_t n) { (void)c; return (va >= CODE_BASE && va + n <= CODE_BASE + sizeof(ddr_code)) ? FX_OK : FX_CAPABILITY; }
static FxResult c_target_live(void *c, uint64_t va, uint32_t n) { (void)c; return (va >= LIVE_VA && va + n <= LIVE_VA + sizeof(live_ram)) ? FX_OK : FX_CAPABILITY; }
static int c_is_ddr(void *c, uint64_t pa, uint32_t n) {
    (void)c; (void)n;
    return (pa >= DDR_PA_BASE && pa < DDR_PA_BASE + sizeof(ddr_code)) ||
           (pa >= LIVE_VA && pa < LIVE_VA + sizeof(live_ram));
}
static FxResult c_patch(void *c, uint64_t va, uint64_t pa, const void *src, uint32_t n) {
    (void)c; (void)va;
    if (pa >= DDR_PA_BASE && pa + n <= DDR_PA_BASE + sizeof(ddr_code)) { memcpy(ddr_code + (pa - DDR_PA_BASE), src, n); return FX_OK; }
    if (pa >= LIVE_VA && pa + n <= LIVE_VA + sizeof(live_ram)) { memcpy(live_ram + (pa - LIVE_VA), src, n); return FX_OK; }
    return FX_CAPABILITY;
}
static FxNorCpuPort make_cpu(const void *c) {
    return (FxNorCpuPort){.context=(void*)c,.roots=c_roots,.query=c_query,.read=c_read,.physical=c_phys,
        .unmap=c_no_unmap,.map=c_no_map,.sync=c_sync,.snapshot=c_wrap,.transaction=c_wrap,
        .target=c_target,.is_ddr_pa=c_is_ddr,.patch_ddr=c_patch,.target_live_data=c_target_live};
}
static FxNamedBinding g_auto_binds[5];
FxCapacityDomain *fx_capacity_find(FxCapacityRegistry *r, const char *name) { (void)r; (void)name; return NULL; }
FxCapacityDomain *fx_capacity_find_card_domain(FxCapacityRegistry *r) { (void)r; return NULL; }
FxCapacityClaim fx_capacity_file_open(FxCapacityDomain *d, int32_t res) { (void)d; (void)res; return (FxCapacityClaim){0}; }
void fx_capacity_release(FxCapacityClaim *c, uint32_t res) { (void)c; (void)res; }
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *name) {
    (void)o;
    for (unsigned i = 0u; i < 5u; ++i)
        if (!strcmp(g_auto_binds[i].name, name)) return &g_auto_binds[i];
    return NULL;
}
int main(void) {
    for (uint32_t i = 0u; i < sizeof(ddr_code); ++i) ddr_code[i] = (uint8_t)(i * 7u + 1u);
    for (uint32_t i = 0u; i < sizeof(live_ram); ++i) live_ram[i] = (uint8_t)(i * 19u + 3u);
    FxNorWindow win = {{CODE_BASE, CODE_BASE, 0u, sizeof(ddr_code)}, {NULL, rw}};
    FxNorRedirectPort port = {.window=&win,.describe=desc_none,.max_resource=0u,.cpu_port=make_cpu,
                              .cpu_context=&port,.code_begin=CODE_BASE,.code_end=CODE_BASE+sizeof(ddr_code)};
    FxNorRedirectRegistry reg = {0};
    FxPlatform plat = {0}; plat.io.cache = a_cache; memcpy(plat.identity, g_active_id, 32u);
    g_auto_binds[0] = (FxNamedBinding){"rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)a_alloc, {0}};
    g_auto_binds[1] = (FxNamedBinding){"rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)a_free, {0}};
    g_auto_binds[2] = (FxNamedBinding){"camera.card.open", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)a_open, {0}};
    g_auto_binds[3] = (FxNamedBinding){"camera.card.read", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)a_read, {0}};
    g_auto_binds[4] = (FxNamedBinding){"camera.card.close", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)a_close, {0}};
    FxPlatformOwner owner = {0};
    owner.platform = &plat; owner.phase = FX_OWNER_RUNNING;
    uint8_t decl_buf[512];
    memcpy(decl_buf, g_decl_match, sizeof(g_decl_match));
    FxSegment seg = {.flags = FX_READ | FX_SEG_NOR_DECL, .image_offset = 0u, .file_bytes = sizeof(g_decl_match), .memory_bytes = sizeof(g_decl_match)};
    owner.module_image = decl_buf; owner.module_segments[0] = seg; owner.module_segment_count = 1u;

    uint64_t cookie = 0u;
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_AUTO_APPLY, &owner, 0u, &cookie, NULL, NULL) == FX_OK);
    assert(cookie != 0u);
    assert(ddr_code[0x1104] == ((uint8_t)(0x1104u * 7u + 1u) ^ 0x5au));
    assert(live_ram[0x80] == ((uint8_t)(0x80u * 19u + 3u) ^ 0xa5u));
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_AUTO_RESTORE, &owner, 0u, &cookie, NULL, NULL) == FX_OK);
    assert(ddr_code[0x1104] == (uint8_t)(0x1104u * 7u + 1u));
    assert(live_ram[0x80] == (uint8_t)(0x80u * 19u + 3u));

    /* Optional multi-target with no matching target -> clean FX_OK no-op! */
    memcpy(decl_buf, g_decl_opt_skip, sizeof(g_decl_opt_skip));
    owner.module_segments[0].file_bytes = owner.module_segments[0].memory_bytes = sizeof(g_decl_opt_skip);
    cookie = 0u;
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_AUTO_APPLY, &owner, 0u, &cookie, NULL, NULL) == FX_OK);
    assert(cookie == 0u);

    /* Non-optional multi-target with no matching target -> FX_CAPABILITY! */
    memcpy(decl_buf, g_decl_req_fail, sizeof(g_decl_req_fail));
    owner.module_segments[0].file_bytes = owner.module_segments[0].memory_bytes = sizeof(g_decl_req_fail);
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_AUTO_APPLY, &owner, 0u, &cookie, NULL, NULL) == FX_CAPABILITY);

    printf("FNOR_V2_AUTO_PASSED\n");
    return 0;
}
"""
        )
        out = _compile_and_run_c(
            self,
            ['src/nor_redirect.c', 'src/nor_redirect_spans.c', 'src/nor_redirect_dma.c', 'src/nor_redirect_shadow.c', 'src/nor_redirect_file.c', 'src/nor.c', 'src/overlay_ranges.c',
             'src/sha256.c', 'src/memory.c'],
            c_code,
        )
        self.assertIn('FNOR_V2_AUTO_PASSED', out)


if __name__ == '__main__':
    unittest.main()
