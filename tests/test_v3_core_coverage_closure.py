"""Core v3 & Shared port_common Host -O2 Coverage Closure Suite (GCC ASan+UBSan).

Exercises previously 0%-covered Core translation units and remaining port_common
host paths with real contract assertions (zero source slicing, zero mocks of the
code under test):
  1. overlay_service.c, text.c, native_title.c, native_visibility.c, native_text.c,
     worker_wait.c, settings.c
  2. capacity.c, accounting.c, native_modules.c
  3. port_ptp_shell.c, port_address_space.c, port_module_stage.c (pushing shared
     port_common host -O2 strict line coverage >= 96%)
"""
from __future__ import annotations

import os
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

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT', str(Path(__file__).resolve().parents[1]))).resolve()
COMMON = ROOT / 'src' / 'platform' / 'common'
TMP_ROOT = default_tmp_root()


def _build_and_run(
    td: Path,
    name: str,
    srcs: list[Path],
    harness: str,
    extra_inc: list[Path] | None = None,
    extra_cflags: list[str] | None = None,
) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    inc_flags: list[str] = []
    for inc in (extra_inc or []):
        inc_flags.extend(['-I', to_runner_path(inc)])
    inc_flags.extend([
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        '-I', to_runner_path(ROOT / 'tests' / 'framework'),
    ])
    cmd = [
        'gcc', '-std=c11', '-O1', '-g',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
        '-Wall', '-Wextra', '-Werror',
        *(extra_cflags or []),
        *inc_flags,
        to_runner_path(c_path),
        *(to_runner_path(s) for s in srcs),
        '-pthread', '-o', to_runner_path(exe_path),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=180)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_path)], capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class V3CoreCoverageClosureTests(unittest.TestCase):
    def test_01_overlay_service_text_title_visibility_native_text_worker_wait_settings(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_extension_services.h"
#include "fenestra_text.h"
#include "fenestra_native_title.h"
#include "fenestra_native_visibility.h"
#include "fenestra_native_text.h"
#include "fenestra_worker_wait.h"
#include "fenestra_settings.h"
#include "fenestra_sha256.h"
#include "fx_fault_fuzzer.h"

int fx_native_ram_contains(const void *p, uint32_t bytes, uint32_t align) {
    (void)bytes;
    return p != NULL && (align <= 1u || (((uintptr_t)p) & (align - 1u)) == 0u);
}
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }

/* --- 1. Overlay service allocator --- */
static FxFaultHeap g_ov_heap;
static FxResult ov_alloc(void *c, uint32_t b, FxOverlayAllocation *out) {
    (void)c;
    void *p = fx_fault_heap_alloc(&g_ov_heap, b);
    if (!p) return FX_BUDGET;
    out->data = p; out->capacity = b; out->token = (uint64_t)(uintptr_t)p;
    return FX_OK;
}
static FxResult ov_rel(void *c, uint64_t tok) {
    (void)c; fx_fault_heap_free(&g_ov_heap, (void *)(uintptr_t)tok); return FX_OK;
}
static FxResult ov_chk(void *c, uint32_t id, FxOverlayActor ac, uint64_t l,
                       const uint8_t *d, uint32_t n, const uint8_t s[32]) {
    (void)c; (void)id; (void)ac; (void)l; (void)d; (void)n; (void)s; return FX_OK;
}
static void test_overlay_service(void) {
    fx_fault_heap_reset(&g_ov_heap, 0u, 0u);
    FxOverlay *ov = calloc(1u, sizeof(*ov));
    assert(ov != NULL);
    FxOverlayMemory mem = {NULL, ov_alloc, ov_rel};
    fx_overlay_init(ov, 1u, 65536u, mem, (FxOverlayPolicy){NULL, ov_chk});
    uint8_t orig[32], repl[32], osha[32], rsha[32], ssha[32];
    memset(orig, 0x11, sizeof(orig)); memset(repl, 0x22, sizeof(repl));
    fx_sha256(orig, sizeof(orig), osha); fx_sha256(repl, sizeof(repl), rsha);
    memset(ssha, 0x33, sizeof(ssha));
    FxOverlayTargetSpec spec = {
        .id = 7u, .publisher = 10u, .max_bytes = 256u, .original_bytes = 32u, .original = orig, .binding = "cfg.bin",
    };
    memcpy(spec.original_sha256, osha, 32u); memcpy(spec.schema_sha256, ssha, 32u);
    assert(fx_overlay_register(ov, &spec) == FX_OK);
    assert(fx_overlay_activate(ov) == FX_OK);

    FxOverlayService svc = {.store = ov, .actor = {10u, 1u}};
    FxServiceRequest q = {0}; FxServiceReply a = {0};
    assert(fx_overlay_service_call(NULL, &q, &a) == FX_ARGUMENT);
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_CAPABILITY);
    q.operation = FX_S_SUBSTITUTION; q.generation = 99u;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_STALE);
    q.generation = 1u; q.bytes = FX_SERVICE_BYTES + 1u;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_BOUNDS);
    q.bytes = 0u; q.arg[0] = 99u;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_CAPABILITY);

    q.arg[0] = FX_SUBST_QUERY;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK && a.value[0] == FX_OVERLAY_ABI);
    q.arg[0] = FX_SUBST_STATUS; q.arg[1] = 7u;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK && a.value[0] == 1u);
    q.arg[1] = 999u;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_CAPABILITY);

    /* BEGIN bad schema -> FX_INTEGRITY, then valid BEGIN -> FEED -> SEAL -> PUBLISH -> RESTORE -> ABORT */
    q.arg[0] = FX_SUBST_BEGIN; q.arg[1] = 7u; q.arg[2] = 1u; q.arg[3] = 32u; q.bytes = 96u;
    memcpy(q.data, osha, 32u); memcpy(q.data + 32u, rsha, 32u); memset(q.data + 64u, 0, 32u);
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_INTEGRITY);
    memcpy(q.data + 64u, ssha, 32u);
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK);
    uint64_t sid = a.value[0];

    memset(&q, 0, sizeof(q)); q.operation = FX_S_SUBSTITUTION; q.generation = 1u;
    q.arg[0] = FX_SUBST_FEED; q.arg[1] = sid; q.arg[2] = 0u; q.bytes = 32u;
    memcpy(q.data, repl, 32u);
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK);

    memset(&q, 0, sizeof(q)); q.operation = FX_S_SUBSTITUTION; q.generation = 1u;
    q.arg[0] = FX_SUBST_SEAL; q.arg[1] = sid;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK);

    q.arg[0] = FX_SUBST_PUBLISH; q.arg[1] = sid; q.arg[2] = 1u; q.arg[3] = 1u;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK);

    q.arg[0] = FX_SUBST_STATUS; q.arg[1] = 7u; q.arg[2] = 0u; q.arg[3] = 0u;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK && a.value[1] == sid);

    q.arg[0] = FX_SUBST_RESTORE; q.arg[1] = 7u; q.arg[2] = 2u; q.arg[3] = 1u;
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK);

    /* BEGIN + ABORT */
    memset(&q, 0, sizeof(q)); q.operation = FX_S_SUBSTITUTION; q.generation = 1u;
    q.arg[0] = FX_SUBST_BEGIN; q.arg[1] = 7u; q.arg[2] = 3u; q.arg[3] = 32u; q.bytes = 96u;
    memcpy(q.data, osha, 32u); memcpy(q.data + 32u, rsha, 32u); memcpy(q.data + 64u, ssha, 32u);
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK);
    memset(&q, 0, sizeof(q)); q.operation = FX_S_SUBSTITUTION; q.generation = 1u;
    q.arg[0] = FX_SUBST_ABORT; q.arg[1] = a.value[0];
    assert(fx_overlay_service_call(&svc, &q, &a) == FX_OK);

    assert(fx_overlay_service_stop(NULL, 0u) == FX_ARGUMENT);
    assert(fx_overlay_service_stop(&svc, 0u) == FX_OK);
    assert(fx_overlay_service_stop(&svc, 1u) == FX_OK);
    free(ov);
    fx_fault_assert_no_leaks(&g_ov_heap, "ov_service");
}

/* --- 2. src/text.c --- */
static FxFaultIo g_txt_io;
static int g_txt_corrupt_read = 0, g_txt_over_write = 0;
static int32_t txt_open(void *c, const char *p, uint32_t m) {
    (void)c; int wr = (m == FX_TEXT_CREATE);
    return fx_fault_vfs_open(&g_txt_io, p, wr, wr);
}
static uint32_t txt_write(void *c, int32_t fd, const void *d, uint32_t n, uint32_t *done) {
    (void)c;
    if (g_txt_over_write) { *done = n + 1u; return 0u; }
    return fx_fault_vfs_write(&g_txt_io, fd, d, n, done) == 0 ? 0u : 5u;
}
static uint32_t txt_read(void *c, int32_t fd, void *d, uint32_t n, uint32_t *done) {
    (void)c;
    uint32_t r = fx_fault_vfs_read(&g_txt_io, fd, d, n, done) == 0 ? 0u : 5u;
    if (!r && g_txt_corrupt_read && *done > 0u) ((uint8_t *)d)[0] ^= 0xFFu;
    return r;
}
static uint32_t txt_close(void *c, int32_t fd) { (void)c; return fx_fault_vfs_close(&g_txt_io, fd) == 0 ? 0u : 5u; }

static void test_text_writer(void) {
    FxTextFiles tf = {NULL, txt_open, txt_write, txt_read, txt_close};
    FxTextReport rep = {0};
    assert(fx_text_write(NULL, NULL) == FX_ARGUMENT);
    assert(fx_text_write(NULL, &rep) == FX_ARGUMENT);

    fx_fault_io_init(&g_txt_io);
    fx_fault_vfs_put_dir(&g_txt_io, "A:", 0x10u);
    assert(fx_text_write(&tf, &rep) == FX_OK && rep.state == FX_TEXT_SAVED);
    uint32_t ops = atomic_load(&g_txt_io.op_count);
    for (uint32_t k = 1u; k <= ops; ++k) {
        fx_fault_io_init(&g_txt_io); fx_fault_vfs_put_dir(&g_txt_io, "A:", 0x10u);
        fx_fault_io_arm(&g_txt_io, k, FX_FIO_ALL_HARD, 0u);
        assert(fx_text_write(&tf, &rep) == FX_IO && rep.state == FX_TEXT_FAILED);
        fx_fault_assert_no_handle_leaks(&g_txt_io, "text_io_k");
    }
    fx_fault_io_init(&g_txt_io); fx_fault_vfs_put_dir(&g_txt_io, "A:", 0x10u);
    g_txt_corrupt_read = 1;
    assert(fx_text_write(&tf, &rep) == FX_INTEGRITY);
    g_txt_corrupt_read = 0;

    fx_fault_io_init(&g_txt_io); fx_fault_vfs_put_dir(&g_txt_io, "A:", 0x10u);
    g_txt_over_write = 1;
    assert(fx_text_write(&tf, &rep) == FX_IO);
    g_txt_over_write = 0;
}

