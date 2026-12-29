"""Stage-4 Port-Common host UI closure tests: port_about_ui.c, port_ptp_shell.c, port_module_ui.c.

Exercises the remaining uncovered callbacks, reader step/repaint/abort flows,
PTP lookup/session/operations wrappers, and port_module_ui.c module/apps/manager
UI orchestration directly on unmodified src/platform/common/ C translation units
under WSL/host GCC ASan+UBSan (using public fx_port_core_* accessors only so
tests remain compatible with Track C v3 opaque Core runtime).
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

COMMON = ROOT / 'src' / 'platform' / 'common'
TMP_ROOT = default_tmp_root()


def _build_and_run(
    td: Path,
    name: str,
    srcs: list[Path],
    harness: str,
    extra_inc: list[Path] | None = None,
) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    inc_flags: list[str] = []
    for inc in (extra_inc or []):
        inc_flags.extend(['-I', to_runner_path(inc)])
    inc_flags.extend([
        '-I', to_runner_path(COMMON),
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
    ])
    cmd = [
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        *inc_flags,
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


class Stage4PortCommonHostUiTests(unittest.TestCase):
    def test_port_about_ui_full_callbacks_reader_and_cas_race_asan(self) -> None:
        ensure_gcc_ready(self)
        profile_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
void abt_gui_lock(void *m);
void abt_gui_unlock(void *m);
void *abt_find_row(uint32_t id, void *parent);
void abt_mark_dirty(void *obj, uint32_t flag);
void abt_compositor_submit(void *ctx, uint32_t a, uint32_t b);
extern int g_abt_gui_mutex;
extern int g_abt_comp_ctx;
#define FX_TARGET_MODEL "CanaryCam"
#define FX_TARGET_VERSION "C 9.99"
#define FX_TARGET_BOOT_DRIVE 'A'
#define FX_TARGET_RECORD_IDENTITY 999u
#define FX_PORT_SETUP_PAGE_ID 638u
#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u
#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u
#define FX_PORT_STOCK_TEXT_COUNT 3204u
#define FX_PORT_STOCK_LANGUAGE_COUNT 29u
#define FX_PORT_GUI_MUTEX (&g_abt_gui_mutex)
#define FX_PORT_GUI_LOCK_FN abt_gui_lock
#define FX_PORT_GUI_UNLOCK_FN abt_gui_unlock
#define FX_PORT_GUI_FIND_ROW abt_find_row
#define FX_PORT_GUI_MARK_DIRTY abt_mark_dirty
#define FX_PORT_GUI_COMPOSITOR_SUBMIT abt_compositor_submit
#define FX_PORT_GUI_COMPOSITOR_CTX (&g_abt_comp_ctx)
#define FX_PORT_FONT_LOCK_FN 0u
#define FX_PORT_FONT_UNLOCK_FN 0u
#define FX_PORT_FONT_ENGINE_PTR 0u
#define FX_PORT_FONT_SELECT_FN 0u
#define FX_PORT_FONT_PREPARE_FN 0u
#define FX_PORT_FONT_FALLBACK_DATA 0u
#define FX_PORT_FONT_FALLBACK_BYTES 0u
#define FX_PORT_FONT_MEASURE_FN 0u
#define FX_PORT_FONT_SET_LAYOUT_FN 0u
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
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int g_abt_gui_mutex = 0;
int g_abt_comp_ctx = 0;

static FxPortState g_state;
static FxNativeMenu g_core_menu;
static FxNativeFont g_font_scope;
static FxTextRegions g_text_regions;
static FxNativePage *g_cur_page = NULL;
static int g_locks = 0, g_unlocks = 0, g_dirty_marks = 0, g_submits = 0;
static int g_attach = 0, g_detach = 0, g_bd_open = 0, g_bd_close = 0;
static int g_fail_text_prep = 0;
static int g_race_inject = 0;
static FxAboutState *g_race_winner = NULL;
static int g_fake_row_obj = 0;
static int g_draw_dispatches = 0;
static int g_surface_obj = 0, g_content_obj = 0;
static uint8_t g_title_obj[256];

void abt_gui_lock(void *m) { (void)m; ++g_locks; }
void abt_gui_unlock(void *m) { (void)m; ++g_unlocks; }
void *abt_find_row(uint32_t id, void *parent) { (void)id; (void)parent; return &g_fake_row_obj; }
void abt_mark_dirty(void *obj, uint32_t flag) { (void)obj; (void)flag; ++g_dirty_marks; }
void abt_compositor_submit(void *ctx, uint32_t a, uint32_t b) { (void)ctx; (void)a; (void)b; ++g_submits; }
static uint32_t abt_release_text(void *obj) { (void)obj; return 0u; }
static uint32_t abt_measure(void *obj, int16_t size[2]) {
    (void)obj;
    FxAboutState *ab = atomic_load(&g_state.about);
    uint32_t lines = 1u;
    if (ab) {
        for (uint32_t i = 0u; i < FX_TEXT_PAGE_UNITS && ab->work.text[i]; ++i)
            if (ab->work.text[i] == (uint16_t)'\n') ++lines;
    }
    size[0] = 180;
    size[1] = (int16_t)(lines * 24u);
    return 1u;
}
static void abt_bounds(void *obj, int16_t b[4]) { (void)obj; b[0]=0; b[1]=0; b[2]=200; b[3]=100; }
static uint32_t abt_draw_dispatch(void *obj, void *a, void *b) { (void)obj; (void)a; (void)b; ++g_draw_dispatches; return 0u; }
static uint32_t abt_draw_device(uint32_t n) { (void)n; return 1u; }
static void abt_draw_rect(uint32_t a, uint32_t b, uint32_t dev, void *clip) {
    (void)a; (void)b; (void)dev;
    int16_t r[4] = {0, 0, 100, 100};
    memcpy(clip, r, sizeof(r));
}
static uint32_t abt_draw_empty(const void *clip) { (void)clip; return 0u; }
static void *abt_draw_lookup(uint32_t id, void *surf) { (void)id; (void)surf; return &g_content_obj; }

static void *hal_current_page(void) { return g_cur_page; }

static FxNativeEvent g_nav[3] = {
    {0x298u, 0u, 0u, 0u},
    {0x297u, 0u, 0u, 0u},
    {0x3cau, 0u, 0u, 0u},
};
static uint8_t g_hdr[340];
static FxNativeRow g_dlg_rows[2];
static FxNativeDescriptor g_dlg_desc;
static FxNativeDialogStyle g_dlg_style;
static FxNativeUiReaderProfile g_rdr_prof = {.width = 720u, .height = 480u};
static FxPortHal g_hal;
static const FxPortBoardProfile g_board = {
    .model = FX_TARGET_MODEL, .version = FX_TARGET_VERSION,
    .record_identity = FX_TARGET_RECORD_IDENTITY,
    .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT,
    .setup_template_row_index = FX_PORT_SETUP_TEMPLATE_ROW_INDEX,
    .stock_text_count = FX_PORT_STOCK_TEXT_COUNT,
    .stock_language_count = FX_PORT_STOCK_LANGUAGE_COUNT,
    .menu_stay_selector = 0x749u,
    .gui_mutex = (uintptr_t)&g_abt_gui_mutex,
    .gui_lock_fn = (uintptr_t)abt_gui_lock,
    .gui_unlock_fn = (uintptr_t)abt_gui_unlock,
    .gui_find_row = (uintptr_t)abt_find_row,
    .gui_mark_dirty = (uintptr_t)abt_mark_dirty,
    .gui_compositor_submit = (uintptr_t)abt_compositor_submit,
    .gui_compositor_ctx = (uintptr_t)&g_abt_comp_ctx,
};
static const FxPortServicesV4 g_svc = { .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc), .hal = &g_hal, .board = &g_board };

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_core_menu; }
FxNativeFont *fx_port_core_font(FxPortState *s) { (void)s; return &g_font_scope; }
static FxTextRegion g_text_slots[4];
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_text_regions; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) {
    (void)s; return slot < 4u ? &g_text_slots[slot] : NULL;
}
uint32_t fx_port_about_text_base(void) { return FX_PORT_TEXT_BASE + 26u + FX_NATIVE_UI_TEXTS; }
void *fx_port_allocate(uint32_t bytes) {
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (g_race_inject && g_race_winner) {
        g_race_inject = 0;
        atomic_store_explicit(&g_state.about, g_race_winner, memory_order_release);
    }
    return p;
}
void fx_port_release(void *memory) { free(memory); }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *ctx) { (void)ctx; return 1u; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *row, uint64_t back) {
    (void)s;
    FxNativeMenuProfile pr = {
        .page = parent, .row = row, .navigation = g_nav,
        .terminal = 0x3cau, .back_event = 0x297u,
        .select_events = {0x298u, 0x29du, 0x2b1u, 0x2c0u},
        .stay = 0x749u, .back = back,
    };
    return pr;
}

FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxDemoScene *sc) {
    (void)d; (void)p; (void)sc; ++g_attach; return FX_OK;
}
void fx_native_display_detach(FxNativeDisplay *d) { (void)d; ++g_detach; }
FxResult fx_native_backdrop_open(FxNativePage *p) { (void)p; ++g_bd_open; return FX_OK; }
void fx_native_backdrop_close(FxNativePage *p) { (void)p; ++g_bd_close; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p; return FX_OK; }
FxResult fx_native_title_object(const FxNativeTitleProfile *t, FxNativePage *p, void **out) {
    (void)t; (void)p; if (out) *out = g_title_obj; return FX_OK;
}
FxResult fx_native_title_prepare(const FxNativeTitleProfile *t, FxNativePage *p) { (void)t; (void)p; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *t, FxNativePage *p, uint32_t r,
                                uint32_t l, uint32_t v, int e, FxNativeUi *u) {
    (void)t; (void)p; (void)r; (void)l; (void)v; (void)e; (void)u;
    return g_fail_text_prep ? FX_BUSY : FX_OK;
}
FxResult fx_native_reader_apply(const FxNativeUiReaderProfile *r, FxNativePage *p, const char *t, const char *b) {
    (void)r; (void)p; (void)t; (void)b; return FX_OK;
}
void fx_native_font_enter(FxNativeFont *f, const FxNativeFontProfile *p, const FxTextRegions *r, const void *req) {
    (void)f; (void)p; (void)r; (void)req;
}
uint32_t fx_native_font_line_metrics(FxNativeFont *f, const FxNativeFontProfile *p, uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)f; (void)p; (void)e; (void)l; (void)d; return 1u;
}
void fx_native_font_leave(FxNativeFont *f, const FxNativeFontProfile *p) { (void)f; (void)p; }

static uint32_t invoke_row_cb(FxNativeMenu *m, uint32_t row) {
    for (uint32_t i = 0u; i < FX_NATIVE_EVENTS; ++i) {
        if (m->handlers[row][i].event == 0x298u && m->handlers[row][i].callback) {
            return ((uint32_t (*)(void *))(uintptr_t)m->handlers[row][i].callback)(NULL);
        }
    }
    assert(0 && "missing row callback");
    return 0u;
}

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_core_menu, 0, sizeof(g_core_menu));
    memset(&g_text_regions, 0, sizeof(g_text_regions));
    memset(g_hdr, 0, sizeof(g_hdr));
    uint32_t bg_id = 30u, txt_id = 31u;
    memcpy(g_hdr + 4u, &bg_id, 4u);
    memcpy(g_hdr + 72u, &txt_id, 4u);
    memset(&g_dlg_desc, 0, sizeof(g_dlg_desc));
    g_dlg_desc.flags = UINT32_C(0x80000008);
    g_dlg_desc.header = (uintptr_t)g_hdr;
    g_dlg_desc.rows = (uintptr_t)g_dlg_rows;
    g_dlg_desc.count = 2u;
    g_dlg_style = (FxNativeDialogStyle){&g_dlg_desc, g_dlg_rows, 340u, 2u};
    memset(&g_hal, 0, sizeof(g_hal));
    int16_t tb[4] = {0, 0, 200, 100};
    memcpy(g_title_obj + 0xd0u, tb, sizeof(tb));
    g_rdr_prof.measure = (uintptr_t)abt_measure;
    g_rdr_prof.bounds = (uintptr_t)abt_bounds;
    g_rdr_prof.title.release_text = (uintptr_t)abt_release_text;
    g_hal.ui.dialog = NULL; /* force build failure first */
    g_hal.ui.reader = &g_rdr_prof;
    g_hal.ui.current_page = hal_current_page;
    g_hal.ui.menu_draw = (FxNativeMenuDrawProfile){
        .dirty = (uintptr_t)abt_mark_dirty,
        .dispatch = (uintptr_t)abt_draw_dispatch,
        .device = (uintptr_t)abt_draw_device,
        .rectangle = (uintptr_t)abt_draw_rect,
        .empty = (uintptr_t)abt_draw_empty,
        .lookup = (uintptr_t)abt_draw_lookup,
        .modal_id = 30u,
    };

    g_state.setup.header = (uintptr_t)g_hdr;
    g_state.setup.rows = (uintptr_t)g_state.rows;
    g_state.setup.count = FX_PORT_SETUP_STOCK_ROW_COUNT;
    g_core_menu.page.identity = (FX_PORT_FENESTRA_ID << 16) | 2u;
    g_core_menu.page.descriptor = (uintptr_t)&g_state.setup;

    /* 1. NULL state + fx_about_build_pages failure path (L47-48) */
    assert(fx_port_about_ensure(NULL) == NULL);
    assert(fx_port_about_ensure(&g_state) == NULL);
    g_hal.ui.dialog = &g_dlg_style;

    /* 2. Build real FxAboutState and test CAS-loser path (L53-54) */
    FxAboutState *ab = fx_port_about_ensure(&g_state);
    assert(ab != NULL && atomic_load(&ab->initialized) == 1u);
    atomic_store(&g_state.about, NULL);
    g_race_winner = ab;
    g_race_inject = 1;
    assert(fx_port_about_ensure(&g_state) == ab); /* allocates loser, loses CAS, frees loser, returns ab */

    /* 3. Invoke all 4 doc selector rows (Fenestra=0, Port=2, License=4, Credits=5) and verify author rows (1,3) return 0 without easter egg */
    const uint32_t doc_rows[4][2] = {
        {0u, FX_ABOUT_DOC_FENESTRA},
        {2u, FX_ABOUT_DOC_PORT},
        {4u, FX_ABOUT_DOC_LICENSE},
        {5u, FX_ABOUT_DOC_CREDITS},
    };
    for (uint32_t i = 0u; i < 4u; ++i) {
        assert(invoke_row_cb(&ab->menu, doc_rows[i][0]) == 1u);
        assert(ab->doc_kind == doc_rows[i][1] && ab->pending == 1u);
    }
    assert(invoke_row_cb(&ab->menu, 1u) == 0u);
    assert(invoke_row_cb(&ab->menu, 3u) == 0u);
    /* Select LICENSE (long multi-page text so reader next/prev step succeeds!) */
    assert(invoke_row_cb(&ab->menu, 4u) == 1u);
    assert(ab->doc_bytes > 0u);

    /* 4. Invoke about_page_opened (L72-79) & about_page_closed (L81-88) */
    uint32_t (*menu_open)(void *) = (uint32_t (*)(void *))(uintptr_t)ab->menu.callbacks[0];
    uint32_t (*menu_close)(void *) = (uint32_t (*)(void *))(uintptr_t)ab->menu.callbacks[1];
    assert(menu_open(&ab->menu.page) == 1u && g_attach == 1);
    assert(menu_close(&ab->menu.page) == 1u && g_detach == 1);

    /* 5. Invoke about_reader_opened (L90-101) */
    uint32_t (*rdr_open)(void *) = (uint32_t (*)(void *))(uintptr_t)ab->reader.callbacks[0];
    uint32_t (*rdr_close)(void *) = (uint32_t (*)(void *))(uintptr_t)ab->reader.callbacks[1];
    assert(rdr_open(&ab->reader.page) == 1u && g_bd_open == 1);
    assert(g_locks == 1 && g_unlocks == 1);

    /* 6. Invoke about_reader_next & about_reader_prev (L108-147):
     *    Force a multi-page doc by ensuring doc_bytes > next so step(1) and step(0) advance & repaint! */
    g_cur_page = &ab->reader.page;
    ab->reader.page.surface = (uintptr_t)&g_surface_obj;
    ab->reader.page.content = (uintptr_t)&g_content_obj;
    /* Make doc_buf long enough to span >=2 pages at 720x480 */
    memset(ab->doc_buf, 'A', sizeof(ab->doc_buf) - 1u);
    for (uint32_t i = 40u; i < sizeof(ab->doc_buf) - 2u; i += 41u) ab->doc_buf[i] = '\n';
    ab->doc_buf[sizeof(ab->doc_buf) - 1u] = '\0';
    ab->doc_bytes = (uint32_t)sizeof(ab->doc_buf) - 1u;
    ab->offset = 0u;
    ab->history_len = 0u;
    ab->pending = 1u;
    assert(fx_about_reader_refresh(ab, &g_rdr_prof) == FX_OK);
    assert(ab->next > ab->offset && ab->next < ab->doc_bytes);

    /* Next page: full repaint + compositor submit */
    assert(invoke_row_cb(&ab->reader, 1u) == 1u);
    assert(g_dirty_marks >= 2 && g_draw_dispatches >= 1 && g_submits == 1);

    /* Prev page with text_prepare failure -> aborts repaint cleanly (L127-128) */
    g_fail_text_prep = 1;
    assert(invoke_row_cb(&ab->reader, 0u) == 1u);
    assert(g_submits == 1);
    g_fail_text_prep = 0;

    /* Next again then Prev cleanly */
    assert(invoke_row_cb(&ab->reader, 1u) == 1u);
    assert(invoke_row_cb(&ab->reader, 0u) == 1u);
    assert(g_submits == 3 && g_locks == g_unlocks);

    /* 7. Invoke about_reader_closed (L103-106) */
    assert(rdr_close(&ab->reader.page) == 1u && g_bd_close == 1);

    free(ab);
    puts("PORT_ABOUT_UI_FULL_CLOSURE_PASS");
    return 0;
}
'''
        srcs = [
            COMMON / 'port_about_ui.c',
            ROOT / 'src' / 'native_menu.c',
            ROOT / 'src' / 'text_page.c',
            ROOT / 'src' / 'text_regions.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_pabt_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            inc = td / 'inc'
            inc.mkdir()
            (inc / 'platform_port_profile.h').write_text(profile_hdr, encoding='ascii', newline='\n')
            out = _build_and_run(td, 'port_about_ui_full', srcs, harness, extra_inc=[inc])
            self.assertIn('PORT_ABOUT_UI_FULL_CLOSURE_PASS', out)

    def test_port_ptp_shell_remaining_wrappers_asan(self) -> None:
        ensure_gcc_ready(self)
        profile_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
#define FX_TARGET_MODEL "CanaryCam"
#define FX_TARGET_VERSION "C 9.99"
#define FX_TARGET_BOOT_DRIVE 'A'
#define FX_TARGET_RECORD_IDENTITY 999u
#define FX_TARGET_BOOT_FLAG_PATH "A:\\BOOT.FLG"
#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\S0.BIN"
#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\S1.BIN"
#define FX_PORT_SETUP_PAGE_ID 638u
#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u
#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u
#define FX_PORT_STOCK_TEXT_COUNT 3204u
#define FX_PORT_STOCK_LANGUAGE_COUNT 29u
#define FX_PORT_PTP_VERSION_CODE 0x01000000u
#define FX_PORT_CARD_READ 0u
#define FX_PORT_CARD_WRITE 0u
#define FX_PORT_CARD_CLOSE 0u
#define FX_PORT_CARD_OPEN 0u
#define FX_PORT_CARD_UNLINK 0u
#define FX_PORT_CARD_DIR_OPEN 0u
#define FX_PORT_CARD_DIR_NEXT 0u
#define FX_PORT_CARD_RENAME 0u
#endif
'''
        harness = r'''
#include "port_state.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static FxNativePtpDescriptor g_desc = {0};
static uint32_t g_last_sess = 0u;
static FxPortHal g_hal = {0};
static const FxPortBoardProfile g_board = {0};

const FxPortServicesV4 *fx_core_services(void) { return NULL; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return NULL; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return NULL; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return NULL; }
void *fx_port_allocate(uint32_t b) { (void)b; return NULL; }
void fx_port_release(void *p) { (void)p; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; return -1; }
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; return 1u; }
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
void fx_port_observation_cancel(FxPortState *s, uint32_t r) { (void)s;(void)r; }
int fx_port_observation_quiesced(FxPortState *s) { (void)s; return 1; }
uint32_t fx_port_observation_request(FxPortState *s, const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) {
    (void)s;(void)i;(void)b;(void)o;(void)c; return FX_PTP_UNSUPPORTED;
}
FxPtp *fx_port_menu_ptp(void) { return NULL; }
int fx_port_menu_ptp_active(void) { return 0; }
uint64_t fx_port_menu_observation_disconnect_epoch(int b) { (void)b; return 1u; }
void fx_linux_tick(uint64_t s, uint32_t g, int e) { (void)s; (void)g; (void)e; }
void fx_linux_revoke(void) {}
int fx_linux_quiesced(void) { return 1; }
int fx_rtos_quiesced(void) { return 1; }
uint32_t fx_rtos_debug(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) { (void)i;(void)b;(void)o;(void)c; return FX_PTP_UNSUPPORTED; }
uint32_t fx_linux_request(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) { (void)i;(void)b;(void)o;(void)c; return FX_PTP_UNSUPPORTED; }
const FxNativePtpDescriptor *fx_native_ptp_lookup(uint32_t op) { return op == 0x9999u ? &g_desc : NULL; }
void fx_native_ptp_session(uint32_t session) { g_last_sess = session; }
uint32_t fx_native_ptp_operations(uint8_t *out, uint32_t cap, const uint8_t *ops) {
    (void)out; (void)cap; (void)ops; return 42u;
}

int main(void) {
    assert(fx_port_ptp_lookup(0x9999u) == &g_desc);
    assert(fx_port_ptp_lookup(0x1111u) == NULL);
    fx_port_ptp_session(77u);
    assert(g_last_sess == 77u);
    uint8_t out[32], ops[8] = {0};
    assert(fx_port_ptp_operations(out, sizeof(out), ops) == 42u);
    puts("PORT_PTP_WRAPPERS_PASS");
    return 0;
}
'''
        srcs = [COMMON / 'port_ptp_shell.c', ROOT / 'src' / 'ptp.c', ROOT / 'src' / 'memory.c']
        with tempfile.TemporaryDirectory(prefix='fx_s4_pptp_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            inc = td / 'inc'
            inc.mkdir()
            (inc / 'platform_port_profile.h').write_text(profile_hdr, encoding='ascii', newline='\n')
            out = _build_and_run(td, 'port_ptp_wrappers', srcs, harness, extra_inc=[inc])
            self.assertIn('PORT_PTP_WRAPPERS_PASS', out)

    def test_port_module_ui_host_orchestration_asan(self) -> None:
        ensure_gcc_ready(self)
        profile_hdr = r'''
#ifndef FX_PLATFORM_PORT_PROFILE_H
#define FX_PLATFORM_PORT_PROFILE_H
#include <stdint.h>
void mui_gui_lock(void *m);
void mui_gui_unlock(void *m);
void *mui_find_row(uint32_t id, void *parent);
void mui_mark_dirty(void *obj, uint32_t flag);
void *mui_row_child(void *row, uint32_t child_id);
void mui_compositor_submit(void *ctx, uint32_t a, uint32_t b);
extern int g_mui_mutex;
extern int g_mui_comp;
#define FX_TARGET_MODEL "CanaryCam"
#define FX_TARGET_VERSION "C 9.99"
#define FX_TARGET_BOOT_DRIVE 'A'
#define FX_TARGET_RECORD_IDENTITY 999u
#define FX_PORT_SETUP_PAGE_ID 638u
#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u
#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u
#define FX_PORT_STOCK_TEXT_COUNT 3204u
#define FX_PORT_STOCK_LANGUAGE_COUNT 29u
#define FX_PORT_GUI_MUTEX (&g_mui_mutex)
#define FX_PORT_GUI_LOCK_FN mui_gui_lock
#define FX_PORT_GUI_UNLOCK_FN mui_gui_unlock
#define FX_PORT_GUI_FIND_ROW mui_find_row
#define FX_PORT_GUI_MARK_DIRTY mui_mark_dirty
#define FX_PORT_GUI_ROW_CHILD mui_row_child
#define FX_PORT_GUI_VALUE_CHILD_ID 2u
#define FX_PORT_GUI_COMPOSITOR_SUBMIT mui_compositor_submit
#define FX_PORT_GUI_COMPOSITOR_CTX (&g_mui_comp)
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
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int g_mui_mutex = 0;
int g_mui_comp = 0;

static FxPortState g_state;
static FxNativeMenu g_core_menu;
static FxNativeUiDispatch g_ui_disp;
static FxNativeUiSpace g_ui_space;
static FxStartupService g_startup;
static FxSharedAccounts g_accounts;
static FxCapacityRegistry g_cap_reg;
static FxNativeApps g_apps_storage;
static FxNativePage g_stock_setup_page;
static FxNativePage *g_cur_page = NULL;
static FxNativeUi *g_found_ui = NULL;
static FxNativeApps *g_apps_dom = NULL;
static int g_ui_ready = 0;
static int g_nav_dest = 0;
static int g_dirty = 0, g_submits = 0, g_draws = 0, g_row_obj = 0, g_val_obj = 0;
static int g_apps_nav_dest = 0;
static int g_retire_dest = 0;
static uint32_t g_recover_changed = 0u;
static FxResult g_recover_rc = FX_EMPTY;
static int g_mgr_ready_calls = 0;
static int g_mgr_open_calls = 0;
static int g_worker_actions = 0;

void mui_gui_lock(void *m) { (void)m; }
void mui_gui_unlock(void *m) { (void)m; }
void *mui_find_row(uint32_t id, void *parent) { (void)id; (void)parent; return &g_row_obj; }
void mui_mark_dirty(void *obj, uint32_t flag) { (void)obj; (void)flag; ++g_dirty; }
void *mui_row_child(void *row, uint32_t child_id) { (void)row; (void)child_id; return &g_val_obj; }
void mui_compositor_submit(void *ctx, uint32_t a, uint32_t b) { (void)ctx; (void)a; (void)b; ++g_submits; }
static void *hal_cur_page(void) { return g_cur_page; }

static FxNativeEvent g_nav[3] = {{0x298u, 0, 0, 0}, {0x297u, 0, 0, 0}, {0x3cau, 0, 0, 0}};
static FxPortHal g_hal;
static const FxPortBoardProfile g_board = {
    .model = FX_TARGET_MODEL, .version = FX_TARGET_VERSION,
    .record_identity = FX_TARGET_RECORD_IDENTITY,
    .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT,
    .setup_template_row_index = FX_PORT_SETUP_TEMPLATE_ROW_INDEX,
    .stock_text_count = FX_PORT_STOCK_TEXT_COUNT,
    .stock_language_count = FX_PORT_STOCK_LANGUAGE_COUNT,
    .gui_mutex = (uintptr_t)&g_mui_mutex,
    .gui_lock_fn = (uintptr_t)mui_gui_lock,
    .gui_unlock_fn = (uintptr_t)mui_gui_unlock,
    .gui_find_row = (uintptr_t)mui_find_row,
    .gui_mark_dirty = (uintptr_t)mui_mark_dirty,
    .gui_row_child = (uintptr_t)mui_row_child,
    .gui_value_child_id = FX_PORT_GUI_VALUE_CHILD_ID,
    .gui_compositor_submit = (uintptr_t)mui_compositor_submit,
    .gui_compositor_ctx = (uintptr_t)&g_mui_comp,
};

/* Public Port/HAL accessors (opaque Core ABI v4 compatible) */
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
int fx_port_menu_ui_ready(void) { return g_ui_ready; }
FxNativePage *fx_port_stock_page(uint32_t g, uint32_t id) { (void)g; (void)id; return &g_stock_setup_page; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_core_menu; }
FxNativeUiDispatch *fx_port_core_ui_dispatch(FxPortState *s) { (void)s; return &g_ui_disp; }
FxNativeUiSpace *fx_port_core_ui_space(FxPortState *s) { (void)s; return &g_ui_space; }
FxStartupService *fx_port_core_startup(FxPortState *s) { (void)s; return &g_startup; }
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { (void)s; return &g_accounts; }
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) { (void)s; return &g_cap_reg; }
FxNativeApps *fx_port_core_apps_storage(FxPortState *s) { (void)s; return &g_apps_storage; }
uint32_t fx_port_ui_text_base(void) { return FX_PORT_TEXT_BASE + 26u; }
uint32_t fx_port_module_text_base(void) { return FX_PORT_TEXT_BASE + 26u + FX_NATIVE_UI_TEXTS + FX_ABOUT_TEXT_COUNT; }
void *fx_port_allocate(uint32_t bytes) { return calloc(1u, bytes ? bytes : 1u); }
void fx_port_release(void *p) { free(p); }
void *fx_port_map_allocate(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 1u); }
void fx_port_map_release(void *c, void *p) { (void)c; free(p); }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *p) { (void)p; return 1u; }
int fx_port_text_ensure(FxPortState *s, uint32_t req) { (void)s; (void)req; return 1; }
uint64_t fx_port_menu_navigate(uint32_t dest) { g_nav_dest = (int)dest; return 1u; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *row, uint64_t back) {
    (void)s;
    FxNativeMenuProfile pr = {
        .page = parent, .row = row, .navigation = g_nav,
        .terminal = 0x3cau, .back_event = 0x297u,
        .select_events = {0x298u, 0x29du, 0x2b1u, 0x2c0u},
        .stay = 0x749u, .back = back,
    };
    return pr;
}

/* Controlled Core UI/Apps/Manager stubs matching exact header prototypes */
FxNativeApps *fx_native_apps_domain(void) { return g_apps_dom; }
FxResult fx_native_apps_prepare_navigation(FxNativeApps *a, const FxNativePage *p, uint32_t *dest) {
    (void)a; (void)p;
    if (g_apps_nav_dest) { *dest = (uint32_t)g_apps_nav_dest; return FX_OK; }
    *dest = 0u; return FX_EMPTY;
}
FxResult fx_native_apps_init(FxNativeApps *a, const FxNativeMenuProfile *pr, const uintptr_t cb[5],
                             void *ctx, void *(*alloc)(uint32_t), uint32_t (*cnt)(void *),
                             FxResult (*ent)(void *, uint32_t, const FxNativePage *, int, FxNativeAppEntry *),
                             FxResult (*act)(void *, uint32_t),
                             uint32_t t0, uint32_t t1, uint32_t t2, uint32_t t3, uint32_t t4, uint32_t t5, uint32_t t6) {
    (void)pr;(void)cb;(void)t0;(void)t1;(void)t2;(void)t3;(void)t4;(void)t5;(void)t6;(void)alloc;
    a->context = ctx; a->count = cnt; a->entry = ent; a->action = act;
    return FX_OK;
}
void fx_native_apps_account_retained(FxNativeApps *a) { (void)a; }
FxNativePage *fx_native_apps_page(FxNativeApps *a, uint32_t page) { (void)a; (void)page; return &g_core_menu.page; }
FxNativeUi *fx_native_ui_find_page(uint32_t id) { (void)id; return g_found_ui; }
FxResult fx_native_ui_retirement_target(FxNativeUi *u, uint32_t id, uint32_t *dest) {
    (void)u; (void)id;
    if (g_retire_dest) { *dest = (uint32_t)g_retire_dest; return FX_OK; }
    *dest = 0u; return FX_EMPTY;
}
FxResult fx_native_ui_prepare_navigation(FxNativeUi *u, const FxNativePage *p, uint32_t *dest) {
    (void)u; (void)p; *dest = 0u; return FX_EMPTY;
}
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxResult fx_native_ui_recover_values(FxNativeUi *u, uint32_t id, uint32_t *ch) {
    (void)u; (void)id; *ch = g_recover_changed; return g_recover_rc;
}
int fx_native_ui_row_visible(const FxNativeUi *u, uint32_t p, uint32_t r) { (void)u;(void)p;(void)r; return 1; }
int fx_native_ui_row_submenu(const FxNativeUi *u, uint32_t r) { (void)u;(void)r; return 0; }
uint32_t fx_native_ui_value(FxNativeUi *u, uint32_t r, int *en) { (void)u;(void)r; *en = 1; return 100u; }
FxResult fx_native_row_visibility(const FxNativeVisibilityProfile *p, FxNativePage *pg, uint32_t r, int v) { (void)p;(void)pg;(void)r;(void)v; return FX_OK; }
FxResult fx_native_row_arrow(const FxNativeVisibilityProfile *p, FxNativePage *pg, uint32_t r, int v) { (void)p;(void)pg;(void)r;(void)v; return FX_OK; }
FxResult fx_native_row_value_visibility(const FxNativeVisibilityProfile *p, FxNativePage *pg, uint32_t r, int v) { (void)p;(void)pg;(void)r;(void)v; return FX_OK; }
FxResult fx_native_ui_order_page(FxNativeUi *u, FxNativePage *pg) { (void)u;(void)pg; return FX_OK; }
FxResult fx_native_row_reflow(const FxNativeLayoutProfile *p, FxNativePage *pg) { (void)p;(void)pg; return FX_OK; }
uint32_t fx_native_ui_repaint_rows(const FxNativeUi *u, const FxNativePage *pg, uint32_t ch) { (void)u;(void)pg;(void)ch; return UINT32_MAX; }
FxResult fx_native_title_prepare(const FxNativeTitleProfile *t, FxNativePage *pg) { (void)t;(void)pg; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *t, FxNativePage *pg, uint32_t r, uint32_t l, uint32_t v, int e, FxNativeUi *u) {
    (void)t;(void)pg;(void)r;(void)l;(void)v;(void)e;(void)u; return FX_OK;
}
FxResult fx_native_menu_restore(const FxNativePage *p) { (void)p; return FX_OK; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p; return FX_OK; }
FxResult fx_native_menu_draw(const FxNativeMenuDrawProfile *p, const FxNativePage *pg) { (void)p;(void)pg; ++g_draws; return FX_OK; }
FxResult fx_native_ui_presented(FxNativeUi *u, uint32_t rev) { (void)u;(void)rev; return FX_OK; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return FX_RESIDENT_RUNNING; }
const char *fx_resident_identity(const FxResident *r) { (void)r; return "mod.res"; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return FX_PORT_WORKER_ACTIVE; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w; return "mod.wrk"; }
FxResult fx_port_worker_action(FxPortModuleWorker *w, uint32_t a) { (void)w;(void)a; ++g_worker_actions; return FX_OK; }
void fx_module_manager_ready(FxModuleManager *m) { (void)m; ++g_mgr_ready_calls; }
FxResult fx_module_manager_account(FxModuleManager *m, FxAllocationObserver a, FxAllocationObserver b) { (void)m;(void)a;(void)b; return FX_OK; }
FxResult fx_native_ui_space_init(FxNativeUiSpace *sp, FxNativeUiDispatch *d, FxIndexMemory m, void *c,
                                 FxResult (*t)(void *, uint32_t), uint32_t a, uint32_t b, uint32_t e, uint32_t f, uint32_t g) {
    (void)sp;(void)d;(void)m;(void)c;(void)a;(void)b;(void)e;(void)f;(void)g;
    return t(c, 100u);
}
FxResult fx_native_ui_space_take(FxNativeUiSpace *sp, uint32_t pages, uint32_t *phys) { (void)sp;(void)pages; *phys = 0x7100u; return FX_OK; }
void fx_native_ui_space_rollback(FxNativeUiSpace *sp, uint32_t p, uint32_t n) { (void)sp;(void)p;(void)n; }
FxResult fx_native_ui_pager_enable(FxNativeUi *u, FxNativeUiSpace *sp) { (void)u;(void)sp; return FX_OK; }
int fx_native_ui_pager_text(FxNativeUiSpace *sp, uint32_t id, const uint16_t **t, uint32_t *b) { (void)sp;(void)id;(void)t;(void)b; return 0; }
FxResult fx_ui_presence(FxPlatformOwner *o, uint32_t *c, int *v) { (void)o; *c = 2u; *v = 1; return FX_OK; }
FxResult fx_native_ui_init(FxNativeUi *u, FxPlatformOwner *o, const FxNativeMenuProfile *p, void *(*a)(uint32_t),
                           uint32_t pb, uint32_t tb, uint32_t rb, const uintptr_t at[FX_UI_CONTROLS],
                           const uintptr_t ot[FX_UI_OPTIONS], const uintptr_t cb[5]) {
    (void)p;(void)a;(void)rb;(void)at;(void)ot;(void)cb;
    u->owner = o; u->page_base = pb; u->text_base = tb;
    u->contribution_title[0] = 'M'; u->contribution_title[1] = 0;
    return FX_OK;
}
void fx_native_ui_identity(FxNativeUi *u, const char *id) { (void)u;(void)id; }
FxNativePage *fx_native_ui_page(FxNativeUi *u, uint32_t p) { (void)u;(void)p; return &g_core_menu.page; }
int fx_native_ui_root_visible(FxNativeUi *u) { (void)u; return 1; }
int fx_native_ui_text(FxNativeUi *u, uint32_t id, const uint16_t **t, uint32_t *b) {
    (void)u;(void)id; static const uint16_t s[] = u"Hi"; *t = s; *b = 4u; return 1;
}
uint32_t fx_native_ui_page_close(void *p) { (void)p; return 1u; }
void fx_native_ui_capture_task(void) {}
const uintptr_t *fx_native_ui_actions_table(void) { static const uintptr_t t[FX_UI_CONTROLS] = {0}; return t; }
const uintptr_t *fx_native_ui_options_table(void) { static const uintptr_t t[FX_UI_OPTIONS] = {0}; return t; }
FxResult fx_ui_dispatch_register(FxNativeUiDispatch *d, FxPlatformOwner *o) { (void)d;(void)o; return FX_OK; }
FxResult fx_ui_dispatch_bind_page(FxNativeUiDispatch *d, FxNativeUi *u) { (void)d;(void)u; return FX_OK; }
const FxPlatform *fx_platform_target(void) { static FxPlatform p = {0}; return &p; }
FxResult fx_native_modules_init(FxNativeModules *m, const FxPlatform *p, const FxNativeMenuProfile *pr,
                                void *(*a)(uint32_t), uint32_t tb, uint32_t rb, const uintptr_t cb[5], int act) {
    (void)m;(void)p;(void)pr;(void)a;(void)tb;(void)rb;(void)cb;(void)act; return FX_OK;
}
FxResult fx_native_modules_open(FxNativeModules *m) { (void)m; ++g_mgr_open_calls; return FX_OK; }
int fx_service_name(const char *s, uint32_t max, int allow) { (void)s;(void)max;(void)allow; return 1; }
FxBindingLease *fx_binding_store_lease_at(const FxBindingStore *s, uint32_t i) { (void)s;(void)i; return NULL; }
const FxNamedBinding *fx_platform_binding(const FxPlatformOwner *o, uint32_t i) { (void)o;(void)i; return NULL; }

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_hal, 0, sizeof(g_hal));
    g_hal.ui.current_page = hal_cur_page;

    /* 1. Detached gates return FX_EMPTY */
    assert(fx_native_apps_flush_native() == FX_EMPTY);
    FxPlatformOwner owner = {0};
    memset(&owner, 0, sizeof(owner));
    owner.phase = FX_OWNER_RUNNING;
    assert(fx_native_ui_flush_owner(&owner) == FX_EMPTY);

    /* 2. Attached apps flush with navigation destination */
    g_ui_ready = 1;
    g_apps_nav_dest = 0x7100;
    assert(fx_native_apps_flush_native() == FX_OK && g_nav_dest == 0x7100);
    g_apps_nav_dest = 0;
    assert(fx_native_apps_flush_native() == FX_EMPTY);

    /* 3. fx_native_ui_flush_owner: retirement redirect + full title/structure/row repaint */
    FxNativeUi fake_ui;
    memset(&fake_ui, 0, sizeof(fake_ui));
    fake_ui.owner = &owner;
    fake_ui.revision = 5u;
    FxNativeDescriptor desc = {0};
    FxNativeRow rows[2] = {{{1u,0,0,0,0,0,0x8001u,0,0,0,0}}, {{2u,0,0,0,0,0,0x8002u,0,0,0,0}}};
    desc.rows = (uintptr_t)rows;
    desc.count = 2u;
    FxNativePage page = {0};
    page.identity = (0x7100u << 16) | 2u;
    page.descriptor = (uintptr_t)&desc;
    g_cur_page = &page;
    g_found_ui = &fake_ui;

    g_retire_dest = 0x7000;
    assert(fx_native_ui_flush_owner(&owner) == FX_OK && g_nav_dest == 0x7000);
    g_retire_dest = 0;

    g_recover_rc = FX_OK;
    g_recover_changed = FX_NATIVE_UI_TITLE | FX_NATIVE_UI_STRUCTURE;
    assert(fx_native_ui_flush_owner(&owner) == FX_OK);
    assert(g_dirty >= 4 && g_draws == 1 && g_submits == 1);

    /* 4. Apps page + apps_count / apps_entry / instance_ui + apps_action + module text */
    FxPlatformOwner *owners[1] = {&owner};
    FxResident *residents[1] = {(FxResident *)(uintptr_t)0x1000};
    FxPortModuleWorker *workers[1] = {(FxPortModuleWorker *)(uintptr_t)0x2000};
    g_state.owners = owners;
    g_state.residents = residents;
    g_state.workers = workers;
    g_state.capacity = 2u;
    atomic_store(&g_state.modules, 1u);
    atomic_store(&g_state.phase, 2u);

    FxNativePage *ap = fx_port_apps_page(&g_state, 0u);
    assert(ap != NULL);
    /* Phase 0 (idle) and phase 3 (loader error) hide apps; phase 1 (tiered Phase B streaming) and phase 2 (done) expose published modules */
    atomic_store(&g_state.phase, 0u);
    assert(g_apps_storage.count(&g_state) == 0u);
    atomic_store(&g_state.phase, 3u);
    assert(g_apps_storage.count(&g_state) == 0u);
    atomic_store(&g_state.phase, 1u);
    assert(g_apps_storage.count(&g_state) == 1u);
    atomic_store(&g_state.phase, 2u);
    assert(g_apps_storage.count(&g_state) == 1u);
    FxNativeAppEntry ent = {0};
    assert(g_apps_storage.entry(&g_state, 0u, &g_stock_setup_page, 1, &ent) == FX_OK);
    assert(ent.page == 0x7100u && g_state.ui_count == 1u);
    /* Second call hits cached owner->native_ui branch */
    assert(g_apps_storage.entry(&g_state, 0u, &g_stock_setup_page, 0, &ent) == FX_OK);
    assert(g_apps_storage.action(&g_state, 0u) == FX_OK && g_worker_actions == 1);

    /* 5. fx_port_module_text for regular text and contribution_title */
    const uint16_t *txt = NULL;
    uint32_t tbytes = 0u;
    uint32_t mb = fx_port_module_text_base();
    assert(fx_port_module_text(&g_state, 10u, &txt, &tbytes) == 0);
    assert(fx_port_module_text(&g_state, mb, &txt, &tbytes) == 1 && tbytes == 4u);
    assert(fx_port_module_text(&g_state, mb + FX_NATIVE_UI_TEXTS, &txt, &tbytes) == 1 && tbytes == 2u);

    /* 6. fx_port_manage_modules + fx_port_module_ui(UINT32_MAX, 0) */
    assert(fx_port_manage_modules(NULL) == 1u && g_mgr_open_calls == 1);
    assert(fx_port_module_ui(UINT32_MAX, 0) != NULL && g_mgr_ready_calls == 1);
    assert(fx_port_module_ui(0u, 0) == g_state.ui[0]);
    assert(fx_port_module_ui(99u, 0) == NULL);

    /* Cleanup heap allocations created by port_module_ui */
    for (uint32_t i = 0u; i < g_state.ui_count; ++i) free(g_state.ui[i]);
    free(g_state.ui);
    free(atomic_load(&g_state.management));
    puts("PORT_MODULE_UI_HOST_PASS");
    return 0;
}
'''
        srcs = [
            COMMON / 'port_module_ui.c',
            ROOT / 'src' / 'accounting.c',
            ROOT / 'src' / 'capacity.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_pmui_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            inc = td / 'inc'
            inc.mkdir()
            (inc / 'platform_port_profile.h').write_text(profile_hdr, encoding='ascii', newline='\n')
            out = _build_and_run(td, 'port_module_ui_host', srcs, harness, extra_inc=[inc])
            self.assertIn('PORT_MODULE_UI_HOST_PASS', out)


if __name__ == '__main__':
    unittest.main()
