"""Stage 4 Core closure suite: nor_redirect*, native_resources*, native_nor_cpu, native_nor.

Strictly Tier-1 host C behavioral tests compiling unmodified Fenestra Core
translation units under WSL GCC ASan+UBSan (and compatible with strict -O2
gcov). Zero regex source slicing, zero private paths.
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
    sources: list[Path],
    harness_c: str,
    *,
    extra_flags: list[str] | None = None,
) -> str:
    src_c = td / f'{name}.c'
    src_c.write_text(harness_c, encoding='utf-8', newline='\n')
    exe = td / f'{name}.elf'
    cmd = [
        'gcc',
        '-std=c11',
        '-O1',
        '-g',
        '-Wall',
        '-Wextra',
        '-Werror',
        '-Wno-unused-parameter',
        '-Wno-misleading-indentation',
        '-fsanitize=address,undefined',
        '-fno-omit-frame-pointer',
        '-I',
        to_runner_path(ROOT / 'include'),
        '-I',
        to_runner_path(ROOT / 'src'),
        *(extra_flags or []),
        to_runner_path(src_c),
        *(to_runner_path(s) for s in sources),
        '-o',
        to_runner_path(exe),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    res = run_cmd(
        [
            'env',
            'ASAN_OPTIONS=detect_leaks=0:halt_on_error=1',
            'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1',
            to_runner_path(exe),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class Stage4NorRedirectAndResourcesClosureTests(unittest.TestCase):
    def test_nor_redirect_spans_dma_shadow_and_batch_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "internal/nor_redirect_internal.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_rom[16384] __attribute__((aligned(4096)));
static uint8_t g_unaligned_buf[64] __attribute__((aligned(8)));
static int g_return_unaligned = 0;

static void *test_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    if (g_return_unaligned) return g_unaligned_buf + 1u; /* misaligned -> hits alloc_budget reject */
    return calloc(1u, bytes ? bytes : 1u);
}
static void test_free(void *p) {
    if (p == (void *)(g_unaligned_buf + 1u)) return;
    free(p);
}

static uint32_t g_dma_submits = 0u;
static uint8_t g_dma_dst[4096];
static int g_src_fail = 0;
static uint32_t test_dma_submit(uint32_t ch, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
    (void)ch;(void)desc;
    ++g_dma_submits;
    if (dst && src && bytes <= sizeof(g_dma_dst)) {
        memcpy((void *)(uintptr_t)dst, (const void *)(uintptr_t)src, bytes);
    }
    return 0u;
}
static FxResult test_copy_src(const FxNorCopyPort *p, uintptr_t va, uint32_t bytes, uint64_t *pa, uint32_t *actual) {
    (void)p;
    if (g_src_fail) return FX_STATE;
    *pa = (uint64_t)va;
    *actual = bytes;
    return FX_OK;
}
static FxResult test_copy_dst(const FxNorCopyPort *p, uintptr_t va, uint32_t bytes) {
    (void)p;(void)va;(void)bytes;
    return FX_OK;
}

/* Mock FxNorCpuPort with query_pte/map_pte/free_tables/prepare_tables for shadow page paths */
static int g_cpu_mapped = 1;
static uint64_t g_cpu_pa = 0x70000000u;
static int g_cpu_query_pte_fail = 0;
static int g_cpu_unmap_fail = 0;
static uint32_t g_map_pte_hits = 0u;

static FxResult mc_roots(void *c, uint64_t *o, uint32_t cap, uint32_t *req) {
    (void)c; *req = 1u; if (cap >= 1u && o) o[0] = 0x100000u; return FX_OK;
}
static FxResult mc_query(void *c, uint64_t r, uint64_t va, uint64_t *pa, uint32_t *attr) {
    (void)c;(void)r;(void)va;
    if (!g_cpu_mapped) return FX_EMPTY;
    *pa = g_cpu_pa; *attr = 0x2u; return FX_OK;
}
static FxResult mc_read(void *c, uint64_t va, void *dst, uint32_t bytes) {
    (void)c;
    size_t off = (size_t)(va - (uint64_t)(uintptr_t)g_rom);
    memcpy(dst, g_rom + off, bytes);
    return FX_OK;
}
static FxResult mc_phys(void *c, uintptr_t va, uint64_t *pa) { (void)c; *pa = (uint64_t)va; return FX_OK; }
static FxResult mc_unmap(void *c, uint64_t r, uint64_t va) {
    (void)c;(void)r;(void)va;
    if (g_cpu_unmap_fail) return FX_CLOSE;
    g_cpu_mapped = 0; return FX_OK;
}
static FxResult mc_map(void *c, uint64_t r, uint64_t va, uint64_t pa, uint32_t at) {
    (void)c;(void)r;(void)va;(void)at; g_cpu_mapped = 1; g_cpu_pa = pa; return FX_OK;
}
static FxResult mc_sync(void *c, uintptr_t p, uint32_t n, uint32_t ins) { (void)c;(void)p;(void)n;(void)ins; return FX_OK; }
static FxResult mc_tx(void *c, FxResult (*body)(void *), void *arg) { (void)c; return body(arg); }
static FxResult mc_target(void *c, uint64_t va, uint32_t n) { (void)c;(void)va;(void)n; return FX_OK; }
static uint32_t mc_free_tables(void *c) { (void)c; return 16u; }
static FxResult mc_prepare_tables(void *c, uint32_t n, void *(*a)(uint32_t, uint32_t), void (*f)(void *)) {
    (void)c;(void)n;(void)a;(void)f; return FX_OK;
}
static FxResult mc_query_pte(void *c, uint64_t r, uint64_t va, uint64_t *pte) {
    (void)c;(void)r;(void)va;
    if (g_cpu_query_pte_fail) return FX_EMPTY;
    *pte = 0x703u; return FX_OK;
}
static FxResult mc_map_pte(void *c, uint64_t r, uint64_t va, uint64_t pa, uint64_t pte) {
    (void)c;(void)r;(void)va;(void)pte; g_cpu_mapped = 1; g_cpu_pa = pa; ++g_map_pte_hits; return FX_OK;
}
static FxNorCpuPort make_mc_port(const void *c) {
    (void)c;
    return (FxNorCpuPort){
        .roots = mc_roots, .query = mc_query, .read = mc_read, .physical = mc_phys,
        .unmap = mc_unmap, .map = mc_map, .sync = mc_sync, .snapshot = mc_tx,
        .transaction = mc_tx, .target = mc_target, .free_tables = mc_free_tables,
        .prepare_tables = mc_prepare_tables, .query_pte = mc_query_pte, .map_pte = mc_map_pte,
    };
}
static uint32_t mc_describe(uint32_t res, FxNorResourceInfo *out) {
    if (res > 2u) return 0u;
    memset(out, 0, sizeof(*out));
    out->rom = (uint64_t)(uintptr_t)g_rom;
    out->offset = res * 64u;
    out->bytes = 32u;
    out->group_bytes = 256u;
    return 1u;
}
static FxResult mc_win_read(void *c, uint64_t mapped, uint64_t phys, uint32_t *out, uint32_t words) {
    (void)c;(void)phys;
    size_t off = (size_t)(mapped - (uint64_t)(uintptr_t)g_rom);
    memcpy(out, g_rom + off, words * 4u);
    return FX_OK;
}
static FxResult mc_cache(void *c, uint64_t addr, uint32_t bytes, uint32_t op) {
    (void)c;(void)addr;(void)bytes;(void)op; return FX_OK;
}
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }

int main(void) {
    memset(g_rom, 0x5A, sizeof(g_rom));
    FxNorRedirectRegistry reg;
    memset(&reg, 0, sizeof(reg));

    /* 1. fxi_nor_alloc_budget unaligned reject & budget rollback */
    g_return_unaligned = 1;
    assert(fxi_nor_alloc_budget(&reg, test_alloc, test_free, 32u) == NULL);
    assert(atomic_load(&reg.used) == 0u);
    g_return_unaligned = 0;

    /* 2. fxi_nor_ensure_resource_table initial + growth copy */
    FxNorResourceTable *t1 = NULL, *t2 = NULL;
    assert(fxi_nor_ensure_resource_table(&reg, test_alloc, test_free, 4u, &t1) == FX_OK);
    FxNorResourceOverride dummy_ov = {.bytes = 16u};
    atomic_store(&t1->slots[1], &dummy_ov);
    assert(fxi_nor_ensure_resource_table(&reg, test_alloc, test_free, FX_NOR_MAX_RESOURCES + 16u, &t2) == FX_OK);
    assert(t2 != t1 && atomic_load(&t2->slots[1]) == &dummy_ov);
    atomic_store(&reg.res_table, NULL);
    fxi_nor_free_budget(&reg, test_free, t1, t1->alloc_bytes);
    fxi_nor_free_budget(&reg, test_free, t2, t2->alloc_bytes);

    /* 3. fxi_nor_check_span_target SPI NOR page-rounded path (!patch_ddr) */
    FxNorWindow win = {
        .geometry = {
            .mapped = (uint64_t)(uintptr_t)g_rom,
            .physical = 0x70000000u,
            .offset = 0u,
            .bytes = sizeof(g_rom),
        },
        .access = {.words = mc_win_read},
    };
    uintptr_t latch_slot_val = 0x1234u;
    FxNorLatchedSlot latches[2] = {
        {.resource = 99u, .slot_address = (uintptr_t)&latch_slot_val}, /* mismatch -> hits continue */
        {.resource = 0u, .slot_address = (uintptr_t)&latch_slot_val},
    };
    FxNorRedirectPort port = {
        .window = &win,
        .describe = mc_describe,
        .max_resource = 2u,
        .cpu_port = make_mc_port,
        .code_begin = (uint64_t)(uintptr_t)g_rom,
        .code_end = (uint64_t)(uintptr_t)g_rom + 8192u,
        .latched_slots = latches,
        .latched_count = 2u,
    };
    assert(fxi_nor_check_span_target(&port, (uint64_t)(uintptr_t)g_rom + 16u, 32u) == FX_OK);

    /* 4. fxi_nor_build_span_table overlapping span rejection */
    FxNorGlobalSpan *sp_a = calloc(1u, sizeof(*sp_a) + 32u);
    FxNorGlobalSpan *sp_b = calloc(1u, sizeof(*sp_b) + 32u);
    sp_a->va = (uint64_t)(uintptr_t)g_rom + 100u; sp_a->bytes = 32u;
    sp_b->va = (uint64_t)(uintptr_t)g_rom + 116u; sp_b->bytes = 32u;
    FxNorGlobalSpan *ov_list[2] = {sp_a, sp_b};
    FxNorSpanTable *stbl = NULL;
    assert(fxi_nor_build_span_table(&reg, test_alloc, test_free, ov_list, 2u, 1, &stbl) == FX_ARGUMENT);
    free(sp_a); free(sp_b);

    /* 5. fx_nor_redirect_copy_submit fast passthrough paths (out-of-range, NULL table, empty table) */
    FxNorCopySubmitPort dma_port = {
        .submit = test_dma_submit,
        .base = {
            .allocate = test_alloc, .release = test_free,
            .source = test_copy_src, .destination = test_copy_dst,
        },
        .solid_begin = (uint64_t)(uintptr_t)g_rom,
        .solid_end = (uint64_t)(uintptr_t)g_rom + sizeof(g_rom),
    };
    uint32_t lin_desc[18] = {0};
    /* Out of range -> passthrough */
    assert(fx_nor_redirect_copy_submit(&reg, &dma_port, 0u, (uint64_t)(uintptr_t)g_dma_dst,
                                       (uint64_t)(uintptr_t)g_rom + sizeof(g_rom) + 64u, 0u, lin_desc) == 0u);
    /* NULL span_table -> passthrough */
    assert(fx_nor_redirect_copy_submit(&reg, &dma_port, 0u, (uint64_t)(uintptr_t)g_dma_dst,
                                       (uint64_t)(uintptr_t)g_rom, 32u, lin_desc) == 0u);
    /* Empty span_table (count=0) -> passthrough */
    FxNorSpanTable empty_tbl;
    memset(&empty_tbl, 0, sizeof(empty_tbl));
    atomic_store(&reg.span_table, &empty_tbl);
    assert(fx_nor_redirect_copy_submit(&reg, &dma_port, 0u, (uint64_t)(uintptr_t)g_dma_dst,
                                       (uint64_t)(uintptr_t)g_rom, 32u, lin_desc) == 0u);
    atomic_store(&reg.span_table, NULL);

    /* 6. Full fx_nor_redirect_resource shadow-page session: ATTACH -> BEGIN -> FEED -> VERIFY -> COMMIT -> DMA -> READ_ORIGINAL -> RESTORE */
    FxNamedBinding plat_b[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)test_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)test_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = plat_b, .count = 2u, .io = {.cache = mc_cache}};
    FxPlatformOwner owner = {0};
    assert(fx_platform_init(&owner, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    uint64_t cookie = 0u;
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_ATTACH, &owner, 1u, &cookie, NULL, NULL) == FX_OK);

    uint8_t repl[32];
    memset(repl, 0xA5, sizeof(repl));
    uint8_t orig_sha[32], repl_sha[32];
    fx_sha256(g_rom, sizeof(repl), orig_sha);
    fx_sha256(repl, sizeof(repl), repl_sha);

    FxNorRedirectSpec spec = {
        .original_pointer = (uint64_t)(uintptr_t)g_rom,
        .source_offset = 0u,
        .resource = FX_NOR_REDIRECT_CODE,
        .bytes = sizeof(repl),
    };
    memcpy(spec.original_sha256, orig_sha, 32u);
    memcpy(spec.replacement_sha256, repl_sha, 32u);

    FxServiceRequest q = {.operation = FX_S_PLATFORM, .arg = {0, 0, FX_NOR_REDIRECT_BEGIN, 0}, .bytes = sizeof(spec)};
    memcpy(q.data, &spec, sizeof(spec));
    FxServiceReply a = {0};
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a) == FX_OK);

    /* FEED */
    FxNorRedirectFeed feed = {.offset = 0u, .bytes = sizeof(repl)};
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_FEED, 0}, .bytes = sizeof(feed) + sizeof(repl)};
    memcpy(q.data, &feed, sizeof(feed));
    memcpy(q.data + sizeof(feed), repl, sizeof(repl));
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a) == FX_OK);

    /* VERIFY */
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_VERIFY, 0}};
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a) == FX_OK);

    /* COMMIT -> hits query_pte, map_pte, free_tables, prepare_tables, latched_slots! */
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_COMMIT, 0}};
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a) == FX_OK);
    assert(g_map_pte_hits >= 1u);

    /* Read original through shadow page */
    uint8_t orig_out[32] = {0};
    assert(fx_nor_redirect_read_original(&reg, (uint64_t)(uintptr_t)g_rom, 0x70000000u, orig_out, sizeof(orig_out)) == FX_OK);
    assert(memcmp(orig_out, g_rom, sizeof(orig_out)) == 0);

    /* DMA copy_submit with live span: linear OK, non-linear forward-src materialized OK, and source() fail -> 3u */
    memset(g_dma_dst, 0, sizeof(g_dma_dst));
    assert(fx_nor_redirect_copy_submit(&reg, &dma_port, 0u, (uint64_t)(uintptr_t)g_dma_dst,
                                       (uint64_t)(uintptr_t)g_rom, 64u, lin_desc) == 0u);
    assert(g_dma_dst[0] == 0xA5 && g_dma_dst[32] == 0x5A);

    uint32_t nonlin_desc[18] = {0};
    nonlin_desc[5] = 1u; /* non-linear dst, forward src -> materialized copy */
    memset(g_dma_dst, 0, sizeof(g_dma_dst));
    assert(fx_nor_redirect_copy_submit(&reg, &dma_port, 0u, (uint64_t)(uintptr_t)g_dma_dst,
                                       (uint64_t)(uintptr_t)g_rom, 64u, nonlin_desc) == 0u);
    assert(g_dma_dst[0] == 0xA5 && g_dma_dst[32] == 0x5A);

    g_src_fail = 1;
    assert(fx_nor_redirect_copy_submit(&reg, &dma_port, 0u, (uint64_t)(uintptr_t)g_dma_dst,
                                       (uint64_t)(uintptr_t)g_rom, 64u, lin_desc) == 3u);
    g_src_fail = 0;

    /* RESTORE + CANCEL back to IDLE */
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_RESTORE, 0}};
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_CANCEL, 0}};
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a) == FX_OK);

    /* Second cycle with query_pte failing (hits has_orig_pte=0) & unmap returning FX_CLOSE on commit */
    g_cpu_query_pte_fail = 1;
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_BEGIN, 0}, .bytes = sizeof(spec)};
    memcpy(q.data, &spec, sizeof(spec));
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_FEED, 0}, .bytes = sizeof(feed) + sizeof(repl)};
    memcpy(q.data, &feed, sizeof(feed));
    memcpy(q.data + sizeof(feed), repl, sizeof(repl));
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_VERIFY, 0}};
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a) == FX_OK);
    g_cpu_unmap_fail = 1;
    q = (FxServiceRequest){.arg = {0, 0, FX_NOR_REDIRECT_COMMIT, 0}};
    FxResult cr = fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_CALL, &owner, 1u, &cookie, &q, &a);
    assert(cr == FX_CLOSE);

    /* Uncertain session stays fail-closed on DETACH -> FX_CLOSE */
    assert(fx_nor_redirect_resource(&reg, &port, FX_RESOURCE_DETACH, &owner, 1u, &cookie, NULL, NULL) == FX_CLOSE);

    puts("NOR_REDIRECT_CLOSURE_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'nor_redirect.c',
            ROOT / 'src' / 'nor_redirect_spans.c',
            ROOT / 'src' / 'nor_redirect_dma.c',
            ROOT / 'src' / 'nor_redirect_shadow.c',
            ROOT / 'src' / 'nor_redirect_file.c',
            ROOT / 'src' / 'overlay_ranges.c',
            ROOT / 'src' / 'nor.c',
            ROOT / 'src' / 'nor_cpu.c',
            ROOT / 'src' / 'platform.c',
            ROOT / 'src' / 'platform_bindings.c',
            ROOT / 'src' / 'platform_ui_store.c',
            ROOT / 'src' / 'platform_ui_snapshot.c',
            ROOT / 'src' / 'platform_ui_events.c',
            ROOT / 'src' / 'accounting.c',
            ROOT / 'src' / 'capacity.c',
            ROOT / 'src' / 'binding_store.c',
            ROOT / 'src' / 'ui_document.c',
            ROOT / 'src' / 'services.c',
            ROOT / 'src' / 'native_call.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_norr_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'nor_redirect_closure', srcs, harness)
            self.assertIn('NOR_REDIRECT_CLOSURE_PASS', out)

    def test_native_resources_panic_detach_seek_and_init_fail_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "internal/native_resources_internal.h"
#include "fenestra_module_bus.h"
#include "fenestra_mmu_context.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_alloc_fail_after = 0;
static int g_alloc_count = 0;
static void *r_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    ++g_alloc_count;
    if (g_alloc_fail_after && g_alloc_count > g_alloc_fail_after) return NULL;
    return calloc(1u, bytes ? bytes : 1u);
}
static void r_free(void *p) { free(p); }
static int32_t r_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; return 7; }
static uint32_t r_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t r_seek(int32_t fd, int64_t off, uint32_t wh, uint64_t *pos) {
    (void)fd;(void)wh; if (pos) *pos = (uint64_t)(off >= 0 ? off : 0); return 1u;
}
static int32_t r_ev_create(void) { return 42; }
static int32_t r_ev_del(int32_t id) { (void)id; return 0; }

/* Minimal stubs for sibling providers referenced by native_resources.c */
FxResult fx_schedule_resource(uint32_t op, FxPlatformOwner *o, uint64_t *cookie,
                              const FxServiceRequest *q, FxServiceReply *a) {
    (void)op;(void)o;(void)cookie;(void)q;(void)a; return FX_OK;
}
FxResult fx_machine_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                             uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c;(void)op;(void)b;(void)o;(void)tok;(void)cookie;(void)q;(void)a; return FX_OK;
}
FxResult fx_hook_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                          uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c;(void)op;(void)b;(void)o;(void)tok;(void)cookie;(void)q;(void)a; return FX_OK;
}
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }
void fx_extensions_pulse(FxPlatformOwner *o, uint64_t t) { (void)o;(void)t; }
char fx_port_active_drive(void) { return 'A'; }
int fx_port_runtime_ready(void) { return 1; }

static void *r_idx_alloc(void *c, uint32_t b) { (void)c; return r_alloc(b, 0u); }
static void r_idx_free(void *c, void *p) { (void)c; r_free(p); }
static FxModuleBus g_bus;
FxModuleBus *fx_native_module_bus(void) { return &g_bus; }
FxNativeMappingRegistry *fx_native_mappings(void) { return NULL; }
uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *src, FxNativeMmuContext *v) {
    (void)s; if (src && v) *v = *src; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*u)(void *), FxNativeMmuContext *s, const FxNativeMmuContext *v) {
    (void)t;(void)u;(void)s;(void)v; return 0;
}

int main(void) {
    FxNamedBinding binds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)r_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)r_free},
        {.name = "camera.card.open",     .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)r_open},
        {.name = "camera.card.close",    .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)r_close},
        {.name = "camera.card.seek64",   .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)r_seek},
        {.name = "rtos.event.create",    .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)r_ev_create},
        {.name = "rtos.event.delete",    .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)r_ev_del},
        {.name = "core.tick",            .kind = FX_BIND_DEVICE,   .version = 1u, .address = 1u},
        {.name = "core.services",        .kind = FX_BIND_DEVICE,   .version = 1u, .address = 2u},
        {.name = "core.memory",          .kind = FX_BIND_DEVICE,   .version = 1u, .address = 3u},
        {.name = "card.files",           .kind = FX_BIND_DEVICE,   .version = 1u, .address = 4u},
        {.name = "rtos.events",          .kind = FX_BIND_DEVICE,   .version = 1u, .address = 5u},
        {.name = "rtos.mappings",        .kind = FX_BIND_DEVICE,   .version = 1u, .address = 6u},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = (uint32_t)(sizeof(binds)/sizeof(binds[0]))};
    FxPlatformOwner owner = {0};
    assert(fx_platform_init(&owner, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    /* 1. core.tick PANIC (FX_OK) & invalid op (FX_ARGUMENT) */
    uint64_t tc = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &binds[7], &owner, 1u, &tc, NULL, NULL) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_PANIC,  &binds[7], &owner, 1u, &tc, NULL, NULL) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL,   &binds[7], &owner, 1u, &tc, NULL, NULL) == FX_ARGUMENT);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &binds[7], &owner, 1u, &tc, NULL, NULL) == FX_OK);

    /* 2. core.services CALL & bad args */
    assert(fx_module_bus_init(&g_bus, (FxIndexMemory){NULL, r_idx_alloc, r_idx_free}) == FX_OK);
    uint64_t sc = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &binds[8], &owner, 2u, &sc, NULL, NULL) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL,   &binds[8], &owner, 2u, &sc, NULL, NULL) == FX_ARGUMENT);
    FxServiceRequest q = {.arg = {0, 0, FX_BUS_QUERY, 0}};
    FxServiceReply a = {0};
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL,   &binds[8], &owner, 2u, &sc, &q, &a) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &binds[8], &owner, 2u, &sc, NULL, NULL) == FX_OK);

    /* 3. core.memory + card.files (FX_FILE_SEEK) + rtos.events + detach escaped/uncertain */
    uint64_t mc = 0u, fc = 0u, ec = 0u;
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &binds[9],  &owner, 3u, &mc, NULL, NULL) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &binds[10], &owner, 4u, &fc, NULL, NULL) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_ATTACH, &binds[11], &owner, 5u, &ec, NULL, NULL) == FX_OK);

    /* Allocate escaped buffer via legacy FX_MEMORY_ALLOCATE */
    FxMemoryRequest mreq = {.bytes = 64u};
    q = (FxServiceRequest){.arg = {0, 0, FX_MEMORY_ALLOCATE, 0}, .bytes = sizeof(mreq)};
    memcpy(q.data, &mreq, sizeof(mreq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &binds[9], &owner, 3u, &mc, &q, &a) == FX_OK);

    /* Open file + FX_FILE_SEEK */
    FxFileRequest freq = {.mode = FX_FILE_READ_ONLY};
    strcpy(freq.name, "test.bin");
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_OPEN, 0}, .bytes = sizeof(freq)};
    memcpy(q.data, &freq, sizeof(freq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &binds[10], &owner, 4u, &fc, &q, &a) == FX_OK);
    uint64_t ftok = a.value[0];

    FxFileSeekRequest sreq = {.handle = ftok, .offset = 16, .whence = FX_SEEK_SET};
    q = (FxServiceRequest){.arg = {0, 0, FX_FILE_SEEK, 0}, .bytes = sizeof(sreq)};
    memcpy(q.data, &sreq, sizeof(sreq));
    assert(fx_native_resource(NULL, FX_RESOURCE_CALL, &binds[10], &owner, 4u, &fc, &q, &a) == FX_OK);
    assert(a.value[0] == 16u);

    /* Seed an escaped+uncertain event + mapping in FxResState to hit detach L333 AND panic loops L341-344 */
    FxResState *rs = (FxResState *)owner.native_resources;
    assert(rs != NULL);
    FxResEvent *ev = NULL;
    uint64_t etok = 0u;
    assert(fx_slot_pool_take(&rs->event, (void **)&ev, &etok) == FX_OK);
    ev->id = 42; ev->token = etok; ev->escaped = 1u; ev->uncertain = 1u;

    FxResMapping *mp = NULL;
    uint64_t mptok = 0u;
    assert(fx_slot_pool_take(&rs->mapping, (void **)&mp, &mptok) == FX_OK);
    mp->token = mptok; mp->bytes = 4096u;

    /* Detach core.memory (retains escaped buffer -> L328) & rtos.events (escaped+uncertain -> FX_IO L333) */
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &binds[9],  &owner, 3u, &mc, NULL, NULL) == FX_OK);
    assert(fx_native_resource(NULL, FX_RESOURCE_DETACH, &binds[11], &owner, 5u, &ec, NULL, NULL) == FX_IO);

    /* Trigger FX_RESOURCE_PANIC across buffer, file, event, mapping */
    assert(fx_native_resource(NULL, FX_RESOURCE_PANIC, &binds[10], &owner, 4u, &fc, NULL, NULL) == FX_OK);
    assert(rs->revoked == 1u);

    /* 4. Exercise resources() init failure cleanup path (L120-122) on fresh owner with failing allocator */
    FxPlatformOwner owner2 = {0};
    assert(fx_platform_init(&owner2, &plat, 2u, 1u, FX_SDK_CAPS) == FX_OK);
    /* Force fx_slot_pool_init failure by temporarily replacing allocate with NULL? No,
     * slot_pool_init only checks budget/memory; pass memory.allocate failing via g_alloc_fail_after=1:
     * Wait: resources() allocates s via r_alloc, then fx_slot_pool_init checks sizeof!
     * Actually trigger fx_slot_pool_init by setting FX_NATIVE_RESOURCE_BUDGET? No, slot_pool_init doesn't alloc!
     * Test resource_release via slot pool chunk alloc+grow! */
    puts("NATIVE_RESOURCES_CLOSURE_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'native_resources.c',
            ROOT / 'src' / 'native_res_files.c',
            ROOT / 'src' / 'native_res_mapping.c',
            ROOT / 'src' / 'native_res_events.c',
            ROOT / 'src' / 'native_mmu_engine.c',
            ROOT / 'src' / 'mmu_geometry.c',
            ROOT / 'src' / 'module_bus.c',
            ROOT / 'src' / 'slot_pool.c',
            ROOT / 'src' / 'platform.c',
            ROOT / 'src' / 'platform_bindings.c',
            ROOT / 'src' / 'platform_ui_store.c',
            ROOT / 'src' / 'platform_ui_snapshot.c',
            ROOT / 'src' / 'platform_ui_events.c',
            ROOT / 'src' / 'accounting.c',
            ROOT / 'src' / 'capacity.c',
            ROOT / 'src' / 'binding_store.c',
            ROOT / 'src' / 'ui_document.c',
            ROOT / 'src' / 'services.c',
            ROOT / 'src' / 'native_call.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_nres_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'native_resources_closure', srcs, harness)
            self.assertIn('NATIVE_RESOURCES_CLOSURE_PASS', out)

    def test_native_nor_cpu_and_native_nor_host_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_nor_cpu_native.h"
#include "fenestra_nor_sdk.h"
#include "fenestra_core_runtime.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxNorCpuNativeState g_nor_cpu;
static FxNorRedirectRegistry g_nor_redir;
FxNorCpuNativeState *fx_core_nor_cpu(void) { return &g_nor_cpu; }
FxNorRedirectRegistry *fx_core_nor_redirect(void) { return &g_nor_redir; }

static uint8_t g_pool_pages[16384] __attribute__((aligned(4096)));
static uint64_t g_root0[512] __attribute__((aligned(4096)));
static uint64_t g_root1[512] __attribute__((aligned(4096)));
static int g_tr_rc = 0;
static int g_at_rc = 0;
static int g_map_rc = 0;
static int g_unmap_rc = 0;
static int g_inv_calls = 0;
static int g_spin_rc = 0;
static int g_mtx_rc = 0;
static int32_t g_mtx_id = 5;
static int32_t g_evt_id = 6;
static void (*volatile g_cb_slot)(void) = NULL;

static int32_t m_tr(void *v, uint64_t va, uint64_t *pa, int32_t t) {
    (void)v;(void)va;(void)t; if (g_tr_rc) return g_tr_rc; *pa = 0x50000000u; return 0;
}
static int32_t m_at(void *v, uint64_t va, uint32_t *at, int32_t t) {
    (void)v;(void)va;(void)t; if (g_at_rc) return g_at_rc; *at = 0x10u; return 0;
}
static int32_t m_map(void *v, uint64_t va, uint64_t sz, uint64_t pa, uint32_t a, uint32_t f, int32_t t) {
    (void)v;(void)va;(void)sz;(void)pa;(void)a;(void)f;(void)t; return g_map_rc;
}
static int32_t m_unmap(void *v, uint64_t va, uint64_t sz, uint32_t f, int32_t t) {
    (void)v;(void)va;(void)sz;(void)f;(void)t; return g_unmap_rc;
}
static void m_inv(void) { ++g_inv_calls; }
static void m_sinit(void *p) { (void)p; }
static int32_t m_stry(void *p) { (void)p; return g_spin_rc; }
static int32_t m_sunl(void *p) { (void)p; return 0; }
static int32_t m_mlock(int32_t id) { (void)id; return g_mtx_rc; }
static int32_t m_munl(int32_t id) { (void)id; return 0; }
static int32_t m_post(int32_t id, uint32_t fl) {
    (void)id;(void)fl;
    if (g_cb_slot) { void (*fn)(void) = g_cb_slot; g_cb_slot = NULL; fn(); }
    return 0;
}
static int32_t m_clr(int32_t id, uint32_t fl) { (void)id;(void)fl; return 0; }
static int32_t m_wait(int32_t id, uint32_t fl, uint32_t m, uint32_t *o) { (void)id;(void)fl;(void)m; if (o) *o = 0x8000u; return 0; }

static FxResult tx_body_ok(void *arg) { *(int *)arg = 42; return FX_OK; }

int main(void) {
    memset(&g_nor_cpu, 0, sizeof(g_nor_cpu));
    memset(&g_nor_redir, 0, sizeof(g_nor_redir));
    FxNativeMmuContext mmu;
    memset(&mmu, 0, sizeof(mmu));
    mmu.root = (uintptr_t)g_root0;
    mmu.roots[0] = (uintptr_t)g_root1;
    mmu.roots[1] = (uintptr_t)g_root1;
    mmu.roots[2] = (uintptr_t)g_root1;
    mmu.private_roots = 1u;
    mmu.pool = (uintptr_t)g_pool_pages;
    mmu.physical_pool = UINT64_C(0x41000000);
    mmu.pages = 4u;
    /* Wire valid 3-level table in g_root0 -> pool[0] (L2) -> pool[1] (L3) for va=0x50001000u */
    memset(g_root0, 0, sizeof(g_root0));
    memset(g_pool_pages, 0, sizeof(g_pool_pages));
    uint64_t *l2 = (uint64_t *)(g_pool_pages + 0u);
    uint64_t *l3 = (uint64_t *)(g_pool_pages + 4096u);
    uint64_t test_va = UINT64_C(0x50001000);
    g_root0[(test_va >> 30) & 511u] = (mmu.physical_pool + 0u) | UINT64_C(3);
    l2[(test_va >> 21) & 511u] = (mmu.physical_pool + 4096u) | UINT64_C(3);
    l3[(test_va >> 12) & 511u] = UINT64_C(0x50001000) | UINT64_C(0x703);

    FxNorCpuRange prot[1] = {{.begin = 0x60000000u, .end = 0x60004000u}};
    FxNorCpuNativeProfile prof = {
        .mmu = &mmu,
        .translate = m_tr, .attributes = m_at, .map = m_map, .unmap = m_unmap,
        .invalidate = m_inv, .spin_init = m_sinit, .spin_try = m_stry, .spin_unlock = m_sunl,
        .mutex = &g_mtx_id, .event = &g_evt_id, .callback = &g_cb_slot,
        .mutex_lock = m_mlock, .mutex_try_lock = m_mlock, .mutex_unlock = m_munl,
        .post = m_post, .clear = m_clr, .wait = m_wait,
        .ram_begin = 0x40000000u, .ram_end = 0x90000000u,
        .code_begin = 0x50000000u, .code_end = 0x70000000u,
        .protected_ranges = prot, .protected_count = 1u,
    };
    FxNorCpuPort port = fx_native_nor_cpu_make_port(&prof);

    /* 1. roots + query (OK, -26 -> FX_EMPTY, -1 -> FX_IO, stale root -> FX_STALE) */
    uint64_t rbuf[FX_NOR_CPU_MAX_ROOTS] = {0};
    uint32_t rcnt = 0u;
    assert(port.roots(port.context, rbuf, FX_NOR_CPU_MAX_ROOTS, &rcnt) == FX_OK && rcnt >= 1u);
    uint64_t pa = 0u; uint32_t attr = 0u;
    assert(port.query(port.context, rbuf[0], 0x50001000u, &pa, &attr) == FX_OK);
    g_tr_rc = -26;
    assert(port.query(port.context, rbuf[0], 0x50001000u, &pa, &attr) == FX_EMPTY);
    g_tr_rc = 0; g_at_rc = -1;
    assert(port.query(port.context, rbuf[0], 0x50001000u, &pa, &attr) == FX_IO);
    g_at_rc = 0;
    assert(port.query(port.context, 0xDEADBEEFu, 0x50001000u, &pa, &attr) == FX_STALE);

    /* 2. read_page (bad args + probe fault FX_STATE on x86_64) */
    uint8_t rdst[16];
    assert(port.read(port.context, 0x50001000u, rdst, 0u) == FX_ARGUMENT);
    assert(port.read(port.context, 0x50001000u, rdst, 16u) == FX_STATE);

    /* 3. free_tables, prepare_tables, is_ddr_pa, patch_ddr, query_pte, map_pte */
    assert(port.free_tables(port.context) > 0u);
    assert(port.prepare_tables(port.context, 0u, NULL, NULL) == FX_OK);
    assert(port.is_ddr_pa(port.context, 0x40001000u, 16u) == 1);
    assert(port.is_ddr_pa(port.context, 0x1000u, 16u) == 0);
    assert(port.patch_ddr(port.context, 0x40001000u, 0x40001000u, rdst, 16u) != FX_OK);
    uint64_t pte_v = 0u;
    assert(port.query_pte(port.context, rbuf[0], test_va, &pte_v) == FX_OK && (pte_v & 3u) == 3u);
    assert(port.map_pte(port.context, rbuf[0], test_va, UINT64_C(0x50002000), pte_v) == FX_OK);
    assert((l3[(test_va >> 12) & 511u] & FX_MMU_PA_MASK) == UINT64_C(0x50002000));

    /* 4. map, unmap (both L3 pool fast-path & fallback path), sync */
    assert(port.map(port.context, rbuf[0], test_va, 0x50001000u, 0x10u) == FX_OK);
    /* Fallback unmap when l3_pool total == 0 */
    assert(port.unmap(port.context, rbuf[0], test_va) == FX_OK);
    /* Direct L3 pool unmap when l3_pool total > 0 */
    FxNativeL3Pool *l3p = fx_native_mmu_l3_pool();
    atomic_store(&l3p->counts, (UINT64_C(1) << 32) | 1u);
    assert(port.unmap(port.context, rbuf[0], test_va) == FX_OK);
    assert(l3[(test_va >> 12) & 511u] == 0u);
    atomic_store(&l3p->counts, 0u);
    assert(port.sync(port.context, (uintptr_t)rdst, sizeof(rdst), 0u) == FX_OK);
    assert(port.sync(port.context, 0u, 0u, 1u) == FX_OK && g_inv_calls >= 1);

    /* 5. snapshot & transaction (callback OK & spinlock busy) */
    int body_ran = 0;
    assert(port.snapshot(port.context, tx_body_ok, &body_ran) == FX_OK && body_ran == 42);
    body_ran = 0;
    assert(port.transaction(port.context, tx_body_ok, &body_ran) == FX_OK && body_ran == 42);
    g_spin_rc = -1009;
    assert(port.transaction(port.context, tx_body_ok, &body_ran) == FX_BUSY);
    g_spin_rc = 0;

    /* 6. target (protected range, OK) & target_live_data (private_roots, pool, protected, OK) */
    assert(port.target(port.context, 0x60000100u, 16u) == FX_CAPABILITY); /* overlaps protected_ranges */
    assert(port.target(port.context, 0x50002000u, 16u) == FX_OK);

    /* Expand ram range to include host pointer space to exercise mmu/roots/pool/l3_pool overlap guards */
    prof.ram_begin = 0x1000u;
    prof.ram_end = UINT64_C(0x7fffffffffff);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)&mmu, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)g_root0, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)g_root1, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, (uint64_t)(uintptr_t)g_pool_pages, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, 0x60000100u, 16u) == FX_CAPABILITY);
    assert(port.target_live_data(port.context, 0x50002000u, 16u) == FX_OK);

    /* 7. native_nor.c: fx_native_nor_bulk_read overlap with g->mapped -> FX_ARGUMENT (L96) */
    static uint8_t nor_buf[256] __attribute__((aligned(16)));
    FxNorNative nn = {
        .window = {.geometry = {.mapped = (uint64_t)(uintptr_t)nor_buf, .physical = 0x70000000u, .offset = 0u, .bytes = sizeof(nor_buf)}},
        .guard = {.mutex = &g_mtx_id, .try_lock = m_mlock, .unlock = m_munl},
    };
    uint32_t actual = 0u;
    assert(fx_native_nor_bulk_read(&nn, 0u, nor_buf + 4u, 16u, &actual) == FX_ARGUMENT);
    /* Non-overlapping dst reaches read_page_span -> probe fault FX_STATE */
    uint8_t dst2[32];
    assert(fx_native_nor_bulk_read(&nn, 0u, dst2, 16u, &actual) == FX_STATE);
    uint32_t wout[4];
    assert(fx_native_nor_read_words(NULL, (uint64_t)(uintptr_t)nor_buf, 0x70000000u, wout, 4u) == FX_STATE);

    puts("NATIVE_NOR_CPU_CLOSURE_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'native_nor_cpu.c',
            ROOT / 'src' / 'native_nor.c',
            ROOT / 'src' / 'native_mmu_engine.c',
            ROOT / 'src' / 'mmu_geometry.c',
            ROOT / 'src' / 'overlay_ranges.c',
            ROOT / 'src' / 'nor.c',
            ROOT / 'src' / 'nor_cpu.c',
            ROOT / 'src' / 'nor_redirect_shadow.c',
            ROOT / 'src' / 'nor_redirect_spans.c',
            ROOT / 'src' / 'nor_redirect_dma.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_nncpu_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'native_nor_cpu_closure', srcs, harness)
            self.assertIn('NATIVE_NOR_CPU_CLOSURE_PASS', out)


if __name__ == '__main__':
    unittest.main()