/* --- 3. src/native_title.c, src/native_visibility.c, src/native_text.c --- */
static FxNativePage *g_ui_cur = NULL;
static _Alignas(16) uint8_t g_ui_surface[256], g_ui_rows_obj[256], g_ui_row[256], g_ui_child[256], g_ui_title[256];
static int g_row_draw_called = 0, g_active_val = -1, g_reflow_steps = 0, g_title_dirty = 0;
static void *ui_cur_page(void) { return g_ui_cur; }
static uint32_t ui_row_draw(void *r, void *p) { (void)r; (void)p; ++g_row_draw_called; return 7u; }
static void *ui_lookup_row(uint32_t id, void *p) { (void)p; return id == 0x8000u ? g_ui_row : NULL; }
static void *ui_lookup_child(void *r, uint32_t id) { (void)r; return id == 99u ? NULL : g_ui_child; }
static void ui_set_active(void *o, uint32_t v) { (void)o; g_active_val = (int)v; }
static void ui_set_disabled(void *o, uint32_t v) { (void)o; (void)v; }
static void ui_set_text(void *o, uint32_t v, uint32_t src) { (void)o; (void)v; (void)src; }
static void ui_set_align(void *o, uint32_t a) { (void)o; (void)a; }
static uint32_t ui_rel_text(void *o) { (void)o; return 0u; }
static void ui_mark_dirty(void *o, uint32_t f) { (void)o; (void)f; ++g_title_dirty; }
static void ui_title_dtor(void *o) { (void)o; }
static void ui_modal_dtor(void *o) { (void)o; }
static void *ui_title_lookup(uint32_t id, void *s) { (void)s; return id ? g_ui_title : NULL; }
static uint32_t ui_measure(void *o, int16_t d[2]) { (void)o; d[0] = 60; d[1] = 20; return 1u; }
static void ui_bounds(void *o, int16_t b[4]) { (void)o; b[0] = 0; b[1] = 0; b[2] = 300; b[3] = 40; }
static uint32_t ui_count_rows(void *p, uint32_t k) { (void)p; (void)k; return 2u; }
static void ui_highlight(void *p, uint32_t i, uint32_t f) { (void)p; (void)i; (void)f; ++g_reflow_steps; }
static void ui_reset_chk(void *p, uint32_t r, uint32_t f) { (void)p; (void)r; (void)f; ++g_reflow_steps; }
static void ui_void_pg(void *p) { (void)p; ++g_reflow_steps; }

static void test_native_title_visibility_text(void) {
    _Alignas(16) uint32_t hdr[64] = {0};
    hdr[0x44u / 4u] = 555u; /* resource */
    hdr[0x7cu / 4u] = 777u; /* title id */
    FxNativeRow rows[2];
    memset(rows, 0, sizeof(rows));
    rows[0].word[6] = 0x8000u; rows[1].word[6] = 0x8001u;
    FxNativeDescriptor desc = {.flags = 0u, .header = (uintptr_t)hdr, .rows = (uintptr_t)rows, .count = 2u};
    FxNativePage page;
    memset(&page, 0, sizeof(page));
    page.surface = (uintptr_t)g_ui_surface;
    page.content = (uintptr_t)g_ui_rows_obj;
    page.descriptor = (uintptr_t)&desc;
    page.selected = 0u;
    g_ui_cur = &page;

    /* Title normal & modal */
    FxNativeTitleProfile tp = {
        .current_page = (uintptr_t)ui_cur_page, .lookup = (uintptr_t)ui_title_lookup,
        .release_text = (uintptr_t)ui_rel_text, .mark_dirty = (uintptr_t)ui_mark_dirty,
        .destructor = (uintptr_t)ui_title_dtor, .modal_destructor = (uintptr_t)ui_modal_dtor, .modal_id = 888u,
    };
    memset(g_ui_title, 0, sizeof(g_ui_title));
    uint32_t *tw = (uint32_t *)(void *)g_ui_title;
    tw[0] = 777u; tw[2] = 555u; tw[3] = 2u;
    uintptr_t dtor = (uintptr_t)ui_title_dtor;
    memcpy(g_ui_title + 0x58u, &dtor, sizeof(dtor));
    assert(fx_native_title_prepare(&tp, &page) == FX_OK && g_title_dirty == 1);
    desc.flags = UINT32_C(0x80000008); /* modal */
    tw[0] = 888u; dtor = (uintptr_t)ui_modal_dtor; memcpy(g_ui_title + 0x58u, &dtor, sizeof(dtor));
    assert(fx_native_title_prepare(&tp, &page) == FX_OK && g_title_dirty == 2);
    desc.flags = 0u;

    /* Visibility & row draw guard & reflow */
    memset(g_ui_row, 0, sizeof(g_ui_row));
    uintptr_t rdraw = (uintptr_t)ui_row_draw;
    memcpy(g_ui_row + 0x48u, &rdraw, sizeof(rdraw));
    assert(fx_native_row_draw_guard(NULL, NULL, NULL) == 0u);
    assert(fx_native_row_draw_guard(g_ui_row, NULL, NULL) == 1u);
    g_ui_row[0x28u] = 1u;
    assert(fx_native_row_draw_guard(g_ui_row, NULL, NULL) == 7u && g_row_draw_called == 1);

    FxNativeVisibilityProfile vp = {
        .current_page = (uintptr_t)ui_cur_page, .row_lookup = (uintptr_t)ui_lookup_row,
        .set_active = (uintptr_t)ui_set_active, .row_draw = (uintptr_t)ui_row_draw,
        .child_lookup = (uintptr_t)ui_lookup_child, .row_bytes = 0xc0u, .arrow_child = 1u, .value_child = 2u,
    };
    assert(fx_native_row_visibility(&vp, &page, 0x8000u, 1) == FX_OK && g_active_val == 1);
    assert(fx_native_row_arrow(&vp, &page, 0x8000u, 1) == FX_OK);
    assert(fx_native_row_value_visibility(&vp, &page, 0x8000u, 0) == FX_OK);
    vp.arrow_child = 99u;
    assert(fx_native_row_arrow(&vp, &page, 0x8000u, 0) == FX_OK);
    assert(fx_native_row_arrow(&vp, &page, 0x8000u, 1) == FX_STATE);

    FxNativeLayoutProfile lp = {
        .current_page = (uintptr_t)ui_cur_page, .count_rows = (uintptr_t)ui_count_rows,
        .highlight = (uintptr_t)ui_highlight, .reset_check = (uintptr_t)ui_reset_chk,
        .repair_selection = (uintptr_t)ui_void_pg, .place_rows = (uintptr_t)ui_void_pg,
        .resize_canvas = (uintptr_t)ui_void_pg, .scrollbar = (uintptr_t)ui_void_pg,
        .prepare_viewport = (uintptr_t)ui_void_pg,
    };
    assert(fx_native_row_reflow(&lp, &page) == FX_OK && g_reflow_steps >= 9);

    /* Native text prepare with pair fitting */
    FxNativeUi *nui = calloc(1u, sizeof(*nui));
    assert(nui != NULL);
    nui->row_base = 0x8000u; nui->text_base = 4000u;
    nui->labels[0][0] = 'L'; nui->labels[0][1] = 'b'; nui->labels[0][2] = 'l';
    nui->values[0][0] = 'V'; nui->values[0][1] = 'a'; nui->values[0][2] = 'l';
    uint32_t lbl_id = nui->text_base + FX_NATIVE_UI_ROW_LABELS;
    uint32_t *rw = (uint32_t *)(void *)g_ui_row;
    rw[2] = lbl_id; rw[3] = 2u;
    FxNativeTextProfile ntp = {
        .current_page = (uintptr_t)ui_cur_page, .row_lookup = (uintptr_t)ui_lookup_row,
        .value_lookup = (uintptr_t)ui_lookup_child, .set_disabled = (uintptr_t)ui_set_disabled,
        .set_text = (uintptr_t)ui_set_text, .release_text = (uintptr_t)ui_rel_text,
        .row_draw = (uintptr_t)ui_row_draw, .value_child = 2u, .row_bytes = 0xc0u, .value_bytes = 0x80u,
        .set_alignment = (uintptr_t)ui_set_align, .measure = (uintptr_t)ui_measure, .bounds = (uintptr_t)ui_bounds,
    };
    assert(fx_native_text_prepare(&ntp, &page, 0x8000u, lbl_id, 5000u, 1, nui) == FX_OK);
    free(nui);
}

/* --- 4. src/worker_wait.c --- */
static int g_ww_irq = 0, g_ww_wait_rc = -50, g_ww_create_rc = 7;
static int32_t ww_create(const uint32_t *cfg) { (void)cfg; return g_ww_create_rc; }
static int32_t ww_set(int32_t id, uint32_t b) { (void)id; (void)b; return 0; }
static int32_t ww_set_irq(int32_t id, uint32_t b) { (void)id; (void)b; return 0; }
static int32_t ww_clear(int32_t id, uint32_t m) { (void)id; (void)m; return 0; }
static int32_t ww_wait(int32_t id, uint32_t p, uint32_t m, uint32_t *out, int32_t t) {
    (void)id; (void)p; (void)m; (void)t; *out = 1u; return g_ww_wait_rc;
}
static int32_t ww_is_irq(void) { return g_ww_irq; }

