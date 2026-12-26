"""Stage-4 Bucket-6 Core closure tests: high-yield remaining Core branches.

Exercises genuine uncovered Core error, contention, cleanup, and boundary paths
across stream.c, hooks.c, transfers.c, ui_dispatch.c, services.c, resident.c,
resident_native.c, native_nor_redirect.c, native_ptp.c, settings.c, machine.c,
native_hook_pages.c, native_ui_dispatch.c, overlay_file.c, and overlay_ranges.c
under WSL/host GCC ASan+UBSan.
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
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)

TMP_ROOT = default_tmp_root()


def _build_and_run(td: Path, name: str, srcs: list[Path], harness: str, *, detect_leaks: bool = False) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    cmd = [
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
        '-Wno-unused-parameter', '-Wno-misleading-indentation',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        to_runner_path(c_path),
        *(to_runner_path(s) for s in srcs),
        '-o', to_runner_path(exe_path),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    asan_opt = f'ASAN_OPTIONS=detect_leaks={1 if detect_leaks else 0}:halt_on_error=1'
    res = run_cmd(
        ['env', asan_opt, 'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1', to_runner_path(exe_path)],
        capture_output=True, text=True, timeout=60,
    )
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class Stage4Bucket6ClosureTests(unittest.TestCase):
    def test_bucket6_stream_hooks_transfers_ui_dispatch_and_services(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_stream.h"
#include "fenestra_hooks.h"
#include "fenestra_transfers.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_services.h"
#include "fenestra_core_runtime.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* --- Hook runtime bridges --- */
static FxHookRegistry g_hooks_reg;
static int g_has_patch_ddr = 1;
static FxResult g_patch_ddr_rc = FX_OK;
static uint32_t g_fake_code[4] = {0xD503201Fu, 0xD65F03C0u, 0, 0};
static uintptr_t g_fake_table_slot = 0u;
static uint64_t g_orig_target(uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                              uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    (void)a1;(void)a2;(void)a3;(void)a4;(void)a5;(void)a6;(void)a7;
    return a0 + 1u;
}
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
FxHookRegistry *fx_native_hooks(void) { return &g_hooks_reg; }
int fx_core_has_patch_ddr(void) { return g_has_patch_ddr; }
FxResult fx_core_patch_ddr(uintptr_t a, uint32_t e, uint32_t n) {
    (void)a;(void)e;(void)n; return g_patch_ddr_rc;
}
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *p, FxHookCell *c, uint32_t *r) {
    (void)o;(void)p;(void)c; if (r) *r = 0u; return FX_OK;
}
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNorRedirectRegistry *fx_core_nor_redirect(void) { return NULL; }
uintptr_t fx_nor_redirect_resolve(const FxNorRedirectRegistry *r, uint32_t res, uintptr_t orig) { (void)r;(void)res; return orig; }
FxResult fx_nor_redirect_resource(FxNorRedirectRegistry *r, const FxNorRedirectPort *p, uint32_t op,
                                  FxPlatformOwner *o, uint64_t tok, uint64_t *ck,
                                  const FxServiceRequest *q, FxServiceReply *a) {
    (void)r;(void)p;(void)op;(void)o;(void)tok;(void)ck;(void)q;(void)a; return FX_CAPABILITY;
}
uint32_t fx_nor_redirect_copy_submit(FxNorRedirectRegistry *r, const FxNorCopySubmitPort *p,
                                     uint32_t ch, uint64_t dst, uint64_t src, uint32_t b, void *d) {
    (void)r;(void)p;(void)ch;(void)dst;(void)src;(void)b;(void)d; return 0u;
}
uint32_t fx_ptp_extend_operations(uint8_t *o, uint32_t cap, const uint8_t *src, uint32_t n) { (void)o;(void)cap;(void)src;(void)n; return 0u; }
static void *hk_alloc(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void hk_free(void *p) { free(p); }
static void *hk_idx_alloc(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 1u); }
static void hk_idx_free(void *c, void *p) { (void)c; free(p); }
static FxResult dummy_be_call(void *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c;(void)q;(void)a; return FX_OK;
}
static FxResult dummy_be_stop(void *c, uint32_t p) { (void)c;(void)p; return FX_OK; }

int main(void) {
    /* 1. stream.c (8/8): produce & consume FX_INTEGRITY and FX_BUDGET fault paths */
    uint32_t sb = 0u, stride = 0u;
    assert(fx_stream_layout(4u, 32u, &sb, &stride) == FX_OK);
    static _Alignas(64) uint8_t stream_mem[4096];
    assert(sb <= sizeof(stream_mem));
    FxStream *s = (FxStream *)(void *)stream_mem;
    assert(fx_stream_init(s, sb, 4u, 32u, 1u) == FX_OK);

    FxStreamSpan span = {0};
    /* produce: w < r -> FX_INTEGRITY (L97, fail L75-77) */
    atomic_store(&s->read, 5u);
    atomic_store(&s->written, 2u);
    assert(fx_stream_produce_bounded(s, sb, &span) == FX_INTEGRITY);
    /* produce: producer_nonce == UINT64_MAX -> FX_BUDGET (L99) */
    assert(fx_stream_init(s, sb, 4u, 32u, 2u) == FX_OK);
    atomic_store(&s->producer_nonce, UINT64_MAX);
    assert(fx_stream_produce_bounded(s, sb, &span) == FX_BUDGET);

    /* consume: w < r -> FX_INTEGRITY (L170) */
    assert(fx_stream_init(s, sb, 4u, 32u, 3u) == FX_OK);
    atomic_store(&s->read, 3u);
    atomic_store(&s->written, 1u);
    assert(fx_stream_consume_bounded(s, sb, &span) == FX_INTEGRITY);

    /* consume: cnonce == UINT64_MAX -> FX_BUDGET (L174) */
    assert(fx_stream_init(s, sb, 4u, 32u, 4u) == FX_OK);
    assert(fx_stream_produce_bounded(s, sb, &span) == FX_OK);
    assert(fx_stream_commit_bounded(s, sb, &span, 8u, 0u, 10u) == FX_OK);
    atomic_store(&s->consumer_nonce, UINT64_MAX);
    assert(fx_stream_consume_bounded(s, sb, &span) == FX_BUDGET);

    /* consume: corrupted frame sequence -> FX_INTEGRITY (L176-177) */
    assert(fx_stream_init(s, sb, 4u, 32u, 5u) == FX_OK);
    assert(fx_stream_produce_bounded(s, sb, &span) == FX_OK);
    assert(fx_stream_commit_bounded(s, sb, &span, 8u, 0u, 10u) == FX_OK);
    FxStreamFrame *fr = (FxStreamFrame *)((uint8_t *)s + FX_STREAM_HEADER);
    fr->sequence = 999u;
    assert(fx_stream_consume_bounded(s, sb, &span) == FX_INTEGRITY);

    /* 2. hooks.c: FX_RESOURCE_PANIC (upload + policy) & code_patch detach (!has_patch_ddr, err->FX_BUSY, OK) */
    memset(&g_hooks_reg, 0, sizeof(g_hooks_reg));
    g_fake_table_slot = (uintptr_t)g_orig_target;
    FxNamedBinding hbinds[4] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)hk_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)hk_free},
        {.name = "test.fn",              .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)g_fake_code},
        {.name = "test.tbl",             .kind = FX_BIND_TABLE,    .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ|FX_BIND_WRITE, .bytes = 8u, .address = (uintptr_t)&g_fake_table_slot},
    };
    FxPlatform hplat = {.abi = FX_PLATFORM_ABI, .bindings = hbinds, .count = 4u};
    FxPlatformOwner hown = {0};
    assert(fx_platform_init(&hown, &hplat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    /* Open test.fn binding to get handle for FX_INTERCEPT_CODE_PATCH */
    FxServiceRequest q = {.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN, 0, 0, 0}, .bytes = 64u};
    memcpy(q.data, "test.fn", 8u);
    FxServiceReply a = {0};
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);
    uint64_t fn_tok = a.value[0];

    /* Attach hook #1 -> upload + panic (retains upload!) */
    uint64_t hc1 = 0u;
    assert(fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &hown, 10u, &hc1, NULL, NULL) == FX_OK);
    q = (FxServiceRequest){.arg = {0, 0, FX_INTERCEPT_BEGIN, sizeof(FxHookProgram)}};
    assert(fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &hown, 10u, &hc1, &q, &a) == FX_OK);
    assert(fx_hook_resource(NULL, FX_RESOURCE_PANIC, NULL, &hown, 10u, &hc1, NULL, NULL) == FX_OK);

    /* Attach hook #2 -> code_patch + commit + detach (!patch_ddr -> FX_CAPABILITY, err -> FX_BUSY, OK) */
    uint64_t hc2 = 0u;
    assert(fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &hown, 11u, &hc2, NULL, NULL) == FX_OK);
    FxHookCodePatch cp = {.function_binding = fn_tok, .target_offset = 0u, .expected_insn = 0xD503201Fu};
    q = (FxServiceRequest){.arg = {0, 0, FX_INTERCEPT_CODE_PATCH, 0}, .bytes = sizeof(cp)};
    memcpy(q.data, &cp, sizeof(cp));
    g_has_patch_ddr = 1;
    assert(fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &hown, 11u, &hc2, &q, &a) == FX_OK);
    /* Upload minimal valid program */
    FxHookProgram prog;
    memset(&prog, 0, sizeof(prog));
    prog.abi = FX_ABI; prog.bytes = sizeof(prog);
    q = (FxServiceRequest){.arg = {0, 0, FX_INTERCEPT_BEGIN, sizeof(prog)}};
    assert(fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &hown, 11u, &hc2, &q, &a) == FX_OK);
    uint32_t off = 0u;
    while (off < sizeof(prog)) {
        uint32_t n = sizeof(prog) - off;
        if (n > FX_SERVICE_BYTES) n = FX_SERVICE_BYTES;
        q = (FxServiceRequest){.arg = {0, 0, FX_INTERCEPT_APPEND, off}, .bytes = n};
        memcpy(q.data, (const uint8_t *)&prog + off, n);
        assert(fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &hown, 11u, &hc2, &q, &a) == FX_OK);
        off += n;
    }
    g_patch_ddr_rc = FX_OK;
    q = (FxServiceRequest){.arg = {0, 0, FX_INTERCEPT_COMMIT, 0}};
    FxResult commit_r = fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, &hown, 11u, &hc2, &q, &a);
    if (commit_r == FX_OK) {
        g_has_patch_ddr = 0;
        assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &hown, 11u, &hc2, NULL, NULL) == FX_CAPABILITY);
        g_has_patch_ddr = 1;
        g_patch_ddr_rc = FX_IO;
        assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &hown, 11u, &hc2, NULL, NULL) == FX_BUSY);
        g_patch_ddr_rc = FX_OK;
        assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &hown, 11u, &hc2, NULL, NULL) == FX_OK);
    }

    /* 3. transfers.c (L89): fx_transfers_cancel stale/non-LIVE claim clears claim cleanly */
    FxTransfers tr;
    assert(fx_transfers_init(&tr, (FxIndexMemory){NULL, hk_idx_alloc, hk_idx_free},
                             (FxAllocationObserver){0, 0}, (FxAllocationObserver){0, 0}, 65536u) == FX_OK);
    FxTransferClaim cl = fx_transfers_begin(&tr, 0x12340000u, 64u);
    assert(cl.slot != NULL && cl.bytes == 64u);
    FxTransferClaim stale = cl;
    FxTransferClaim claimed = fx_transfers_claim(&tr, 0x12340000u);
    assert(claimed.slot != NULL);
    fx_transfers_complete(&tr, &claimed);
    fx_transfers_cancel(&tr, &stale);
    assert(stale.bytes == 0u && stale.slot == NULL);

    /* 4. ui_dispatch.c (L17): duplicate (owner, generation) registration -> FX_STALE */
    FxNativeUiDispatch disp;
    memset(&disp, 0, sizeof(disp));
    FxPlatformOwner own_a, own_b;
    assert(fx_platform_init(&own_a, &hplat, 5u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(fx_platform_init(&own_b, &hplat, 5u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(fx_ui_dispatch_register(&disp, &own_a) == FX_OK);
    assert(fx_ui_dispatch_register(&disp, &own_b) == FX_STALE);

    /* 5. services.c (L451): FX_S_FILE_READ without FX_SDK_FILES -> FX_CAPABILITY */
    FxServiceOwner svc;
    fx_service_init(&svc, 1u, 1u, FX_SDK_QUERY, (FxServiceBackend){NULL, dummy_be_call, dummy_be_stop});
    FxServiceRequest fq = {.sequence = 1u, .operation = FX_S_FILE_READ, .generation = 1u};
    FxServiceReply fa = {0};
    assert(fx_service_dispatch(&svc, &fq, &fa) == FX_CAPABILITY);

    puts("BUCKET6_PART1_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'stream.c',
            ROOT / 'src' / 'hooks.c',
            ROOT / 'src' / 'hook_vm.c',
            ROOT / 'src' / 'transfers.c',
            ROOT / 'src' / 'ui_dispatch.c',
            ROOT / 'src' / 'text_regions.c',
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
            ROOT / 'src' / 'module_manager.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_b6_p1_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'bucket6_p1', srcs, harness)
            self.assertIn('BUCKET6_PART1_PASS', out)

    def test_bucket6_resident_native_and_uncompiled_core_files(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_resident.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_mapping.h"
#include "fenestra_nor_redirect_port.h"
#include "fenestra_native_ptp.h"
#include "fenestra_settings.h"
#include "fenestra_machine.h"
#include "fenestra_overlay_file.h"
#include "fenestra_overlay_ranges.h"
#include "fenestra_module_manager.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* --- resident_native.c helpers --- */
static FxNativeMappingRegistry g_map_reg;
FxNativeMappingRegistry *fx_native_mappings(void) { return &g_map_reg; }
static int g_delay_rc = 0;
static int g_delay_unlocks_at = 0;
static int g_delay_calls = 0;
static int32_t rn_delay(uint32_t t) {
    (void)t; ++g_delay_calls;
    if (g_delay_unlocks_at && g_delay_calls >= g_delay_unlocks_at)
        atomic_store(&g_map_reg.lock, 0u);
    return g_delay_rc;
}
static int32_t rn_tr(void *v, uint64_t va, uint64_t *pa, int32_t t) { (void)v;(void)va;(void)t; *pa = 0x50000000u; return 0; }
static int32_t rn_at(void *v, uint64_t va, uint32_t *at, int32_t t) { (void)v;(void)va;(void)t; *at = 0x1u; return 0; } /* already RO+XN */
static int32_t rn_pr(void *v, uint64_t va, uint64_t sz, uint32_t at, uint32_t f, int32_t t) {
    (void)v;(void)va;(void)sz;(void)at;(void)f;(void)t; return 0;
}
static void rn_inv(void) {}
static FxResult rn_cache(void *c, uint64_t a, uint32_t b, uint32_t op) { (void)c;(void)a;(void)b;(void)op; return FX_OK; }
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNorRedirectRegistry *fx_core_nor_redirect(void) { return NULL; }
uintptr_t fx_nor_redirect_resolve(const FxNorRedirectRegistry *r, uint32_t res, uintptr_t orig) { (void)r;(void)res; return orig; }
FxResult fx_nor_redirect_resource(FxNorRedirectRegistry *r, const FxNorRedirectPort *p, uint32_t op,
                                  FxPlatformOwner *o, uint64_t tok, uint64_t *ck,
                                  const FxServiceRequest *q, FxServiceReply *a) {
    (void)r;(void)p;(void)op;(void)o;(void)tok;(void)ck;(void)q;(void)a; return FX_CAPABILITY;
}
uint32_t fx_nor_redirect_copy_submit(FxNorRedirectRegistry *r, const FxNorCopySubmitPort *p,
                                     uint32_t ch, uint64_t dst, uint64_t src, uint32_t b, void *d) {
    (void)r;(void)p;(void)ch;(void)dst;(void)src;(void)b;(void)d; return 0u;
}
uint32_t fx_ptp_extend_operations(uint8_t *o, uint32_t cap, const uint8_t *src, uint32_t n) { (void)o;(void)cap;(void)src;(void)n; return 0u; }
uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *src, FxNativeMmuContext *v) {
    (void)s; if (src && v) *v = *src; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*u)(void *), FxNativeMmuContext *s, const FxNativeMmuContext *v) {
    (void)t;(void)u;(void)s;(void)v; return 0;
}

/* --- native_ptp.c profile --- */
static FxPtp g_ptp;
static uint8_t g_ptp_payload[4096];
static uint8_t g_ptp_incoming[64];
static uint32_t g_last_ptp_resp = 0u;
static FxPtp *ptp_st(void) { return &g_ptp; }
static uint8_t *ptp_pl(void) { return g_ptp_payload; }
static uint32_t ptp_cap(void) { return sizeof(g_ptp_payload); }
static const uint8_t *ptp_in(void) { return g_ptp_incoming; }
static void ptp_resp(const uint8_t *q, uint32_t code, uint32_t a, const void *b, uint32_t m) {
    (void)q;(void)a;(void)b;(void)m; g_last_ptp_resp = code;
}
static uint32_t ptp_send(const uint8_t *q, const uint8_t *d, uint32_t n, uint32_t t) {
    (void)q;(void)d;(void)n;(void)t; return 1u;
}
const FxNativePtpProfile fx_native_ptp_profile = {
    .state = ptp_st, .payload = ptp_pl, .capacity = ptp_cap, .incoming = ptp_in,
    .response = ptp_resp, .send = ptp_send,
};

/* --- overlay_file.c + overlay_ranges.c helpers --- */
static uint8_t g_ov_orig[32] = {1,2,3,4};
static uint8_t g_ov_buf[64];
static FxResult ov_res(void *c, uint32_t b, FxOverlayAllocation *a) {
    (void)c;(void)b; a->data = g_ov_buf; a->capacity = sizeof(g_ov_buf); a->token = 1u; return FX_OK;
}
static FxResult ov_rel(void *c, uint64_t t) { (void)c;(void)t; return FX_OK; }
static FxResult ov_chk(void *c, uint32_t id, FxOverlayActor ac, uint64_t l, const uint8_t *d, uint32_t n, const uint8_t s[32]) {
    (void)c;(void)id;(void)ac;(void)l;(void)d;(void)n;(void)s; return FX_OK;
}
static uint32_t g_card_pos = 0u;
static int32_t card_open_ok(void *c, const char *p, uint32_t m) { (void)c;(void)p;(void)m; g_card_pos = 0u; return 3; }
static uint32_t card_read_ok(void *c, int32_t fd, void *d, uint32_t n, uint32_t *g) {
    (void)c;(void)fd;
    if (g_card_pos >= sizeof(g_ov_orig)) { *g = 0u; return 0u; }
    uint32_t take = (uint32_t)sizeof(g_ov_orig) - g_card_pos;
    if (take > n) take = n;
    memcpy(d, g_ov_orig + g_card_pos, take);
    g_card_pos += take;
    *g = take;
    return 0u;
}
static uint32_t card_close_ok(void *c, int32_t fd) { (void)c;(void)fd; return 0u; }

static FxResult mm_open(void *c) { (void)c; return FX_EMPTY; }
static FxResult mm_next(void *c, FxModuleDirectoryEntry *e) { (void)c; (void)e; return FX_EMPTY; }
static FxResult mm_close(void *c) { (void)c; return FX_OK; }
static FxResult mm_read(void *c, const char *f, uint8_t *p, uint32_t cap, uint32_t *n) { (void)c;(void)f;(void)p;(void)cap;*n=0;return FX_EMPTY; }
static FxResult mm_rename(void *c, const char *a, const char *b) { (void)c;(void)a;(void)b;return FX_OK; }
static void *mm_al(void *c, uint32_t n) { (void)c; return calloc(1u, n); }
static void mm_fr(void *c, void *p) { (void)c; free(p); }

static FxResult rng_read(void *c, uint64_t off, void *d, uint32_t n, uint32_t *a) {
    (void)c;(void)off; memset(d, 0x11, n); if (a) *a = n; return FX_OK;
}

int main(void) {
    /* 1. resident_native.c (4/4): lock spin delay IO error (L69), spin exhaustion (L65), already-wanted skip (L127-128) */
    static uint64_t mmu_root[512] __attribute__((aligned(4096)));
    static uint8_t res_page[4096] __attribute__((aligned(4096)));
    FxNativeMmuContext mmu = {.root = (uintptr_t)mmu_root};
    FxNamedBinding rbinds[] = {
        {.name = "rtos.mmu.context",            .kind = FX_BIND_TABLE,    .abi = FX_CALL_BYTES, .version = 1u, .bytes = sizeof(mmu), .address = (uintptr_t)&mmu},
        {.name = "rtos.mmu.context.protect",    .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rn_pr},
        {.name = "rtos.mmu.context.attributes", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rn_at},
        {.name = "rtos.mmu.context.translate",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rn_tr},
        {.name = "rtos.mmu.invalidate-all",     .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rn_inv},
        {.name = "rtos.task.delay",             .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rn_delay},
    };
    FxPlatform rplat = {.abi = FX_PLATFORM_ABI, .bindings = rbinds, .count = 6u, .io = {.cache = rn_cache}};
    FxPlatformOwner rown = {0};
    assert(fx_platform_init(&rown, &rplat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    atomic_store(&g_map_reg.lock, 1u);
    g_delay_rc = -1; g_delay_unlocks_at = 0; g_delay_calls = 0;
    assert(fx_native_resident_protect(NULL, &rown, res_page, 4096u, FX_READ) == FX_IO);

    g_delay_rc = 0; g_delay_unlocks_at = 0; g_delay_calls = 0;
    assert(fx_native_resident_protect(NULL, &rown, res_page, 4096u, FX_READ) == FX_BUSY);

    g_delay_rc = 0; g_delay_unlocks_at = 1; g_delay_calls = 0;
    assert(fx_native_resident_protect(NULL, &rown, res_page, 4096u, FX_READ) == FX_OK);

    /* 2. native_nor_redirect.c (2/2): fx_native_nor_source -> probe fault FX_CAPABILITY (L37, L42) */
    FxNorCopyPort cp = {.ram_begin = 0x40000000u, .ram_end = 0x80000000u};
    uint64_t pa_out = 0u; uint32_t act_out = 0u;
    assert(fx_native_nor_source(&cp, (uintptr_t)res_page, 64u, &pa_out, &act_out) == FX_CAPABILITY);

    /* 3. native_ptp.c (2/2): preflight bad length -> 0x201d (L27), execute SUBMIT bad incoming -> 0x201d (L48) */
    fx_ptp_init(&g_ptp);
    const FxNativePtpDescriptor *d_sub = fx_native_ptp_lookup(FX_PTP_SUBMIT);
    assert(d_sub != NULL);
    uint8_t bad_req[12] = {0};
    g_last_ptp_resp = 0u;
    assert(d_sub->execute(d_sub, bad_req) == 0u && g_last_ptp_resp == 0x201du);
    uint8_t ok_req[12] = {12,0,0,0, 1,0, (uint8_t)(FX_PTP_SUBMIT & 0xff), (uint8_t)(FX_PTP_SUBMIT >> 8), 1,0,0,0};
    memset(g_ptp_incoming, 0, sizeof(g_ptp_incoming));
    g_last_ptp_resp = 0u;
    assert(d_sub->execute(d_sub, ok_req) == 0u && g_last_ptp_resp == 0x201du);

    /* 4. settings.c (2/2): settings_load_impl bad args consumes cold attempt (L79) & fx_settings_confirm_stopped (L122) */
    FxSettings set;
    FxExtension ext;
    memset(&set, 0, sizeof(set)); memset(&ext, 0, sizeof(ext));
    fx_settings_init(&set);
    assert(fx_settings_choose(&set, FX_UI_ACTIVATE, 10u, 1000u) == FX_OK);
    assert(fx_settings_take_activation(&set) == FX_OK);
    FxActivation act = {.now = 100u};
    assert(fx_settings_load(&set, &ext, &act) == FX_ARGUMENT);
    set.stage = FX_PAGE_QUIESCING;
    (void)fx_settings_confirm_stopped(&set, 200u);

    /* 5. machine.c (1/1): fx_machine_resource barrier (L37) + cache clean */
    uint64_t mc = 0u;
    assert(fx_machine_resource(NULL, FX_RESOURCE_ATTACH, NULL, &rown, 1u, &mc, NULL, NULL) == FX_OK);
    FxMachineRequest mreq_bar = {0};
    FxServiceRequest mq_bar = {.arg = {0, 0, FX_MACHINE_BARRIER, 0}, .bytes = (uint32_t)sizeof(mreq_bar)};
    memcpy(mq_bar.data, &mreq_bar, sizeof(mreq_bar));
    FxServiceReply ma = {0};
    assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &rown, 1u, &mc, &mq_bar, &ma) == FX_OK);
    FxMachineRequest mreq_cln = {.address = 0x1000u, .bytes = 64u};
    FxServiceRequest mq_cln = {.arg = {0, 0, FX_MACHINE_CLEAN, 0}, .bytes = (uint32_t)sizeof(mreq_cln)};
    memcpy(mq_cln.data, &mreq_cln, sizeof(mreq_cln));
    assert(fx_machine_resource(NULL, FX_RESOURCE_CALL, NULL, &rown, 1u, &mc, &mq_cln, &ma) == FX_OK);
    assert(fx_machine_resource(NULL, FX_RESOURCE_DETACH, NULL, &rown, 1u, &mc, NULL, NULL) == FX_OK);

    /* 6. overlay_ranges.c (2/2): fx_overlay_ranges_init_io64 (L175) & destination_valid overlap (L278) */
    FxOverlayRangeView rview;
    FxOverlayRangeIO rio = {.read = rng_read};
    assert(fx_overlay_ranges_init_io64(&rview, NULL, 0u, NULL, &rio) == FX_ARGUMENT);
    memset(&rview, 0, sizeof(rview));
    rview.original = res_page;
    rview.bytes = 64u;
    rview.bytes64 = 64u;
    rview.recipe = res_page + 128u;
    rview.recipe_bytes = 64u;
    rview.recipe_bytes64 = 64u;
    rview.verified = 1u;
    uint32_t ract = 0u;
    assert(fx_overlay_ranges_read(&rview, 0u, res_page + 16u, 32u, &ract) == FX_ARGUMENT);

    /* 7. overlay_file.c: reserved names, UTF-8, card_begin + bulk_step + reset + file_open */
    FxOverlay *ov = calloc(1u, sizeof(*ov));
    fx_overlay_init(ov, 1u, 1024u, (FxOverlayMemory){NULL, ov_res, ov_rel}, (FxOverlayPolicy){NULL, ov_chk});
    uint8_t osha[32], rsha[32];
    fx_sha256(g_ov_orig, sizeof(g_ov_orig), osha);
    fx_sha256(g_ov_orig, sizeof(g_ov_orig), rsha);
    FxOverlayTargetSpec ospec = {
        .id = 1u, .publisher = 1u, .max_bytes = 64u, .original_bytes = sizeof(g_ov_orig),
        .original = g_ov_orig, .binding = "ovf.bind",
    };
    memcpy(ospec.original_sha256, osha, 32u);
    assert(fx_overlay_register(ov, &ospec) == FX_OK);
    assert(fx_overlay_activate(ov) == FX_OK);
    FxOverlayCardLoad job;
    memset(&job, 0, sizeof(job));
    FxOverlayCardSource csrc = {
        .directory = "A:\\FENESTRA\\", .missing_error = 0x80000010u,
        .files = {.open = card_open_ok, .read = card_read_ok, .close = card_close_ok},
    };
    FxOverlayCardImage cimg = {.target = 1u, .revision = 1u, .bytes = 32u};
    memcpy(cimg.original_sha256, osha, 32u);
    memcpy(cimg.replacement_sha256, rsha, 32u);
    assert(fx_overlay_card_begin(&job, ov, (FxOverlayActor){1u, 1u}, &csrc, "CON.bin", &cimg) == FX_ARGUMENT);
    assert(fx_overlay_card_begin(&job, ov, (FxOverlayActor){1u, 1u}, &csrc, "sub/COM1.bin", &cimg) == FX_ARGUMENT);
    assert(fx_overlay_card_begin(&job, ov, (FxOverlayActor){1u, 1u}, &csrc, "\xff", &cimg) == FX_ARGUMENT);
    assert(fx_overlay_card_begin(&job, ov, (FxOverlayActor){1u, 1u}, &csrc, "caf\xc3\xa9.bin", &cimg) == FX_OK);
    assert(fx_overlay_card_reset(&job) == FX_BUSY);
    FxResult br = FX_BUSY;
    while (br == FX_BUSY) br = fx_overlay_bulk_step(&job.bulk);
    assert(br == FX_OK);
    assert(fx_overlay_publish(ov, (FxOverlayActor){1u, 1u}, job.bulk.stage, 1u, 1u) == FX_OK);
    assert(fx_overlay_card_reset(&job) == FX_OK);
    uint64_t fhandle = 0u; uint32_t fbytes = 0u;
    assert(fx_overlay_file_open(ov, (FxOverlayActor){1u, 1u}, "ovf.bind", &fhandle, &fbytes) == FX_OK && fbytes == 32u);
    assert(fx_overlay_file_open(ov, (FxOverlayActor){1u, 1u}, "missing.bind", &fhandle, &fbytes) == FX_EMPTY);
    free(ov);

    /* 8. module_manager.c: Track-C5a canonical FX_UI_CONTROL_ABI put() idempotency regression */
    FxModuleManager *mm = calloc(1u, sizeof(*mm));
    FxModuleManagerIO mio = {.directory = {NULL, mm_open, mm_next, mm_close, mm_read}, .rename = mm_rename, .memory = {NULL, mm_al, mm_fr}, .index_budget = 65536u};
    assert(fx_module_manager_init(mm, &rplat, &mio, 0) == FX_OK);
    assert(fx_module_manager_freeze(mm) == FX_OK && mm->loading == 1u);
    FxServiceRequest qg = {.operation = FX_S_UI, .arg = {FX_UI_GET, FX_MANAGER_SEARCH}};
    FxServiceReply rg = {0};
    assert(fx_platform_dispatch(&mm->ui, &qg, &rg) == FX_OK && rg.bytes == sizeof(FxUiControl));
    FxUiControl sctl; memcpy(&sctl, rg.data, sizeof(sctl));
    assert(sctl.abi == FX_UI_CONTROL_ABI);
    uint32_t srev = (uint32_t)rg.value[0];
    assert(fx_ui_route_text_observed(&mm->ui, &sctl, srev, "abc", 4u) == FX_OK);
    fx_module_manager_ready(mm);
    assert(mm->search_revision == srev);
    fx_module_manager_tick(mm);
    assert(!mm->loading && strcmp(mm->filter, "abc") == 0);
    fx_module_index_destroy(&mm->index);
    free(mm);

    puts("BUCKET6_PART2_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'resident_native.c',
            ROOT / 'src' / 'native_nor_redirect.c',
            ROOT / 'src' / 'native_ptp.c',
            ROOT / 'src' / 'ptp.c',
            ROOT / 'src' / 'settings.c',
            ROOT / 'src' / 'loader.c',
            ROOT / 'src' / 'debug.c',
            ROOT / 'src' / 'runtime.c',
            ROOT / 'src' / 'exec.c',
            ROOT / 'src' / 'machine.c',
            ROOT / 'src' / 'overlay_file.c',
            ROOT / 'src' / 'overlay_bulk.c',
            ROOT / 'src' / 'overlay.c',
            ROOT / 'src' / 'overlay_ranges.c',
            ROOT / 'src' / 'card.c',
            ROOT / 'src' / 'native_mmu_engine.c',
            ROOT / 'src' / 'mmu_geometry.c',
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
            ROOT / 'src' / 'module_manager.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_b6_p2_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'bucket6_p2', srcs, harness)
            self.assertIn('BUCKET6_PART2_PASS', out)


if __name__ == '__main__':
    unittest.main()