static void test_worker_wait(void) {
    FxNamedBinding binds[6] = {
        {.name = "rtos.event.create",     .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ww_create},
        {.name = "rtos.event.set",        .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ww_set},
        {.name = "rtos.event.set-irq",    .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ww_set_irq},
        {.name = "rtos.event.clear-keep", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ww_clear},
        {.name = "rtos.event.wait",       .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ww_wait},
        {.name = "rtos.context.is-irq",   .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ww_is_irq},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 6u};
    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    FxWorkerWait ww = {0};
    assert(fx_worker_wait_init(&ww, &plat, 20u) == FX_OK);
    assert(fx_worker_wait_init(&ww, &plat, 20u) == FX_BUSY);
    assert(fx_worker_wait_bind(&own, &ww) == FX_OK);
    assert(fx_worker_wait_bind(&own, &ww) == FX_BUSY);

    uint64_t ck = 0u;
    assert(fx_schedule_resource(FX_RESOURCE_ATTACH, &own, &ck, NULL, NULL) == FX_OK);
    FxServiceRequest q = {0}; FxServiceReply a = {0};
    q.arg[2] = FX_SCHEDULE_QUERY;
    assert(fx_schedule_resource(FX_RESOURCE_CALL, &own, &ck, &q, &a) == FX_OK);
    uint64_t tkt = a.value[0];

    FxScheduleWait sw = {.observed = tkt, .timeout_ticks = 30u};
    q.arg[2] = FX_SCHEDULE_WAIT; q.bytes = sizeof(sw); memcpy(q.data, &sw, sizeof(sw));
    assert(fx_schedule_resource(FX_RESOURCE_CALL, &own, &ck, &q, &a) == FX_OK);
    assert(fx_schedule_resource(FX_RESOURCE_CALL, &own, &ck, &q, &a) == FX_BUSY);

    /* Quantum slice timeout then final timeout */
    FxServiceOwner so = {0};
    assert(fx_worker_wait_continue(&ww, 10u, &a, &so) == FX_EMPTY);
    assert(fx_worker_wait_continue(&ww, 20u, &a, &so) == FX_OK && a.value[2] == 1u);

    /* Signal in task & IRQ context */
    g_ww_irq = 0; fx_worker_wait_signal(&ww);
    g_ww_irq = 1; fx_worker_wait_signal(&ww);
    assert(fx_worker_wait_ticket(&ww) == tkt + 2u);

    assert(fx_schedule_resource(FX_RESOURCE_PANIC, &own, &ck, NULL, NULL) == FX_OK);
    assert(fx_schedule_resource(FX_RESOURCE_DETACH, &own, &ck, NULL, NULL) == FX_OK);
}

/* --- 5. src/settings.c --- */
static void test_settings_fsm(void) {
    FxSettings st;
    fx_settings_init(&st);
    FxSettingsView v;
    fx_settings_view(&st, &v);
    assert(v.activate_enabled == 1 && v.deactivate_enabled == 0);
    assert(fx_settings_choose(&st, FX_UI_ACTIVATE, 10u, 100u) == FX_OK);
    assert(fx_settings_choose(&st, FX_UI_DEACTIVATE, 10u, 100u) == FX_OK);
    fx_settings_view(&st, &v); assert(v.reboot_required == 1);

    fx_settings_init(&st);
    assert(fx_settings_choose(&st, FX_UI_ACTIVATE, 10u, 100u) == FX_OK);
    assert(fx_settings_take_activation(&st) == FX_OK);
    assert(fx_settings_storage_failed(&st, FX_IO, 1) == FX_IO);
    fx_settings_view(&st, &v); assert(st.stage == FX_PAGE_DISABLED && v.reboot_required == 1);

    fx_settings_init(&st);
    assert(fx_settings_choose(&st, FX_UI_ACTIVATE, 10u, 100u) == FX_OK);
    assert(fx_settings_take_activation(&st) == FX_OK);
    assert(fx_settings_storage_failed(&st, FX_CLOSE, 0) == FX_CLOSE);
    assert(st.stage == FX_PAGE_PANIC);
    assert(fx_settings_tick(&st, 20u) == FX_OK);
}

int main(void) {
    test_overlay_service();
    test_text_writer();
    test_native_title_visibility_text();
    test_worker_wait();
    test_settings_fsm();
    printf("COV_CORE_01_PASS\n");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/overlay_service.c',
            ROOT / 'src/overlay.c',
            ROOT / 'src/overlay_ranges.c',
            ROOT / 'src/text.c',
            ROOT / 'src/native_title.c',
            ROOT / 'src/native_visibility.c',
            ROOT / 'src/native_text.c',
            ROOT / 'src/text_fit.c',
            ROOT / 'src/worker_wait.c',
            ROOT / 'src/settings.c',
            ROOT / 'src/loader.c',
            ROOT / 'src/module.c',
            ROOT / 'src/runtime.c',
            ROOT / 'src/debug.c',
            ROOT / 'src/exec.c',
            ROOT / 'src/card.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_cov01_', dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td), 'cov_core_01', srcs, harness,
                extra_cflags=['-DFX_PORT_DDR_MIN=0x1000ULL', '-DFX_PORT_DDR_MAX=0x7fffffffffffULL'],
            )
            self.assertIn('COV_CORE_01_PASS', out)

    def test_02_capacity_accounting_native_modules_full_lifecycle(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_capacity.h"
#include "fenestra_accounting.h"
#include "fenestra_accounting_service.h"
#include "fenestra_shared_accounts.h"
#include "fenestra_native_modules.h"
#include "fenestra_native_title.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_sha256.h"
#include "fx_fault_fuzzer.h"

void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
uint32_t fx_native_module_loaded(const char *id) { (void)id; return 0u; }
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return NULL; }
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; (void)out; return FX_CAPABILITY;
}

static FxFaultHeap g_heap;
static FxFaultIo g_io;
static int g_woke = 0;
static void wake_cb(void *c) { (void)c; ++g_woke; }
static void *idx_alloc(void *c, uint32_t b) { (void)c; return fx_fault_heap_alloc(&g_heap, b); }
static void idx_free(void *c, void *p) { (void)c; fx_fault_heap_free(&g_heap, p); }
static void *raw_alloc(uint32_t b) { return fx_fault_heap_alloc(&g_heap, b); }
static void raw_free(void *p) { fx_fault_heap_free(&g_heap, p); }

static uint32_t nm_dir_open(const char *p, int32_t *fd) {
    int32_t h = fx_fault_vfs_dir_open(&g_io, p);
    *fd = h; return h >= 0 ? 0u : (h == -2 ? UINT32_C(0x80000010) : 5u);
}
static uint32_t nm_dir_next(int32_t fd, void *ent) {
    char name[128] = {0}; uint32_t sz = 0u; uint8_t attr = 0u;
    int rc = fx_fault_vfs_dir_next(&g_io, fd, name, &sz, &attr);
    if (rc == 1) return UINT32_C(0x80000030);
    if (rc != 0) return 5u;
    uint8_t *e = ent; memset(e, 0, 0x220u);
    for (size_t i = 0u; name[i] && i < 120u; ++i) e[14u + i * 2u] = (uint8_t)name[i];
    e[0x20e] = attr; memcpy(e + 0x218, &sz, 4u);
    return 0u;
}
static uint32_t nm_dir_close(int32_t fd) { return fx_fault_vfs_dir_close(&g_io, fd) == 0 ? 0u : 5u; }
static int32_t nm_open(const char *p, uint32_t fl, uint32_t at) {
    (void)fl; (void)at;
    int32_t fd = fx_fault_vfs_open(&g_io, p, 0, 0);
    return fd == -2 ? (int32_t)UINT32_C(0x80000010) : fd;
}
static uint32_t nm_read(int32_t fd, void *b, uint32_t n, uint32_t *got) {
    return fx_fault_vfs_read(&g_io, fd, b, n, got) == 0 ? 0u : 5u;
}
static uint32_t nm_close(int32_t fd) { return fx_fault_vfs_close(&g_io, fd) == 0 ? 0u : 5u; }
static uint32_t nm_rename(const char *a, const char *b) {
    return fx_fault_vfs_rename(&g_io, a, b) == 0 ? 0u : UINT32_C(0x80000010);
}

static uint32_t build_wlm(uint8_t pkg[184]) {
    memset(pkg, 0, 184u); memcpy(pkg, "FENESTRA", 8u);
    uint32_t ver = 2u, hbytes = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64;
    uint32_t total = 184u, img = 4096u, segs = 1u;
    memcpy(pkg + 8u, &ver, 4u); memcpy(pkg + 12u, &hbytes, 4u);
    memcpy(pkg + 16u, &abi, 4u); memcpy(pkg + 20u, &isa, 4u);
    memcpy(pkg + 88u, &total, 4u); memcpy(pkg + 92u, &img, 4u); memcpy(pkg + 100u, &segs, 4u);
    uint32_t s0[6] = {0u, 152u, 32u, 4096u, FX_READ | FX_EXECUTE, 4096u};
    memcpy(pkg + 128u, s0, 24u); memset(pkg + 152u, 0x90, 32u);
    fx_sha256(pkg + 128u, 56u, pkg + 56u);
    return total;
}

int main(void) {
    fx_fault_heap_reset(&g_heap, 0u, 0u);
    FxIndexMemory mem = {NULL, idx_alloc, idx_free};

    /* 1. FxSharedAccounts + FxAccountState + fx_account_resource full sweep */
    FxSharedAccounts sa = {0};
    assert(fx_shared_accounts_init(&sa, mem, 4096u, 2048u) == FX_OK);
    _Atomic uint32_t tag_ui = 0u, tag_txt = 0u, tag_ld = 0u;
    fx_retained_account(fx_shared_ui_account(&sa), &tag_ui, 512u);
    fx_retained_account(fx_shared_text_account(&sa), &tag_txt, 1024u);
    fx_retained_account(fx_shared_loader_account(&sa), &tag_ld, 256u);

    FxAccountState acct = {0};
    assert(fx_account_init(&acct, 1u, 1u, mem) == FX_OK);
    acct.shared = &sa.state;
    FxAccountRow *row = NULL;
    assert(fx_account_get(&acct, "mod.buf", FX_ACCOUNT_MANAGED, 8192u, &row) == FX_OK && row != NULL);
    assert(fx_account_acquire(row, 100u, 1u, 1u) == FX_OK);
    assert(fx_account_release(row, 100u, 1u, 1u) == FX_OK);

    FxNamedBinding binds[7] = {
        {.name = "rtos.memory.release",        .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)raw_free},
        {.name = "camera.card.directory.open", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nm_dir_open},
        {.name = "camera.card.directory.next", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nm_dir_next},
        {.name = "camera.card.directory.close",.kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nm_dir_close},
        {.name = "camera.card.open",           .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nm_open},
        {.name = "camera.card.read",           .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nm_read},
        {.name = "camera.card.close",          .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nm_close},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 7u};
    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    own.accounting = &acct;
    fx_account_owner_bind(&own);
    FxAllocationObserver bo = fx_account_bus_queues(&own);
    fx_allocation_observe(bo, 64u, FX_ALLOC_REQUESTED);
    fx_allocation_observe(bo, 64u, FX_ALLOC_FREE_PUBLISHED);
    (void)fx_account_task_storage(&own);
    (void)fx_account_hook_storage(&own);

    uint64_t ack = 0u;
    assert(fx_account_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 1u, &ack, NULL, NULL) == FX_OK);
    FxServiceRequest q = {0}; FxServiceReply a = {0};
    q.arg[2] = FX_ACCOUNT_QUERY;
    assert(fx_account_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ack, &q, &a) == FX_OK);
    q.arg[2] = FX_ACCOUNT_ENUM; q.arg[3] = 0u;
    assert(fx_account_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ack, &q, &a) == FX_OK);
    q.arg[2] = FX_ACCOUNT_SHARED_QUERY; q.arg[3] = 0u;
    assert(fx_account_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ack, &q, &a) == FX_OK);
    q.arg[2] = FX_ACCOUNT_SHARED_ENUM; q.arg[3] = 0u;
    assert(fx_account_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &ack, &q, &a) == FX_OK);
    assert(fx_account_resource(NULL, FX_RESOURCE_PANIC, NULL, &own, 1u, &ack, NULL, NULL) == FX_OK);
    assert(fx_account_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &ack, NULL, NULL) == FX_OK);
    assert(fx_account_destroy(&acct) == FX_OK);

    /* 2. FxCapacityRegistry + watch/notify/cancel/enum/file_observer/destroy */
    FxCapacityRegistry cap = {0};
    FxCapacityDomain dom = {0}, dom_card = {0};
    assert(fx_capacity_init(&cap, mem, (FxAllocationObserver){0}) == FX_OK);
    assert(fx_capacity_register(&cap, &dom, "rtos.events", 32u, 0x80000901u) == FX_OK);
    assert(fx_capacity_register(&cap, &dom_card, "camera.card.streams.a", 30u, 0x80000901u) == FX_OK);
    assert(fx_capacity_seed(&dom, 2u, 1u) == FX_OK);
    fx_capacity_publish(&cap);
    FxFileObserver fo = fx_capacity_file_observer(&cap);
    FxCapacityClaim fcl = fx_file_observe_open(fo, 3);
    fx_file_observe_close(fo, &fcl, 0u);
    (void)fx_file_observe_open(fo, -5);
    fx_capacity_failed(&dom, 0x80000901u);

    own.capacity = &cap;
    own.wake_context = NULL;
    atomic_store(&own.wake_callback, (uintptr_t)wake_cb);
    uint64_t cck = 0u;
    assert(fx_capacity_resource(NULL, FX_RESOURCE_ATTACH, NULL, &own, 1u, &cck, NULL, NULL) == FX_OK);
    memset(&q, 0, sizeof(q)); q.arg[2] = FX_CAPACITY_ENUM; q.arg[3] = 0u;
    assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &cck, &q, &a) == FX_OK);
    FxCapacityRequest creq = {.observed = 0u};
    memcpy(creq.name, "rtos.events", 12u);
    q.arg[2] = FX_CAPACITY_QUERY; q.arg[3] = 0u; q.bytes = sizeof(creq); memcpy(q.data, &creq, sizeof(creq));
    assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &cck, &q, &a) == FX_OK);
    creq.observed = a.value[0];
    q.arg[2] = FX_CAPACITY_WATCH; memcpy(q.data, &creq, sizeof(creq));
    assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &cck, &q, &a) == FX_OK);
    FxCapacityClaim cl = fx_capacity_acquire(&dom, 1u);
    fx_capacity_release(&cl, 0u);
    assert(g_woke >= 1);
    creq.observed = 0u; q.arg[2] = FX_CAPACITY_CANCEL; memcpy(q.data, &creq, sizeof(creq));
    assert(fx_capacity_resource(NULL, FX_RESOURCE_CALL, NULL, &own, 1u, &cck, &q, &a) == FX_OK);
    assert(fx_capacity_resource(NULL, FX_RESOURCE_PANIC, NULL, &own, 1u, &cck, NULL, NULL) == FX_OK);
    assert(fx_capacity_resource(NULL, FX_RESOURCE_DETACH, NULL, &own, 1u, &cck, NULL, NULL) == FX_OK);
    /* Clear seeded used=2 before destroy */
    atomic_store(&dom.used, 0u); atomic_store(&dom.retained, 0u);
    assert(fx_capacity_destroy(&cap) == FX_OK);

    /* 3. src/native_modules.c scan/read/rename/input */
    FxNamedBinding mbinds[8];
    memcpy(mbinds, binds, sizeof(binds));
    mbinds[7] = (FxNamedBinding){.name = "camera.card.rename", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nm_rename};
    FxPlatform mplat = {.abi = FX_PLATFORM_ABI, .bindings = mbinds, .count = 8u};
    uint8_t wlm[184]; uint32_t wlen = build_wlm(wlm);
    fx_fault_io_init(&g_io);
    fx_fault_vfs_put_dir(&g_io, "A:", 0x10u);
    fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
    fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\demo.wlm", wlm, wlen, 0x20u);
    fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\old.off", wlm, wlen, 0x20u);

    FxNativeEvent nav[3] = {{0x298u,0,0,0},{0x297u,0,0,0},{0x3cau,0,0,0}};
    FxNativeRow tpl = {0};
    uint8_t hdr[340] = {0};
    FxNativeDescriptor pdesc = {.header = (uintptr_t)hdr, .rows = (uintptr_t)&tpl, .count = 1u};
    FxNativePage parent = {.identity = (0x7ff0u << 16) | 2u, .descriptor = (uintptr_t)&pdesc};
    FxNativeMenuProfile mprof = {
        .page = &parent, .row = &tpl, .navigation = nav, .terminal = 0x3cau, .back_event = 0x297u,
        .select_events = {0x298u, 0x29du, 0x2b1u, 0x2c0u}, .stay = 0x749u, .back = 0x7ff0u,
    };
    uintptr_t cbs[5] = {1u, 1u, 1u, 1u, 1u};
    FxNativeModules *nm = calloc(1u, sizeof(*nm));
    assert(nm != NULL);
    assert(fx_native_modules_init(nm, &mplat, &mprof, raw_alloc, 4000u, 0x7d00u, cbs, 1) == FX_OK);
    nm->file_observer = fo;
    assert(fx_native_modules_open(nm) == FX_OK);
    fx_native_modules_input(&nm->ui);
    /* Exercise rename_module via manager toggle (fixed FX_MODULE_FILE_BYTES buffers per fx_service_name contract) */
    char m_on[FX_MODULE_FILE_BYTES] = "demo.wlm";
    char m_off[FX_MODULE_FILE_BYTES] = "demo.wlm.disabled";
    assert(nm->manager.io.rename(nm->manager.io.directory.context, m_on, m_off) == FX_OK);
    assert(nm->manager.io.rename(nm->manager.io.directory.context, m_off, m_on) == FX_OK);
    fx_module_manager_destroy(&nm->manager);
    free(nm);
    printf("COV_CORE_02_PASS\n");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/capacity.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/native_modules.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/records.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/native_ui.c',
            ROOT / 'src/native_ui_build.c',
            ROOT / 'src/native_ui_values.c',
            ROOT / 'src/native_ui_pager.c',
            ROOT / 'src/native_ui_editor.c',
            ROOT / 'src/native_ui_reader.c',
            ROOT / 'src/native_ui_routes.c',
            ROOT / 'src/native_ui_callbacks.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/native_editor.c',
            ROOT / 'src/text_fit.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/text_regions.c',
            ROOT / 'src/native_text.c',
            ROOT / 'src/ui_dispatch.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_cov02_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'cov_core_02', srcs, harness)
            self.assertIn('COV_CORE_02_PASS', out)

    def test_03_port_common_ptp_shell_address_space_and_module_stage_closure(self) -> None:
        ensure_gcc_ready(self)
        profile_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
int32_t cov_card_open_raw(const char *p, uint32_t fl, uint32_t at);
uint32_t cov_card_read(int32_t fd, void *d, uint32_t n, uint32_t *got);
uint32_t cov_card_write(int32_t fd, const void *d, uint32_t n, uint32_t *put, void *r);
uint32_t cov_card_close(int32_t fd);
uint32_t cov_card_unlink(const char *p);
#define FX_TARGET_TAG "ZR0110"
#define FX_TARGET_MODEL "ZR"
#define FX_TARGET_VERSION "C 1.10"
#define FX_PORT_TARGET_IDENTITY {0x42}
#define FX_TARGET_BOOT_DRIVE 'A'
#define FX_TARGET_RECORD_IDENTITY UINT32_C(0x12345678)
#define FX_TARGET_BOOT_FLAG_PATH "A:\\FENESTRA\\B_ZR0110.FLG"
#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\FENESTRA\\S_ZR0110.0"
#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\FENESTRA\\S_ZR0110.1"
#define FX_PORT_SETUP_PAGE_ID 638u
#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u
#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u
#define FX_PORT_STOCK_TEXT_COUNT 3204u
#define FX_PORT_STOCK_LANGUAGE_COUNT 29u
#define FX_PORT_PTP_VERSION_CODE UINT32_C(0x01010000)
#define FX_PORT_CARD_OPEN cov_card_open_raw
#define FX_PORT_CARD_READ cov_card_read
#define FX_PORT_CARD_WRITE cov_card_write
#define FX_PORT_CARD_CLOSE cov_card_close
#define FX_PORT_CARD_UNLINK cov_card_unlink
#define FX_PORT_CARD_DIR_OPEN 0u
#define FX_PORT_CARD_DIR_NEXT 0u
#define FX_PORT_CARD_RENAME 0u
#endif
'''
        harness = r'''
#define _GNU_SOURCE
#include "port_state.h"
#include "fenestra_sha256.h"
#include "fx_fault_fuzzer.h"
#include <sys/mman.h>

static FxPortState g_state;
static FxPtp g_ptp;
static FxFaultIo g_io;
static int g_ptp_active = 0, g_extra_handled = 0, g_extra_busy = 0;
static int g_disc_calls = 0, g_revoke_calls = 0, g_tick_calls = 0, g_lin_revoke = 0, g_lin_quiesced = 1;
static uint8_t g_ptp_buf[1200];
static uint8_t g_ptp_hdr[16];
static uint32_t g_ptp_len = 0u;
static uint32_t g_ptp_last_code = 0u;

int32_t cov_card_open_raw(const char *p, uint32_t fl, uint32_t at) {
    (void)at; return fx_fault_vfs_open(&g_io, p, fl != 0u, fl != 0u);
}
uint32_t cov_card_read(int32_t fd, void *d, uint32_t n, uint32_t *got) {
    return fx_fault_vfs_read(&g_io, fd, d, n, got) == 0 ? 0u : 5u;
}
uint32_t cov_card_write(int32_t fd, const void *d, uint32_t n, uint32_t *put, void *r) {
    (void)r; return fx_fault_vfs_write(&g_io, fd, d, n, put) == 0 ? 0u : 5u;
}
uint32_t cov_card_close(int32_t fd) { return fx_fault_vfs_close(&g_io, fd) == 0 ? 0u : 5u; }
uint32_t cov_card_unlink(const char *p) { return fx_fault_vfs_unlink(&g_io, p) == 0 ? 0u : 5u; }

static const uint8_t g_sha[32] = {1};
static const FxPtpIdentity g_ident = {0x01010000u, FX_PTP_CAPABILITIES, 3u, "ZR", "C 1.10", g_sha, g_sha, g_sha};
static const FxPortHal g_hal = {.comm = {.ptp_capabilities = FX_PTP_CAPABILITIES, .ptp_identity = &g_ident}};
static const FxPortBoardProfile g_board = {
    .model = "ZR", .version = "C 1.10", .boot_drive = 'A', .ptp_version_code = 110u,
    .module_identity = {0x42},
    .card_open = (uintptr_t)cov_card_open_raw, .card_read = (uintptr_t)cov_card_read,
    .card_write = (uintptr_t)cov_card_write, .card_close = (uintptr_t)cov_card_close,
    .card_unlink = (uintptr_t)cov_card_unlink,
};
static const FxPortServicesV4 g_svc = {.abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc), .hal = &g_hal, .board = &g_board};

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return NULL; }
void *fx_port_allocate(uint32_t b) { return calloc(1u, b ? b : 1u); }
void fx_port_release(void *p) { free(p); }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { return cov_card_open_raw(p, f, a); }
uint32_t fx_port_raw_card_unlink(const char *p) { return cov_card_unlink(p); }
uint32_t fx_port_raw_card_dir_open(const char *p, int32_t *fd) { (void)p;(void)fd; return 1u; }
uint32_t fx_port_raw_card_dir_next(int32_t fd, void *buf) { (void)fd;(void)buf; return 1u; }
uint32_t fx_port_raw_card_rename(const char *a, const char *b) { (void)a;(void)b; return 1u; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return NULL; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **st, uint32_t *sz, uint32_t *eo, uint32_t *pb) {
    (void)w;(void)st;(void)sz;(void)eo;(void)pb; return 0;
}
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return NULL; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
int fx_port_menu_ptp_active(void) { return g_ptp_active; }
uint64_t fx_port_menu_observation_disconnect_epoch(int bump) {
    if (bump) ++g_disc_calls;
    return (uint64_t)g_disc_calls;
}
void fx_port_observation_cancel(FxPortState *s, uint32_t r) { (void)s;(void)r; ++g_revoke_calls; }
int fx_port_observation_quiesced(FxPortState *s) { (void)s; return !g_extra_busy; }
uint32_t fx_port_observation_request(FxPortState *s, const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) {
    (void)s;(void)i;(void)b; o[0] = 0xAAu; *c = 1u; return FX_PTP_OK;
}

void fx_linux_revoke(void) { ++g_lin_revoke; }
void fx_linux_tick(uint64_t s, uint32_t g, int e) { (void)s;(void)g;(void)e; }
int fx_linux_quiesced(void) { return g_lin_quiesced; }
int fx_rtos_quiesced(void) { return 1; }
uint32_t fx_rtos_debug(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) { (void)i;(void)b;(void)o; *c=0u; return FX_PTP_OK; }
uint32_t fx_linux_request(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) { (void)i;(void)b;(void)o; *c=0u; return FX_PTP_OK; }

static uint8_t *np_buf(void) { return g_ptp_buf; }
static uint32_t np_len(void) { return g_ptp_len ? g_ptp_len : (uint32_t)sizeof(g_ptp_buf); }
static const uint8_t *np_hdr(void) { return g_ptp_hdr; }
static void np_send(const uint8_t *a, uint32_t b, uint32_t c, const void *d, uint32_t e) {
    (void)a; (void)c; (void)d; (void)e;
    g_ptp_last_code = b;
}
static uint32_t np_recv(const uint8_t *a, const uint8_t *b, uint32_t c, uint32_t d) { (void)a;(void)b;(void)c;(void)d; return 1u; }
static const FxNativePtpDescriptor *np_orig_lk(uint32_t op) { (void)op; return NULL; }
static void np_orig_sess(uint32_t s) { (void)s; }
static uint32_t np_orig_ops(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }
static volatile uint32_t g_np_state = 0u;
const FxNativePtpProfile fx_native_ptp_profile = {
    fx_port_menu_ptp, fx_port_menu_ptp_active, np_buf, np_len, np_hdr, np_send, np_recv,
    np_orig_lk, np_orig_sess, np_orig_ops, fx_port_ptp_disconnect, &g_np_state, g_ptp_buf, 16u,
};

static int g_as_probe_fail_at = 0, g_as_calls = 0;
static int as_probe(void *c, uintptr_t va, uint32_t fl) {
    (void)c; (void)va; (void)fl;
    ++g_as_calls;
    return (g_as_probe_fail_at && g_as_calls >= g_as_probe_fail_at) ? 0 : 1;
}

static uint64_t g_ptp_session = 0u;
static uint32_t g_ptp_req_id = 0u;
static void submit_ptp(uint16_t op, const uint8_t *pl, uint32_t n) {
    uint8_t frame[128] = {0};
    memcpy(frame, "FXP2", 4u);
    frame[4] = FX_PTP_VERSION;
    frame[5] = 0u;
    frame[6] = (uint8_t)(op & 0xFFu);
    frame[7] = (uint8_t)(op >> 8u);
    fx_ptp_put64(frame + 8u, g_ptp_session);
    fx_ptp_put32(frame + 16u, ++g_ptp_req_id);
    fx_ptp_put32(frame + 20u, n);
    fx_ptp_put32(frame + 24u, 0u);
    if (n) memcpy(frame + FX_PTP_HEADER, pl, n);
    fx_ptp_put32(frame + 28u, fx_ptp_crc(frame, FX_PTP_HEADER + n));
    assert(fx_ptp_submit(&g_ptp, frame, FX_PTP_HEADER + n) == FX_PTP_OK);
    fx_port_ptp_poll();
}

int main(void) {
    /* 1. port_ptp_shell.c full coverage (init/lookup/session/ops/disconnect/poll/all opcodes) */
    fx_port_ptp_init(&g_ptp);
    (void)fx_port_ptp_lookup(0x9001u);
    fx_port_ptp_session(1u);
    uint8_t ops_out[64] = {0}, ops_in[16] = {0};
    (void)fx_port_ptp_operations(ops_out, sizeof(ops_out), ops_in);
    fx_port_ptp_disconnect();
    assert(g_disc_calls >= 1 && g_lin_revoke >= 1);

    /* Inactive poll: enabled=1 -> disables + revokes; then enabled=0 & extra_busy=1 -> revokes */
    g_ptp_active = 0; fx_ptp_enable(&g_ptp, 1);
    fx_port_ptp_poll();
    assert(g_revoke_calls == 1 && atomic_load(&g_ptp.enabled) == 0u);
    g_extra_busy = 1;
    fx_port_ptp_poll();
    assert(g_revoke_calls == 2);
    g_extra_busy = 0;

    /* Active poll driving every ptp_backend branch */
    g_ptp_active = 1; fx_ptp_enable(&g_ptp, 1);
    uint8_t hello[64] = {0};
    assert(fx_ptp_hello(&g_ptp, hello) == FX_PTP_OK);
    g_ptp_session = fx_ptp_get64(hello + 8u);
    g_ptp_req_id = 0u;
    (void)g_extra_handled; (void)g_tick_calls;
    uint8_t ping[4] = {1, 2, 3, 4};
    submit_ptp(FX_PTP_DIAGNOSTICS, NULL, 0u);
    submit_ptp(FX_PTP_REGIONS, NULL, 0u);
    submit_ptp(FX_PTP_ECHO, ping, 4u);
    submit_ptp(FX_PTP_RTOS_MONITOR, ping, 4u);
    submit_ptp(FX_PTP_LINUX_BRIDGE, ping, 4u);
    submit_ptp(FX_PTP_OBSERVATION, ping, 4u);
    submit_ptp(FX_PTP_STATUS, NULL, 0u);
    submit_ptp(0x7777u, NULL, 0u);

    /* 2. port_address_space.c lines 59-60: owned_identity fails on page 1 -> poisons sealed=2 */
    void *pool = mmap(NULL, 8u * 4096u, PROT_READ | PROT_WRITE,
                      MAP_PRIVATE | MAP_ANONYMOUS | MAP_32BIT, -1, 0);
    assert(pool != MAP_FAILED);
    FxPortAddressSpace sp = {0};
    g_as_probe_fail_at = 0; g_as_calls = 0;
    assert(fx_port_space_init(&sp, pool, 8u, NULL, as_probe) == FX_OK);
    g_as_calls = 0; g_as_probe_fail_at = 2; /* page 0 passes, page 1 fails owned_identity */
    assert(fx_port_space_map(&sp, 0x100000u, 8192u, FX_PORT_MAP_READ) == FX_CAPABILITY);
    assert(sp.sealed == 2u);
    munmap(pool, 8u * 4096u);

    /* 3. port_module_stage.c unpinned (digest == NULL) AND pinned (digest != NULL, line 60) */
    uint8_t wlm[184]; memset(wlm, 0, sizeof(wlm)); memcpy(wlm, "FENESTRA", 8u);
    uint32_t ver = 4u, hbytes = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64, tot = 184u, im = 4096u, sg = 1u;
    uint32_t eabi = FX_MODULE_ENTRY_NATIVE;
    wlm[24] = 0x42u;
    memcpy(wlm + 8u, &ver, 4u); memcpy(wlm + 12u, &hbytes, 4u);
    memcpy(wlm + 16u, &abi, 4u); memcpy(wlm + 20u, &isa, 4u);
    memcpy(wlm + 88u, &tot, 4u); memcpy(wlm + 92u, &im, 4u); memcpy(wlm + 100u, &sg, 4u);
    memcpy(wlm + 116u, &eabi, 4u);
    uint32_t s0[6] = {0u, 152u, 32u, 4096u, FX_READ | FX_EXECUTE, 4096u};
    memcpy(wlm + 128u, s0, 24u); memset(wlm + 152u, 0x90, 32u);
    fx_sha256(wlm + 128u, 56u, wlm + 56u);
    uint8_t psha[32];
    fx_sha256(wlm, tot, psha);
    fx_fault_io_init(&g_io);
    fx_fault_vfs_put_dir(&g_io, "A:", 0x10u);
    fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
    fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\unpin.wlm", wlm, tot, 0x20u);
    static uint8_t fbuf[512], pbuf[512];
    static _Alignas(4096) uint8_t ibuf[4096];
    FxPortModuleStage stg = {0};
    assert(fx_port_module_stage(&stg, "A:\\FENESTRA\\unpin.wlm", "FENESTRA/unpin.wlm",
                                tot, NULL, FX_SDK_CAPS, fbuf, sizeof(fbuf), pbuf, sizeof(pbuf),
                                ibuf, sizeof(ibuf), 1000u) == FX_OK);
    assert(stg.attempted == 1u);
    FxPortModuleStage stg_pin = {0};
    assert(fx_port_module_stage(&stg_pin, "A:\\FENESTRA\\unpin.wlm", "FENESTRA/unpin.wlm",
                                tot, psha, FX_SDK_CAPS, fbuf, sizeof(fbuf), pbuf, sizeof(pbuf),
                                ibuf, sizeof(ibuf), 1000u) == FX_OK);
    assert(stg_pin.attempted == 1u && memcmp(stg_pin.digest, psha, 32u) == 0);

    /* 4. ptp_device_info.c + native_ptp.c full descriptor/preflight/buffer/execute/operations sweep */
    {
        uint8_t in_empty[4] = {0}, out_ops[64] = {0};
        assert(fx_ptp_extend_operations(NULL, 64u, in_empty, 4u) == 0u);
        assert(fx_ptp_extend_operations(out_ops, 4u, in_empty, 4u) == 0u);
        assert(fx_ptp_extend_operations(out_ops, sizeof(out_ops), in_empty, 4u) == 12u);
        assert(fx_ptp_get32(out_ops) == 4u);
        /* Already containing all 4 opcodes -> extra == 0 */
        uint8_t out_ops2[64] = {0};
        assert(fx_ptp_extend_operations(out_ops2, sizeof(out_ops2), out_ops, 12u) == 12u);
        /* Overlapping buffer rejection */
        assert(fx_ptp_extend_operations(out_ops + 2u, 32u, out_ops, 12u) == 0u);

        /* Exercise fx_port_ptp_operations when active + enabled with matching profile pointer */
        g_ptp_active = 1;
        fx_ptp_enable(&g_ptp, 1);
        memset(g_ptp_buf, 0, 16u);
        assert(fx_port_ptp_operations(out_ops2, sizeof(out_ops2), g_ptp_buf) == 12u);

        /* Exercise HELLO, SUBMIT, FETCH, CONTROL descriptors via fx_native_ptp_lookup */
        const FxNativePtpDescriptor *dh = fx_native_ptp_lookup(FX_PTP_HELLO);
        const FxNativePtpDescriptor *ds = fx_native_ptp_lookup(FX_PTP_SUBMIT);
        const FxNativePtpDescriptor *df = fx_native_ptp_lookup(FX_PTP_FETCH);
        const FxNativePtpDescriptor *dc = fx_native_ptp_lookup(FX_PTP_CONTROL);
        assert(dh && ds && df && dc && ds->buffer != NULL);

        uint8_t *bptr = NULL; uint32_t blen = 0u;
        uint8_t q[32] = {0};
        assert(ds->buffer(ds, q, &bptr, &blen) == 1u && bptr == g_ptp_buf);

        /* Preflight failure (wrong size) -> 0x201d */
        assert(dh->execute(dh, q) == 0u && g_ptp_last_code == 0x201du);

        /* Valid HELLO execute -> 0x2001 */
        fx_ptp_put32(q, 12u); q[4] = 1u; q[5] = 0u;
        q[6] = (uint8_t)(FX_PTP_HELLO & 0xFFu); q[7] = (uint8_t)(FX_PTP_HELLO >> 8u);
        assert(dh->execute(dh, q) == 1u && g_ptp_last_code == 0x2001u);
        uint64_t sess = fx_ptp_get64(g_ptp_buf + 8u);

        /* SUBMIT execute: first invalid CRC -> 0x201d, then valid FXP2 ECHO -> 0x2001 */
        memset(q, 0, sizeof(q));
        fx_ptp_put32(q, 12u); q[4] = 1u;
        q[6] = (uint8_t)(FX_PTP_SUBMIT & 0xFFu); q[7] = (uint8_t)(FX_PTP_SUBMIT >> 8u);
        fx_ptp_put32(q + 8u, 77u);
        memset(g_ptp_hdr, 0, sizeof(g_ptp_hdr));
        fx_ptp_put32(g_ptp_hdr, 12u + FX_PTP_HEADER);
        g_ptp_hdr[4] = 2u; g_ptp_hdr[5] = 0u;
        g_ptp_hdr[6] = q[6]; g_ptp_hdr[7] = q[7];
        fx_ptp_put32(g_ptp_hdr + 8u, 77u);
        memset(g_ptp_buf, 0, FX_PTP_HEADER);
        assert(ds->execute(ds, q) == 0u && g_ptp_last_code == 0x201du);

        memcpy(g_ptp_buf, "FXP2", 4u);
        g_ptp_buf[4] = FX_PTP_VERSION; g_ptp_buf[5] = 0u;
        g_ptp_buf[6] = (uint8_t)(FX_PTP_ECHO & 0xFFu);
        g_ptp_buf[7] = (uint8_t)(FX_PTP_ECHO >> 8u);
        fx_ptp_put64(g_ptp_buf + 8u, sess);
        fx_ptp_put32(g_ptp_buf + 16u, 1u);
        fx_ptp_put32(g_ptp_buf + 20u, 0u);
        fx_ptp_put32(g_ptp_buf + 24u, 0u);
        fx_ptp_put32(g_ptp_buf + 28u, fx_ptp_crc(g_ptp_buf, FX_PTP_HEADER));
        assert(ds->execute(ds, q) == 1u && g_ptp_last_code == 0x2001u);

        /* Valid CONTROL execute (id=1, FX_PTP_JOB_STATUS=0) -> 0x2001 */
        memset(q, 0, sizeof(q));
        fx_ptp_put32(q, 28u); q[4] = 1u;
        q[6] = (uint8_t)(FX_PTP_CONTROL & 0xFFu); q[7] = (uint8_t)(FX_PTP_CONTROL >> 8u);
        fx_ptp_put64(q + 12u, sess);
        fx_ptp_put32(q + 20u, 1u);
        fx_ptp_put32(q + 24u, 0u);
        assert(dc->execute(dc, q) == 1u && g_ptp_last_code == 0x2001u);

        /* FETCH execute: while queued -> BUSY (0x2019), after poll -> OK (0x2001) */
        memset(q, 0, sizeof(q));
        fx_ptp_put32(q, 32u); q[4] = 1u;
        q[6] = (uint8_t)(FX_PTP_FETCH & 0xFFu); q[7] = (uint8_t)(FX_PTP_FETCH >> 8u);
        fx_ptp_put64(q + 12u, sess);
        fx_ptp_put32(q + 20u, 1u);
        fx_ptp_put32(q + 28u, 2048u);
        assert(df->execute(df, q) == 0u && g_ptp_last_code == 0x2019u);
        fx_port_ptp_poll();
        assert(df->execute(df, q) == 1u && g_ptp_last_code == 0x2001u);
    }

    printf("COV_PORT_COMMON_03_PASS\n");
    return 0;
}
'''
        srcs = [
            COMMON / 'port_ptp_shell.c',
            COMMON / 'port_address_space.c',
            COMMON / 'port_module_stage.c',
            COMMON / 'port_card.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/ptp_device_info.c',
            ROOT / 'src/native_ptp.c',
            ROOT / 'src/file_card.c',
            ROOT / 'src/loader.c',
            ROOT / 'src/module.c',
            ROOT / 'src/runtime.c',
            ROOT / 'src/card.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_cov03_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            (td / 'platform_port_profile.h').write_text(profile_hdr, encoding='utf-8', newline='\n')
            out = _build_and_run(td, 'cov_port_common_03', srcs, harness, extra_inc=[td, COMMON])
            self.assertIn('COV_PORT_COMMON_03_PASS', out)

    def test_04_port_module_ui_error_pager_and_accounting_branch_closure(self) -> None:
        ensure_gcc_ready(self)
        profile_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
void pmui_lock(void *m);
void pmui_unlock(void *m);
void *pmui_find_row(uint32_t id, void *parent);
void pmui_mark_dirty(void *obj, uint32_t flag);
void *pmui_row_child(void *row, uint32_t child_id);
void pmui_submit(void *ctx, uint32_t a, uint32_t b);
extern int g_pmui_mtx;
extern int g_pmui_cmp;
#define FX_TARGET_MODEL "ZR"
#define FX_TARGET_VERSION "C 1.10"
#define FX_TARGET_BOOT_DRIVE 'A'
#define FX_TARGET_RECORD_IDENTITY 999u
#define FX_PORT_SETUP_PAGE_ID 638u
#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u
#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u
#define FX_PORT_STOCK_TEXT_COUNT 3204u
#define FX_PORT_STOCK_LANGUAGE_COUNT 29u
#define FX_PORT_GUI_MUTEX (&g_pmui_mtx)
#define FX_PORT_GUI_LOCK_FN pmui_lock
#define FX_PORT_GUI_UNLOCK_FN pmui_unlock
#define FX_PORT_GUI_FIND_ROW pmui_find_row
#define FX_PORT_GUI_MARK_DIRTY pmui_mark_dirty
#define FX_PORT_GUI_ROW_CHILD pmui_row_child
#define FX_PORT_GUI_VALUE_CHILD_ID 2u
#define FX_PORT_GUI_COMPOSITOR_SUBMIT pmui_submit
#define FX_PORT_GUI_COMPOSITOR_CTX (&g_pmui_cmp)
#define FX_PORT_CARD_OPEN 0u
#define FX_PORT_CARD_UNLINK 0u
#define FX_PORT_CARD_DIR_OPEN 0u
#define FX_PORT_CARD_DIR_NEXT 0u
#define FX_PORT_CARD_RENAME 0u
#endif
'''
        harness = r'''
#include "platform_port_profile.h"
#include "port_state.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int g_pmui_mtx = 0, g_pmui_cmp = 0, g_row_o = 0, g_val_o = 0;
static FxPortState g_s;
static FxNativeMenu g_menu;
static FxNativeUiDispatch g_disp;
static FxNativeUiSpace g_space;
static FxStartupService g_st;
static FxSharedAccounts g_acc;
static FxCapacityRegistry g_cap;
static FxNativeApps g_apps;
static FxNativePage g_setup_pg, *g_cur_pg = NULL;
static FxNativeUi *g_found = NULL;
static FxPortHal g_hal;
static int g_ready = 1, g_text_ensure_ok = 1, g_alloc_fail = 0;
static uint32_t g_repaint_mask = UINT32_MAX, g_presence_cnt = 2u;
static FxResult g_text_prep_rc = FX_OK, g_space_take_rc = FX_OK, g_ui_init_rc = FX_OK;
static FxResult g_bind_page_rc = FX_OK, g_apps_init_rc = FX_OK, g_mods_init_rc = FX_OK;
static int g_pager_enabled = 0, g_mgr_acct_calls = 0;

void pmui_lock(void *m) { (void)m; }
void pmui_unlock(void *m) { (void)m; }
void *pmui_find_row(uint32_t id, void *p) { (void)id;(void)p; return &g_row_o; }
void pmui_mark_dirty(void *o, uint32_t f) { (void)o;(void)f; }
void *pmui_row_child(void *r, uint32_t c) { (void)r;(void)c; return &g_val_o; }
void pmui_submit(void *c, uint32_t a, uint32_t b) { (void)c;(void)a;(void)b; }
static void *cur_page_fn(void) { return g_cur_pg; }
static FxNativeEvent g_nav[3] = {{0x298u,0,0,0},{0x297u,0,0,0},{0x3cau,0,0,0}};
static const FxPortBoardProfile g_pmui_board = {
    .model = FX_TARGET_MODEL, .version = FX_TARGET_VERSION,
    .record_identity = FX_TARGET_RECORD_IDENTITY,
    .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT,
    .setup_template_row_index = FX_PORT_SETUP_TEMPLATE_ROW_INDEX,
    .stock_text_count = FX_PORT_STOCK_TEXT_COUNT,
    .stock_language_count = FX_PORT_STOCK_LANGUAGE_COUNT,
    .gui_mutex = (uintptr_t)&g_pmui_mtx,
    .gui_lock_fn = (uintptr_t)pmui_lock,
    .gui_unlock_fn = (uintptr_t)pmui_unlock,
    .gui_find_row = (uintptr_t)pmui_find_row,
    .gui_mark_dirty = (uintptr_t)pmui_mark_dirty,
    .gui_row_child = (uintptr_t)pmui_row_child,
    .gui_value_child_id = FX_PORT_GUI_VALUE_CHILD_ID,
    .gui_compositor_submit = (uintptr_t)pmui_submit,
    .gui_compositor_ctx = (uintptr_t)&g_pmui_cmp,
};

const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_pmui_board; }
FxPortState *fx_port_state(void) { return &g_s; }
int fx_port_menu_ui_ready(void) { return g_ready; }
FxNativePage *fx_port_stock_page(uint32_t g, uint32_t id) { (void)g;(void)id; return &g_setup_pg; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_menu; }
FxNativeUiDispatch *fx_port_core_ui_dispatch(FxPortState *s) { (void)s; return &g_disp; }
FxNativeUiSpace *fx_port_core_ui_space(FxPortState *s) { (void)s; return &g_space; }
FxStartupService *fx_port_core_startup(FxPortState *s) { (void)s; return &g_st; }
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { (void)s; return &g_acc; }
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) { (void)s; return &g_cap; }
FxNativeApps *fx_port_core_apps_storage(FxPortState *s) { (void)s; return &g_apps; }
uint32_t fx_port_ui_text_base(void) { return FX_PORT_TEXT_BASE + 26u; }
uint32_t fx_port_module_text_base(void) { return FX_PORT_TEXT_BASE + 26u + FX_NATIVE_UI_TEXTS + FX_ABOUT_TEXT_COUNT; }
void *fx_port_allocate(uint32_t b) { return g_alloc_fail ? NULL : calloc(1u, b ? b : 1u); }
void fx_port_release(void *p) { free(p); }
void *fx_port_map_allocate(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 1u); }
void fx_port_map_release(void *c, void *p) { (void)c; free(p); }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *p) { (void)p; return 1u; }
int fx_port_text_ensure(FxPortState *s, uint32_t r) { (void)s;(void)r; return g_text_ensure_ok; }
uint64_t fx_port_menu_navigate(uint32_t d) { (void)d; return 1u; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *p, const FxNativeRow *r, uint64_t b) {
    (void)s;
    return (FxNativeMenuProfile){.page=p,.row=r,.navigation=g_nav,.terminal=0x3cau,.back_event=0x297u,
        .select_events={0x298u,0x29du,0x2b1u,0x2c0u},.stay=0x749u,.back=b};
}

FxNativeApps *fx_native_apps_domain(void) { return &g_apps; }
FxResult fx_native_apps_prepare_navigation(FxNativeApps *a, const FxNativePage *p, uint32_t *d) { (void)a;(void)p;*d=0u;return FX_EMPTY; }
FxResult fx_native_apps_init(FxNativeApps *a, const FxNativeMenuProfile *pr, const uintptr_t cb[5], void *ctx,
                             void *(*al)(uint32_t), uint32_t (*cnt)(void *),
                             FxResult (*ent)(void *, uint32_t, const FxNativePage *, int, FxNativeAppEntry *),
                             FxResult (*act)(void *, uint32_t),
                             uint32_t t0, uint32_t t1, uint32_t t2, uint32_t t3, uint32_t t4, uint32_t t5, uint32_t t6) {
    (void)pr;(void)cb;(void)al;(void)t0;(void)t1;(void)t2;(void)t3;(void)t4;(void)t5;(void)t6;
    if (g_apps_init_rc != FX_OK) return g_apps_init_rc;
    a->context = ctx; a->count = cnt; a->entry = ent; a->action = act;
    return FX_OK;
}
void fx_native_apps_account_retained(FxNativeApps *a) { (void)a; }
FxNativePage *fx_native_apps_page(FxNativeApps *a, uint32_t p) { (void)a;(void)p; return &g_menu.page; }
FxNativeUi *fx_native_ui_find_page(uint32_t id) { (void)id; return g_found; }
FxResult fx_native_ui_retirement_target(FxNativeUi *u, uint32_t id, uint32_t *d) { (void)u;(void)id;*d=0u;return FX_EMPTY; }
FxResult fx_native_ui_prepare_navigation(FxNativeUi *u, const FxNativePage *p, uint32_t *d) { (void)u;(void)p;*d=0u;return FX_EMPTY; }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxResult fx_native_ui_recover_values(FxNativeUi *u, uint32_t id, uint32_t *ch) { (void)u;(void)id;*ch=0u;return FX_OK; }
int fx_native_ui_row_visible(const FxNativeUi *u, uint32_t p, uint32_t r) { (void)u;(void)p;(void)r; return 1; }
int fx_native_ui_row_submenu(const FxNativeUi *u, uint32_t r) { (void)u;(void)r; return 0; }
uint32_t fx_native_ui_value(FxNativeUi *u, uint32_t r, int *e) { (void)u;(void)r;*e=1;return 1u; }
FxResult fx_native_row_visibility(const FxNativeVisibilityProfile *p, FxNativePage *pg, uint32_t r, int v) { (void)p;(void)pg;(void)r;(void)v;return FX_OK; }
FxResult fx_native_row_arrow(const FxNativeVisibilityProfile *p, FxNativePage *pg, uint32_t r, int v) { (void)p;(void)pg;(void)r;(void)v;return FX_OK; }
FxResult fx_native_row_value_visibility(const FxNativeVisibilityProfile *p, FxNativePage *pg, uint32_t r, int v) { (void)p;(void)pg;(void)r;(void)v;return FX_OK; }
FxResult fx_native_ui_order_page(FxNativeUi *u, FxNativePage *pg) { (void)u;(void)pg;return FX_OK; }
FxResult fx_native_row_reflow(const FxNativeLayoutProfile *p, FxNativePage *pg) { (void)p;(void)pg;return FX_OK; }
uint32_t fx_native_ui_repaint_rows(const FxNativeUi *u, const FxNativePage *pg, uint32_t ch) { (void)u;(void)pg;(void)ch;return g_repaint_mask; }
FxResult fx_native_title_prepare(const FxNativeTitleProfile *t, FxNativePage *pg) { (void)t;(void)pg;return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *t, FxNativePage *pg, uint32_t r, uint32_t l, uint32_t v, int e, FxNativeUi *u) {
    (void)t;(void)pg;(void)r;(void)l;(void)v;(void)e;(void)u; return g_text_prep_rc;
}
FxResult fx_native_menu_restore(const FxNativePage *p) { (void)p;return FX_OK; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p;return FX_OK; }
FxResult fx_native_menu_draw(const FxNativeMenuDrawProfile *p, const FxNativePage *pg) { (void)p;(void)pg;return FX_OK; }
FxResult fx_native_ui_presented(FxNativeUi *u, uint32_t r) { (void)u;(void)r;return FX_OK; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r;return FX_RESIDENT_RUNNING; }
const char *fx_resident_identity(const FxResident *r) { (void)r;return "res"; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w;return FX_PORT_WORKER_ACTIVE; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w;return "wrk.ident"; }
FxResult fx_port_worker_action(FxPortModuleWorker *w, uint32_t a) { (void)w;(void)a;return FX_OK; }
void fx_module_manager_ready(FxModuleManager *m) { (void)m; }
FxResult fx_module_manager_account(FxModuleManager *m, FxAllocationObserver a, FxAllocationObserver b) {
    (void)m;(void)a;(void)b; ++g_mgr_acct_calls; return FX_OK;
}
FxResult fx_native_ui_space_init(FxNativeUiSpace *sp, FxNativeUiDispatch *d, FxIndexMemory m, void *c,
                                 FxResult (*t)(void *, uint32_t), uint32_t a, uint32_t b, uint32_t e, uint32_t f, uint32_t g) {
    (void)sp;(void)d;(void)m;(void)a;(void)b;(void)e;(void)f;(void)g;
    return t(c, 10u);
}
FxResult fx_native_ui_space_take(FxNativeUiSpace *sp, uint32_t n, uint32_t *phys) { (void)sp;(void)n;*phys=0x7200u;return g_space_take_rc; }
void fx_native_ui_space_rollback(FxNativeUiSpace *sp, uint32_t p, uint32_t n) { (void)sp;(void)p;(void)n; }
FxResult fx_native_ui_pager_enable(FxNativeUi *u, FxNativeUiSpace *sp) { (void)u;(void)sp;++g_pager_enabled;return FX_OK; }
int fx_native_ui_pager_text(FxNativeUiSpace *sp, uint32_t id, const uint16_t **t, uint32_t *b) { (void)sp;(void)id;(void)t;(void)b;return 0; }
FxResult fx_ui_presence(FxPlatformOwner *o, uint32_t *c, int *v) { (void)o;*c=g_presence_cnt;*v=1;return FX_OK; }
FxResult fx_native_ui_init(FxNativeUi *u, FxPlatformOwner *o, const FxNativeMenuProfile *p, void *(*a)(uint32_t),
                           uint32_t pb, uint32_t tb, uint32_t rb, const uintptr_t at[FX_UI_CONTROLS],
                           const uintptr_t ot[FX_UI_OPTIONS], const uintptr_t cb[5]) {
    (void)p;(void)a;(void)rb;(void)at;(void)ot;(void)cb;
    if (g_ui_init_rc != FX_OK) return g_ui_init_rc;
    u->owner = o; u->page_base = pb; u->text_base = tb;
    return FX_OK;
}
void fx_native_ui_identity(FxNativeUi *u, const char *id) { (void)u;(void)id; }
FxNativePage *fx_native_ui_page(FxNativeUi *u, uint32_t p) { (void)u;(void)p;return &g_menu.page; }
int fx_native_ui_root_visible(FxNativeUi *u) { (void)u;return 1; }
int fx_native_ui_text(FxNativeUi *u, uint32_t id, const uint16_t **t, uint32_t *b) { (void)u;(void)id;*t=u"";*b=0u;return 1; }
uint32_t fx_native_ui_page_close(void *p) { (void)p;return 1u; }
void fx_native_ui_capture_task(void) {}
const uintptr_t *fx_native_ui_actions_table(void) { static const uintptr_t t[FX_UI_CONTROLS]={0};return t; }
const uintptr_t *fx_native_ui_options_table(void) { static const uintptr_t t[FX_UI_OPTIONS]={0};return t; }
FxResult fx_ui_dispatch_register(FxNativeUiDispatch *d, FxPlatformOwner *o) { (void)d;(void)o;return FX_OK; }
FxResult fx_ui_dispatch_bind_page(FxNativeUiDispatch *d, FxNativeUi *u) { (void)d;(void)u;return g_bind_page_rc; }
const FxPlatform *fx_platform_target(void) { static FxPlatform p={0};return &p; }
FxResult fx_native_modules_init(FxNativeModules *m, const FxPlatform *p, const FxNativeMenuProfile *pr,
                                void *(*a)(uint32_t), uint32_t tb, uint32_t rb, const uintptr_t cb[5], int act) {
    (void)m;(void)p;(void)pr;(void)a;(void)tb;(void)rb;(void)cb;(void)act; return g_mods_init_rc;
}
FxResult fx_native_modules_open(FxNativeModules *m) { (void)m;return FX_OK; }
int fx_service_name(const char *s, uint32_t max, int allow) { (void)s;(void)max;(void)allow;return 1; }
FxBindingLease *fx_binding_store_lease_at(const FxBindingStore *s, uint32_t i) { (void)s;(void)i;return NULL; }
const FxNamedBinding *fx_platform_binding(const FxPlatformOwner *o, uint32_t i) { (void)o;(void)i;return NULL; }

int main(void) {
    g_hal.ui.current_page = cur_page_fn;
    FxPlatformOwner owner = {.phase = FX_OWNER_RUNNING};
    FxNativeUi fake_ui = {.owner = &owner, .revision = 1u};
    FxNativeRow rows[2] = {{{1u,0,0,0,0,0,0x8001u,0,0,0,0}}, {{2u,0,0,0,0,0,0x8002u,0,0,0,0}}};
    FxNativeDescriptor desc = {.rows = (uintptr_t)rows, .count = 2u};
    FxNativePage page = {.identity = (0x7200u << 16) | 2u, .descriptor = (uintptr_t)&desc};
    g_cur_pg = &page; g_found = &fake_ui;

    /* 1. flush_repaint_rows: bitmask skips row 0 (lines 50-51), row 1 fails fx_native_text_prepare (lines 55-56) */
    g_repaint_mask = 2u;
    g_text_prep_rc = FX_BUDGET;
    assert(fx_native_ui_flush_owner(&owner) == FX_BUSY);
    g_text_prep_rc = FX_OK;
    g_repaint_mask = UINT32_MAX;

    /* 2. fx_port_apps_page: fx_native_apps_init failure (line 292), then success */
    g_apps_init_rc = FX_BUDGET;
    assert(fx_port_apps_page(&g_s, 0u) == NULL);
    g_apps_init_rc = FX_OK;
    assert(fx_port_apps_page(&g_s, 0u) != NULL);

    /* 3. instance_ui failure & rollback branches + worker identity fallback + >16 controls pager enable */
    FxPlatformOwner *owners[1] = {&owner};
    FxResident *residents[1] = {NULL}; /* NULL resident -> fx_port_worker_identity fallback (line 232) */
    FxPortModuleWorker *workers[1] = {(FxPortModuleWorker *)(uintptr_t)0x3000};
    g_s.owners = owners; g_s.residents = residents; g_s.workers = workers;
    g_s.capacity = 2u;
    atomic_store(&g_s.modules, 1u);
    atomic_store(&g_s.phase, 2u);
    g_presence_cnt = FX_UI_CONTROLS + 4u; /* >16 controls -> primary_pages=2 & ui_pager_if_needed (lines 159-160, 220) */

    FxNativeAppEntry ent = {0};
    /* 3a. text_ensure failure after ui_space_ready -> line 189 (Wait: ui_space_ready calls text_ensure(10), so pass on 1st call, fail on 2nd? Simpler: slot >= ui_capacity hits line 189!) */
    g_s.ui = fx_port_allocate(2u * sizeof(*g_s.ui));
    g_s.ui_capacity = 1u; g_s.ui_count = 1u;
    assert(g_apps.entry(&g_s, 0u, &g_setup_pg, 0, &ent) == FX_BUDGET);
    g_s.ui_count = 0u;

    /* 3b. fx_native_ui_space_take failure -> lines 207-209 */
    g_space_take_rc = FX_BUDGET;
    assert(g_apps.entry(&g_s, 0u, &g_setup_pg, 0, &ent) == FX_BUDGET);
    g_space_take_rc = FX_OK;

    /* 3c. fx_native_ui_init failure -> lines 215-218 */
    g_ui_init_rc = FX_ARGUMENT;
    assert(g_apps.entry(&g_s, 0u, &g_setup_pg, 0, &ent) == FX_BUDGET);
    g_ui_init_rc = FX_OK;

    /* 3d. fx_ui_dispatch_bind_page failure -> lines 226-229 */
    g_bind_page_rc = FX_INTEGRITY;
    assert(g_apps.entry(&g_s, 0u, &g_setup_pg, 0, &ent) == FX_BUDGET);
    g_bind_page_rc = FX_OK;

    /* 3e. Full success withNULL resident + >16 controls -> hits lines 159-160, 220, 232 */
    assert(g_apps.entry(&g_s, 0u, &g_setup_pg, 1, &ent) == FX_OK);
    assert(g_pager_enabled >= 1);

    /* 4. fx_port_manage_modules: init fail (lines 338-339), acc->ready=1 (line 346), bind_page fail (line 354) */
    g_mods_init_rc = FX_BUDGET;
    assert(fx_port_manage_modules(NULL) == 0u);
    g_mods_init_rc = FX_OK;
    atomic_store(&g_acc.ready, 1u);
    g_bind_page_rc = FX_STATE;
    assert(fx_port_manage_modules(NULL) == 0u && g_mgr_acct_calls == 1);
    g_bind_page_rc = FX_OK;
    assert(fx_port_manage_modules(NULL) == 1u);

    for (uint32_t i = 0u; i < g_s.ui_count; ++i) free(g_s.ui[i]);
    free(g_s.ui);
    free(atomic_load(&g_s.management));
    puts("COV_PORT_COMMON_04_UI_PASS");
    return 0;
}
'''
        srcs = [
            COMMON / 'port_module_ui.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_cov04_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            (td / 'platform_port_profile.h').write_text(profile_hdr, encoding='utf-8', newline='\n')
            out = _build_and_run(td, 'cov_port_common_04_ui', srcs, harness, extra_inc=[td, COMMON])
            self.assertIn('COV_PORT_COMMON_04_UI_PASS', out)


if __name__ == '__main__':
    unittest.main()
