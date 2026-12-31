"""Regression tests for Phase-2A Critical R544 fixes & Wave-5 v4 About/IPC AArch64 contracts."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


def _find_tool(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def _nm_symbols(nm: str, elf: Path) -> dict[str, int]:
    out = subprocess.check_output([nm, '-n', str(elf)], text=True)
    syms: dict[str, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            syms[parts[2]] = int(parts[0], 16)
    return syms


V4_ABOUT_DRIVER_C = r"""
#include "port_state.h"
#include "fenestra_memory.h"
#include <stdint.h>

static FxPortState g_state;
static FxNativeMenu g_core_menu;
static FxNativeFont g_font;
static FxTextRegions g_regions;
static FxTextRegion g_slots[4];
static uint8_t g_heap[131072];
static uint32_t g_heap_off = 0u;
static uint32_t g_alloc_calls = 0u;
static FxNativeEvent g_nav[3] = {{0x298u, 0u, 0u, 0u}, {0x297u, 0u, 0u, 0u}, {0x3cau, 0u, 0u, 0u}};
static uint8_t g_hdr[340];
static FxNativeRow g_dlg_rows[2];
static FxNativeDescriptor g_dlg_desc;
static FxNativeDialogStyle g_dlg_style;
static FxNativeUiReaderProfile g_rdr_prof = {.width = 720u, .height = 480u};
static FxNativeFontProfile g_font_prof = {0};
static FxPortHal g_hal;
static FxPortBoardProfile g_board;
static FxPortServicesV4 g_svc;

static uint32_t g_fen_egg_opens = 0u, g_fen_egg_closes = 0u;
static uint32_t g_port_egg_opens = 0u, g_port_egg_closes = 0u;
static void *g_last_fen_ctx = 0, *g_last_port_ctx = 0;
static uint32_t g_fen_cookie = 0x1111u, g_port_cookie = 0x2222u;

static void fen_egg_open(void *ctx) { ++g_fen_egg_opens; g_last_fen_ctx = ctx; }
static void fen_egg_close(void *ctx) { ++g_fen_egg_closes; g_last_fen_ctx = ctx; }
static void port_egg_open(void *ctx) { ++g_port_egg_opens; g_last_port_ctx = ctx; }
static void port_egg_close(void *ctx) { ++g_port_egg_closes; g_last_port_ctx = ctx; }

static const FxAboutEasterEgg g_fen_egg = {
    .title = "Secret Fenestra",
    .body = "Hidden Fenestra message for AArch64 Unicorn test.",
    .on_open = fen_egg_open,
    .on_close = fen_egg_close,
    .ctx = &g_fen_cookie,
};

static const FxAboutEasterEgg g_port_egg = {
    .title = "Secret Port",
    .body = "Hidden Port Author message via board.about.easter_egg.",
    .on_open = port_egg_open,
    .on_close = port_egg_close,
    .ctx = &g_port_cookie,
};

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_core_menu; }
FxNativeFont *fx_port_core_font(FxPortState *s) { (void)s; return &g_font; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_regions; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) {
    (void)s; return slot < 4u ? &g_slots[slot] : 0;
}
uint32_t fx_port_about_text_base(void) { return FX_PORT_TEXT_BASE + 26u + FX_NATIVE_UI_TEXTS; }
void *fx_port_allocate(uint32_t bytes) {
    uint32_t aligned = (g_heap_off + 63u) & ~63u;
    if (aligned + bytes > sizeof(g_heap)) return 0;
    g_heap_off = aligned + bytes;
    ++g_alloc_calls;
    return &g_heap[aligned];
}
void fx_port_release(void *memory) { (void)memory; }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *ctx) { (void)ctx; return 1u; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *row, uint64_t back) {
    (void)s;
    return (FxNativeMenuProfile){
        .page = parent, .row = row, .navigation = g_nav,
        .terminal = 0x3cau, .back_event = 0x297u,
        .select_events = {0x298u, 0x29du, 0x2b1u, 0x2c0u},
        .stay = 0x749u, .back = back,
    };
}
FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxDemoScene *sc) { (void)d;(void)p;(void)sc; return FX_OK; }
void fx_native_display_detach(FxNativeDisplay *d) { (void)d; }
FxResult fx_native_backdrop_open(FxNativePage *p) { (void)p; return FX_OK; }
void fx_native_backdrop_close(FxNativePage *p) { (void)p; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p; return FX_OK; }
FxResult fx_native_title_object(const FxNativeTitleProfile *t, FxNativePage *p, void **out) { (void)t;(void)p;(void)out; return FX_CAPABILITY; }
FxResult fx_native_title_prepare(const FxNativeTitleProfile *t, FxNativePage *p) { (void)t;(void)p; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *t, FxNativePage *p, uint32_t r,
                                uint32_t l, uint32_t v, int e, FxNativeUi *u) {
    (void)t;(void)p;(void)r;(void)l;(void)v;(void)e;(void)u; return FX_OK;
}
void fx_native_font_enter(FxNativeFont *f, const FxNativeFontProfile *p, const FxTextRegions *r, const void *req) {
    (void)f;(void)p;(void)r;(void)req;
}
uint32_t fx_native_font_line_metrics(FxNativeFont *f, const FxNativeFontProfile *p, uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)f;(void)p;(void)e;(void)l;(void)d; return 1u;
}
void fx_native_font_leave(FxNativeFont *f, const FxNativeFontProfile *p) { (void)f;(void)p; }

static int buf_contains(const char *buf, uint32_t len, const char *needle) {
    uint32_t nlen = 0u;
    while (needle[nlen]) ++nlen;
    if (!nlen || nlen > len) return 0;
    for (uint32_t i = 0u; i + nlen <= len; ++i)
        if (memcmp(buf + i, needle, nlen) == 0) return 1;
    return 0;
}

static uint32_t invoke_about_row(FxAboutState *ab, uint32_t idx) {
    for (uint32_t j = 0u; j < FX_NATIVE_EVENTS; ++j)
        if (ab->menu.handlers[idx][j].event == 0x298u && ab->menu.handlers[idx][j].callback)
            return ((uint32_t (*)(void *))(uintptr_t)ab->menu.handlers[idx][j].callback)(0);
    return 99u;
}

static uint64_t row_select_next(FxAboutState *ab, uint32_t idx) {
    for (uint32_t j = 0u; j < FX_NATIVE_EVENTS; ++j)
        if (ab->menu.handlers[idx][j].event == 0x298u)
            return ab->menu.handlers[idx][j].next;
    return 0u;
}

uint32_t run_v4_about_suite(uint32_t *out_allocs) {
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_core_menu, 0, sizeof(g_core_menu));
    memset(&g_regions, 0, sizeof(g_regions));
    memset(&g_hal, 0, sizeof(g_hal));
    memset(&g_board, 0, sizeof(g_board));
    g_heap_off = 0u;
    g_alloc_calls = 0u;

    uint32_t bg_id = 30u, txt_id = 31u;
    memcpy(g_hdr + 4u, &bg_id, 4u);
    memcpy(g_hdr + 72u, &txt_id, 4u);
    g_dlg_desc.flags = UINT32_C(0x80000008);
    g_dlg_desc.header = (uintptr_t)g_hdr;
    g_dlg_desc.rows = (uintptr_t)g_dlg_rows;
    g_dlg_desc.count = 2u;
    g_dlg_style = (FxNativeDialogStyle){&g_dlg_desc, g_dlg_rows, 340u, 2u};
    g_hal.menu.nav_terminal = 0x3cau;
    g_hal.menu.nav_back_event = 0x297u;
    g_hal.menu.nav_select_events[0] = 0x298u;
    g_hal.menu.nav_select_events[1] = 0x29du;
    g_hal.menu.nav_select_events[2] = 0x2b1u;
    g_hal.menu.nav_select_events[3] = 0x2c0u;
    g_hal.ui.dialog = &g_dlg_style;
    g_hal.ui.reader = &g_rdr_prof;

    g_board.model = "ZR";
    g_board.version = "C 1.10";
    g_board.record_identity = 110u;
    g_board.setup_stock_row_count = 45u;
    g_board.setup_template_row_index = 42u;
    g_board.menu_stay_selector = 0x749u;
    g_board.about.port_author = "R3tr0ooo";
    g_board.about.port_version = "1.0.0";
    g_board.about.port_copyright = "Copyright (c) 2026 R3tr0ooo";
    g_board.about.port_tag = "ZR-C110";

    g_svc.abi = FX_PORT_SERVICES_ABI;
    g_svc.bytes = sizeof(g_svc);
    g_svc.hal = &g_hal;
    g_svc.board = &g_board;
    g_svc.display_ui.font = &g_font_prof;

    g_state.setup.header = (uintptr_t)g_hdr;
    g_state.setup.rows = (uintptr_t)g_state.rows;
    g_state.setup.count = 45u;
    g_core_menu.page.identity = (FX_PORT_FENESTRA_ID << 16) | 2u;
    g_core_menu.page.descriptor = (uintptr_t)&g_state.setup;

    FxAboutState *ab = fx_port_about_ensure(&g_state);
    if (!ab) return 10u;
    if (ab->menu.descriptor.count != FX_ABOUT_ROW_COUNT || FX_ABOUT_ROW_COUNT != 7u) return 11u;

    /* All 6 info/contributors rows enter reader (0x7003); Back returns to Fenestra. */
    if (row_select_next(ab, 0u) != FX_NATIVE_ABOUT_READER_PAGE) return 20u;
    if (row_select_next(ab, 1u) != FX_NATIVE_ABOUT_READER_PAGE) return 21u;
    if (row_select_next(ab, 2u) != FX_NATIVE_ABOUT_READER_PAGE) return 22u;
    if (row_select_next(ab, 3u) != FX_NATIVE_ABOUT_READER_PAGE) return 23u;
    if (row_select_next(ab, 4u) != FX_NATIVE_ABOUT_READER_PAGE) return 24u;
    if (row_select_next(ab, 5u) != FX_NATIVE_ABOUT_READER_PAGE) return 25u;
    if (row_select_next(ab, 6u) != FX_PORT_FENESTRA_ID) return 26u;

    /* Credits (row 5) must carry exact FX_ABOUT_FENESTRA_COPYRIGHT ("Copyright (c) 2026 R3tr0ooo"). */
    if (invoke_about_row(ab, 5u) != 1u) return 30u;
    if (!buf_contains(ab->doc_buf, ab->doc_bytes, "Copyright (c) 2026 R3tr0ooo")) return 31u;

    /* Fenestra Contributors row 1 opens Contributors list when easter egg is NULL; switches to easter egg when registered! */
    if (invoke_about_row(ab, 1u) != 1u) return 40u;
    if (ab->doc_kind != FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS || ab->active_egg != 0) return 48u;
    if (!buf_contains(ab->doc_buf, ab->doc_bytes, "Fenestra Contributors") ||
        !buf_contains(ab->doc_buf, ab->doc_bytes, "- R3tr0ooo")) return 49u;
    fx_about_set_fenestra_easter_egg(&g_fen_egg);
    if (row_select_next(ab, 1u) != FX_NATIVE_ABOUT_READER_PAGE) return 41u;
    if (invoke_about_row(ab, 1u) != 1u) return 42u;
    if (!buf_contains(ab->doc_buf, ab->doc_bytes, "Hidden Fenestra message")) return 43u;
    ((uint32_t (*)(void *))(uintptr_t)ab->reader.callbacks[0])(&ab->reader.page);
    if (g_fen_egg_opens != 1u || g_last_fen_ctx != &g_fen_cookie) return 46u;
    ((uint32_t (*)(void *))(uintptr_t)ab->reader.callbacks[1])(&ab->reader.page);
    if (g_fen_egg_closes != 1u || g_last_fen_ctx != &g_fen_cookie) return 47u;

    /* Clearing easter egg reverts row 1 back to Contributors list while remaining enterable. */
    fx_about_set_fenestra_easter_egg(0);
    if (row_select_next(ab, 1u) != FX_NATIVE_ABOUT_READER_PAGE) return 44u;
    if (invoke_about_row(ab, 1u) != 1u || ab->doc_kind != FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS) return 45u;

    /* Port Contributors row 3 opens Contributors list when NULL; activates easter egg via board.about.easter_egg! */
    if (invoke_about_row(ab, 3u) != 1u || ab->doc_kind != FX_ABOUT_DOC_PORT_CONTRIBUTORS) return 50u;
    if (!buf_contains(ab->doc_buf, ab->doc_bytes, "Port Contributors") ||
        !buf_contains(ab->doc_buf, ab->doc_bytes, "- R3tr0ooo")) return 58u;
    g_board.about.easter_egg = &g_port_egg;
    ((uint32_t (*)(void *))(uintptr_t)ab->menu.callbacks[0])(&ab->menu.page);
    if (row_select_next(ab, 3u) != FX_NATIVE_ABOUT_READER_PAGE) return 51u;
    if (invoke_about_row(ab, 3u) != 1u) return 52u;
    if (!buf_contains(ab->doc_buf, ab->doc_bytes, "Hidden Port Author message")) return 53u;
    ((uint32_t (*)(void *))(uintptr_t)ab->reader.callbacks[0])(&ab->reader.page);
    if (g_port_egg_opens != 1u || g_last_port_ctx != &g_port_cookie) return 54u;
    ((uint32_t (*)(void *))(uintptr_t)ab->reader.callbacks[1])(&ab->reader.page);
    if (g_port_egg_closes != 1u || g_last_port_ctx != &g_port_cookie) return 55u;
    g_board.about.easter_egg = 0;
    ((uint32_t (*)(void *))(uintptr_t)ab->menu.callbacks[0])(&ab->menu.page);
    if (row_select_next(ab, 3u) != FX_NATIVE_ABOUT_READER_PAGE) return 56u;
    if (invoke_about_row(ab, 3u) != 1u || ab->doc_kind != FX_ABOUT_DOC_PORT_CONTRIBUTORS) return 57u;

    *out_allocs = g_alloc_calls;
    return 0u;
}
"""


def _run_v4_about_unicorn() -> tuple[int, int]:
    import unicorn as uc_mod
    import unicorn.arm64_const as uc_arm64

    clang = _find_tool('clang')
    lld = _find_tool('ld.lld')
    objcopy = _find_tool('llvm-objcopy')
    nm = _find_tool('llvm-nm')
    assert clang and lld and objcopy and nm

    with tempfile.TemporaryDirectory(prefix='fenestra-about-v4-') as tmp:
        td = Path(tmp)
        driver = td / 'driver.c'
        driver.write_text(V4_ABOUT_DRIVER_C, encoding='utf-8')
        sources = [
            driver,
            ROOT / 'src/platform/common/port_about_ui.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/text_regions.c',
            ROOT / 'src/memory.c',
        ]
        objs: list[str] = []
        for i, src in enumerate(sources):
            obj = td / f'o{i}.o'
            comp = subprocess.run(
                [
                    clang, '--target=aarch64-none-elf', '-std=c11', '-O2',
                    '-Wall', '-Wextra', '-Werror',
                    '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                    '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
                    '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1',
                    '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    '-I', str(ROOT / 'src/platform/common'),
                    '-c', str(src), '-o', str(obj),
                ],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            if comp.returncode != 0:
                raise AssertionError(f'AArch64 compile failed for {src}: {comp.stderr}')
            objs.append(str(obj))

        ld_script = td / 'link.ld'
        ld_script.write_text(
            'SECTIONS {\n'
            '  . = 0x40000000;\n'
            '  .text : { *(.text*) }\n'
            '  .rodata : { *(.rodata*) }\n'
            '  .data : { *(.data*) }\n'
            '  .bss (NOLOAD) : { __bss_start = .; *(.bss*) *(COMMON) __bss_end = .; }\n'
            '}\n',
            encoding='ascii',
        )
        elf = td / 'about_v4.elf'
        raw_bin = td / 'about_v4.bin'
        subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
             '-e', 'run_v4_about_suite', '--undefined=run_v4_about_suite', *objs, '-o', str(elf)],
            cwd=ROOT, check=True, timeout=60,
        )
        subprocess.run([objcopy, '-O', 'binary', str(elf), str(raw_bin)], cwd=ROOT, check=True, timeout=60)
        syms = _nm_symbols(nm, elf)
        image = raw_bin.read_bytes()
        code_base = 0x40000000
        map_size = max(0x400000, ((syms['__bss_end'] - code_base) + 0xfff) & ~0xfff)

        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, map_size)
        uc.mem_write(code_base, image)
        stack_base = 0x60000000
        stop = 0x50000000
        out_allocs = 0x50000800
        uc.mem_map(stack_base, 0x40000)
        uc.mem_map(stop, 0x1000)
        uc.reg_write(uc_arm64.UC_ARM64_REG_X0, out_allocs)
        uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x3e000)
        uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
        uc.emu_start(syms['run_v4_about_suite'], stop, count=5_000_000)
        rc = int(uc.reg_read(uc_arm64.UC_ARM64_REG_X0))
        allocs = struct.unpack('<I', uc.mem_read(out_allocs, 4))[0]
        return rc, allocs


class R544CriticalFixesTests(unittest.TestCase):
    def test_v4_about_seven_rows_and_easter_egg_unicorn(self) -> None:
        if not (_find_tool('clang') and _find_tool('ld.lld') and _find_tool('llvm-objcopy') and _find_tool('llvm-nm')):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('AArch64 clang/lld toolchain required')
            self.skipTest('AArch64 clang/lld toolchain required')
        try:
            import unicorn  # noqa: F401
        except ImportError:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
                self.fail('unicorn not installed')
            self.skipTest('unicorn not installed')

        rc, alloc_calls = _run_v4_about_unicorn()
        self.assertEqual(rc, 0, f'v4 About AArch64 Unicorn check failed with code {rc} (alloc_calls={alloc_calls})')
        self.assertEqual(alloc_calls, 1, f'Expected exactly 1 FxAboutState allocation, got {alloc_calls}')

    def test_r214_compact_ipc_dispatch_zeroes_request_tail_and_preserves_r353(self) -> None:
        """Wave 1B (R214 Core): prior FX_S_LOG stack bytes must never leak into q->data[q->bytes..]; R353 preserved."""
        clang = _find_tool('clang')
        if not clang:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('clang required for host UBSan R214 test')
            self.skipTest('clang required for host UBSan R214 test')

        host_c = r'''
#include "fenestra_services.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int g_backend_seen = 0;
static uint32_t g_backend_nonzero_tail = 0;

static FxResult probe_backend(void *ctx, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx;
    if (q->operation != FX_S_NATIVE) return FX_CAPABILITY;
    ++g_backend_seen;
    for (uint32_t i = q->bytes; i < FX_SERVICE_BYTES; ++i) {
        if (q->data[i] != 0u) {
            ++g_backend_nonzero_tail;
        }
    }
    const char *msg = "OK";
    memcpy(a->data, msg, 2u);
    a->bytes = 2u;
    a->value[0] = q->bytes;
    return FX_OK;
}

int main(void) {
    FxServiceOwner owner;
    memset(&owner, 0, sizeof(owner));
    FxServiceBackend backend;
    memset(&backend, 0, sizeof(backend));
    backend.call = probe_backend;
    fx_service_init(&owner, 1u, 1u, FX_SDK_QUERY | FX_SDK_NATIVE, backend);

    /* Step 1: Dispatch a 64-byte FX_S_LOG filled with 'X' (0x58) to poison dispatch's stack frame. */
    FxServiceRequest log_req;
    FxServiceReply log_rep;
    memset(&log_req, 0, sizeof(log_req));
    memset(&log_rep, 0xCC, sizeof(log_rep));
    log_req.sequence = 1u;
    log_req.generation = 1u;
    log_req.operation = FX_S_LOG;
    log_req.bytes = 64u;
    memset(log_req.data, 'X', 64u);
    if (fx_service_dispatch(&owner, &log_req, &log_rep) != FX_OK) return 2;

    /* Step 2: Dispatch a 13-byte FX_S_NATIVE request; caller zeroes byte 13, backend verifies full tail is 0. */
    FxServiceRequest nat_req;
    FxServiceReply nat_rep;
    memset(&nat_req, 0, sizeof(nat_req));
    memset(&nat_rep, 0xA5, sizeof(nat_rep));
    nat_req.sequence = 2u;
    nat_req.generation = 1u;
    nat_req.operation = FX_S_NATIVE;
    nat_req.arg[0] = 1u;
    nat_req.bytes = 13u;
    memcpy(nat_req.data, "original name", 13u);
    nat_req.data[13] = 0u;
    if (fx_service_dispatch(&owner, &nat_req, &nat_rep) != FX_OK) return 3;
    if (g_backend_seen != 1 || g_backend_nonzero_tail != 0u) {
        fprintf(stderr, "R214_TAIL_LEAK seen=%d nonzero=%u\n", g_backend_seen, g_backend_nonzero_tail);
        return 4;
    }
    if (nat_rep.bytes != 2u || memcmp(nat_rep.data, "OK", 2u) != 0) return 5;
    /* R353 invariant: caller-side reply trailing canaries remain untouched. */
    for (uint32_t i = 2u; i < FX_SERVICE_BYTES; ++i) {
        if (nat_rep.data[i] != 0xA5u) return 6;
    }

    /* Step 3 (R353 replay): mutating caller inactive suffix on sequence=2 replay still hits cached reply. */
    memset(nat_req.data + 13u, 'Z', 32u);
    FxServiceReply replay_rep;
    memset(&replay_rep, 0x5Au, sizeof(replay_rep));
    if (fx_service_dispatch(&owner, &nat_req, &replay_rep) != FX_OK) return 7;
    if (g_backend_seen != 1) return 8;
    if (replay_rep.bytes != 2u || memcmp(replay_rep.data, "OK", 2u) != 0) return 9;
    for (uint32_t i = 2u; i < FX_SERVICE_BYTES; ++i) {
        if (replay_rep.data[i] != 0x5Au) return 10;
    }
    puts("R214_HOST_OK");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fenestra-r214-host-') as tmp:
            td = Path(tmp)
            src = td / 'r214_host.c'
            exe = td / ('r214_host.exe' if os.name == 'nt' else 'r214_host')
            src.write_text(host_c, encoding='utf-8')
            comp = subprocess.run(
                [
                    clang, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                    '-D_CRT_SECURE_NO_WARNINGS',
                    '-fsanitize=undefined', '-fsanitize-trap=undefined',
                    '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    str(src),
                    str(ROOT / 'src/services.c'),
                    str(ROOT / 'src/module.c'),
                    str(ROOT / 'src/sha256.c'),
                    str(ROOT / 'src/memory.c'),
                    '-o', str(exe),
                ],
                cwd=ROOT, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(comp.returncode, 0, f'Compile failed: {comp.stderr}')
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 0, f'R214 host check failed (rc={run.returncode}): {run.stderr}')
            self.assertIn('R214_HOST_OK', run.stdout)

    def test_r214_zr_services_native_strlen_unicorn_after_dirty_log(self) -> None:
        """Wave 1B (R214 AArch64): real src/services.c + port_services.c LOG->PLATFORM dispatch zero-tails req.data."""
        if not (_find_tool('clang') and _find_tool('ld.lld') and _find_tool('llvm-objcopy') and _find_tool('llvm-nm')):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('AArch64 clang/lld toolchain required')
            self.skipTest('AArch64 clang/lld toolchain required')
        try:
            import unicorn as uc_mod
            import unicorn.arm64_const as uc_arm64
        except ImportError:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
                self.fail('unicorn not installed')
            self.skipTest('unicorn not installed')

        r214_driver_c = r'''
#include "fenestra_services.h"
#include "port_common.h"
#include "fenestra_memory.h"
#include <stdint.h>

static FxPortServices g_svc;
static FxServiceOwner g_owner;

void fx_native_ui_refresh_owner(FxPlatformOwner *p) { (void)p; }
FxResult fx_platform_stop(FxPlatformOwner *p, uint32_t panic) { (void)p; (void)panic; return FX_OK; }
FxResult fx_platform_dispatch(FxPlatformOwner *p, const FxServiceRequest *q, FxServiceReply *a) {
    (void)p;
    if (q->operation != FX_S_PLATFORM) return FX_CAPABILITY;
    /* Verify src/services.c zeroed the tail past q->bytes even after dirty LOG call! */
    for (uint32_t i = q->bytes; i < FX_SERVICE_BYTES; ++i)
        if (q->data[i] != 0u) return FX_INTEGRITY;
    uint32_t len = 0u;
    while (len < FX_SERVICE_BYTES && q->data[len]) ++len;
    a->value[0] = len;
    return FX_OK;
}

uint32_t run_r214_suite(void) {
    memset(&g_svc, 0, sizeof(g_svc));
    memset(&g_owner, 0, sizeof(g_owner));
    FxServiceBackend backend;
    memset(&backend, 0, sizeof(backend));
    backend.context = &g_svc;
    backend.call = fx_port_service_call;
    fx_service_init(&g_owner, 1u, 1u, FX_SDK_QUERY | FX_SDK_BINDING, backend);

    /* 1) LOG with 64 'X' bytes poisons fx_service_dispatch stack slot for q.data[13..63]. */
    FxServiceRequest req;
    FxServiceReply rep;
    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.sequence = 1u;
    req.generation = 1u;
    req.operation = FX_S_LOG;
    req.bytes = 64u;
    memset(req.data, 'X', 64u);
    if (fx_service_dispatch(&g_owner, &req, &rep) != FX_OK) return 2u;

    /* 2) Subsequent PLATFORM call with bytes=13 ("original name") MUST observe zeroed tail. */
    memset(&req, 0, sizeof(req));
    memset(&rep, 0, sizeof(rep));
    req.sequence = 2u;
    req.generation = 1u;
    req.operation = FX_S_PLATFORM;
    req.bytes = 13u;
    memcpy(req.data, "original name", 13u);
    memset(req.data + 13u, 'Z', 16u);
    FxResult r = fx_service_dispatch(&g_owner, &req, &rep);
    if (r != FX_OK || rep.value[0] != 13u) return 10u + (uint32_t)r;
    return 0u;
}
'''
        with tempfile.TemporaryDirectory(prefix='fenestra-r214-uc-') as tmp:
            td = Path(tmp)
            drv = td / 'r214_drv.c'
            drv.write_text(r214_driver_c, encoding='utf-8')
            sources = [
                drv,
                ROOT / 'src/services.c',
                ROOT / 'src/platform/common/port_services.c',
                ROOT / 'src/module.c',
                ROOT / 'src/sha256.c',
                ROOT / 'src/memory.c',
            ]
            objs: list[str] = []
            for i, src in enumerate(sources):
                obj = td / f'o{i}.o'
                comp = subprocess.run(
                    [
                        _find_tool('clang'), '--target=aarch64-none-elf', '-std=c11', '-O2',
                        '-Wall', '-Wextra', '-Werror',
                        '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                        '-fno-stack-protector', '-fno-asynchronous-unwind-tables',
                        '-ffunction-sections', '-fdata-sections', '-DFX_FREESTANDING=1',
                        '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                        '-I', str(ROOT / 'src/platform/common'),
                        '-c', str(src), '-o', str(obj),
                    ],
                    cwd=ROOT, capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(comp.returncode, 0, f'Compile failed for {src}: {comp.stderr}')
                objs.append(str(obj))

            ld_script = td / 'link.ld'
            ld_script.write_text(
                'SECTIONS {\n'
                '  . = 0x40000000;\n'
                '  .text : { *(.text*) }\n'
                '  .rodata : { *(.rodata*) }\n'
                '  .data : { *(.data*) }\n'
                '  .bss (NOLOAD) : { __bss_start = .; *(.bss*) *(COMMON) __bss_end = .; }\n'
                '}\n',
                encoding='ascii',
            )
            elf = td / 'r214.elf'
            raw_bin = td / 'r214.bin'
            subprocess.run(
                [_find_tool('ld.lld'), '-m', 'aarch64elf', '-T', str(ld_script), '--gc-sections',
                 '-e', 'run_r214_suite', '--undefined=run_r214_suite', *objs, '-o', str(elf)],
                cwd=ROOT, check=True, timeout=60,
            )
            subprocess.run([_find_tool('llvm-objcopy'), '-O', 'binary', str(elf), str(raw_bin)],
                           cwd=ROOT, check=True, timeout=60)
            syms = _nm_symbols(_find_tool('llvm-nm'), elf)
            image = raw_bin.read_bytes()
            code_base = 0x40000000
            map_size = max(0x400000, ((syms['__bss_end'] - code_base) + 0xfff) & ~0xfff)

            uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
            uc.mem_map(code_base, map_size)
            uc.mem_write(code_base, image)
            stack_base = 0x60000000
            stop = 0x50000000
            uc.mem_map(stack_base, 0x40000)
            uc.mem_map(stop, 0x1000)
            uc.reg_write(uc_arm64.UC_ARM64_REG_SP, stack_base + 0x3e000)
            uc.reg_write(uc_arm64.UC_ARM64_REG_X30, stop)
            uc.emu_start(syms['run_r214_suite'], stop, count=5_000_000)
            rc = int(uc.reg_read(uc_arm64.UC_ARM64_REG_X0))
            self.assertEqual(rc, 0, f'R214 AArch64 Unicorn test failed with code {rc}')

    def test_04_r35_01_observation_failed_worker_retryable(self) -> None:
        """R35-01: obs_start_worker failure rolls back FX_OBS_ARMED -> FX_OBS_IDLE cleanly under ASan+UBSan."""
        from _native_runner import asan_exec_prefix, default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path
        ensure_gcc_ready(self)
        harness = r"""
#include "port_state.h"
#include "fenestra_observation.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxPortState g_state;
static FxObservation g_obs;
static FxPortHal g_hal;
static FxPortBoardProfile g_board;
static FxPortServicesV4 g_svc;
static int g_fail_task_create = 1;
static int g_task_creates = 0;

FxResult fx_port_task_start(FxPortTaskScope *scope, void (*entry)(void *), void *context,
                            void *stack, uint32_t bytes) {
    (void)entry; (void)context; (void)stack; (void)bytes;
    ++g_task_creates;
    if (g_fail_task_create) {
        scope->id = 0;
        return FX_IO;
    }
    scope->id = 7;
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t ticks) { (void)ticks; return FX_OK; }
int fx_rtos_read(uint64_t address, uint32_t bytes, uint8_t *out, uint64_t *par) {
    memcpy(out, (const void *)(uintptr_t)address, bytes);
    if (par) *par = 0u;
    return 1;
}
uint64_t fx_port_startup_token(void *context) { (void)context; return 1000u; }

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
void *fx_port_allocate(uint32_t bytes) { return calloc(1u, bytes); }
void fx_port_release(void *memory) { free(memory); }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return 0; }
FxObservation *fx_port_menu_observation(int create) { (void)create; return &g_obs; }
uint64_t fx_port_menu_observation_boot(void) { return 11u; }
uint64_t fx_port_menu_observation_disconnect_epoch(int bump) { (void)bump; return 1u; }
int fx_port_menu_ptp_active(void) { return 1; }
int fx_port_menu_modules_active(void) { return 0; }

static void build_t2_arm(uint8_t *buf, uint8_t nonce_byte, uint64_t addr, uint32_t len) {
    memset(buf, 0, 60u);
    fx_ptp_put32(buf + 0u, FX_OBS_ARM);
    memset(buf + 4u, nonce_byte, 16u);
    fx_ptp_put32(buf + 20u, FX_OBS_TEMPLATE_CUSTOM);
    fx_ptp_put32(buf + 24u, 100u);
    fx_ptp_put32(buf + 28u, 1000u);
    fx_ptp_put32(buf + 32u, 1u);
    fx_ptp_put32(buf + 36u, 0u);
    fx_ptp_put32(buf + 40u, 1u);
    fx_ptp_put64(buf + 44u, addr);
    fx_ptp_put32(buf + 52u, len);
    fx_ptp_put32(buf + 56u, 0u);
}

int main(void) {
    static uint8_t sample_ram[64] = {1, 2, 3, 4};
    memset(&g_state, 0, sizeof(g_state));
    fx_observation_init(&g_obs);
    g_board.ddr_min = (uintptr_t)sample_ram;
    g_board.ddr_max = (uintptr_t)sample_ram + sizeof(sample_ram);
    g_svc.abi = FX_PORT_SERVICES_ABI;
    g_svc.bytes = sizeof(g_svc);
    g_svc.hal = &g_hal;
    g_svc.board = &g_board;

    uint8_t req[60], out[256];
    uint32_t count = sizeof(out);
    build_t2_arm(req, 0xA1u, (uintptr_t)sample_ram, 16u);
    g_fail_task_create = 1;
    uint32_t rc1 = fx_port_observation_request(&g_state, req, sizeof(req), out, &count);
    assert(rc1 == FX_PTP_UNSUPPORTED);
    assert(count == 0u);
    assert(g_obs.phase == FX_OBS_IDLE);
    assert(g_obs.jobs == 0u);

    /* Retry with NEW nonce after transient task_create recovers -> MUST succeed, not FX_PTP_BUSY! */
    g_fail_task_create = 0;
    build_t2_arm(req, 0xB2u, (uintptr_t)sample_ram, 16u);
    count = sizeof(out);
    uint32_t rc2 = fx_port_observation_request(&g_state, req, sizeof(req), out, &count);
    assert(rc2 == FX_PTP_OK);
    assert(count == FX_OBS_STATUS_BYTES);
    assert(g_obs.phase == FX_OBS_ARMED);
    assert(g_task_creates == 2);

    /* Also verify same-nonce retryability after abort */
    fx_observation_abort_arm(&g_obs);
    assert(g_obs.phase == FX_OBS_IDLE);
    count = sizeof(out);
    uint32_t rc3 = fx_port_observation_request(&g_state, req, sizeof(req), out, &count);
    assert(rc3 == FX_PTP_OK);
    assert(g_obs.phase == FX_OBS_ARMED);
    free(g_state.obs_state);
    puts("R35_01_OBS_RETRY_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-r35-obs-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 'r35_obs.c'
            exe = td / 'r35_obs.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/platform/common/port_observation.c'),
                to_runner_path(ROOT / 'src/observation.c'),
                to_runner_path(ROOT / 'src/ptp.c'),
                to_runner_path(ROOT / 'src/sha256.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=90)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(ran.returncode, 0, f'run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('R35_01_OBS_RETRY_PASS', ran.stdout)

    def test_05_ptp_ext_slab_multithread_tsan_and_ladder_dedup(self) -> None:
        """Critical #273: 3-thread TSan stress on ptp_ext_slab attach/detach/poll/USB + double-attach BUSY + ladder dedup."""
        from _native_runner import default_tmp_root, ensure_tsan_ready, run_cmd, to_runner_path, tsan_exec_prefix
        ensure_tsan_ready(self)
        harness = r"""
#define _POSIX_C_SOURCE 200809L
#include "port_state.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxPortState g_state;
static FxPtp g_ptp;
static FxPortHal g_hal;
static FxPortBoardProfile g_board;
static FxNativePtpProfile g_ptp_prof;
static FxPortServicesV4 g_svc;

static pthread_mutex_t g_alloc_mu = PTHREAD_MUTEX_INITIALIZER;
static void *g_live_ptrs[64];
static uint32_t g_live_count = 0u;
static uint32_t g_alloc_sizes[16];
static uint32_t g_alloc_log_count = 0u;
static _Atomic int g_fail_allocs = 0;
static _Atomic uint32_t g_hw_cap = FX_PTP_HEADER + 65536u;
static _Atomic int g_stop = 0;
static _Atomic int g_ptp_active = 1;

static uint32_t stub_capacity(void) { return atomic_load(&g_hw_cap); }

void *fx_port_allocate(uint32_t bytes) {
    pthread_mutex_lock(&g_alloc_mu);
    if (g_alloc_log_count < 16u) g_alloc_sizes[g_alloc_log_count++] = bytes;
    if (atomic_load(&g_fail_allocs)) {
        pthread_mutex_unlock(&g_alloc_mu);
        return 0;
    }
    void *p = malloc(bytes);
    assert(p != 0);
    assert(g_live_count < 64u);
    g_live_ptrs[g_live_count++] = p;
    pthread_mutex_unlock(&g_alloc_mu);
    return p;
}

void fx_port_release(void *memory) {
    if (!memory) return;
    pthread_mutex_lock(&g_alloc_mu);
    int found = 0;
    for (uint32_t i = 0u; i < g_live_count; ++i) {
        if (g_live_ptrs[i] == memory) {
            g_live_ptrs[i] = g_live_ptrs[--g_live_count];
            found = 1;
            break;
        }
    }
    assert(found && "DOUBLE FREE OR INVALID FREE DETECTED");
    free(memory);
    pthread_mutex_unlock(&g_alloc_mu);
}

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
int fx_port_menu_ptp_active(void) { return atomic_load(&g_ptp_active); }
int fx_port_menu_modules_active(void) { return 0; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return 0; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; return -1; }
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; return 1u; }
uint32_t fx_port_raw_card_dir_open(const char *p, int32_t *fd) { (void)p;(void)fd; return 1u; }
uint32_t fx_port_raw_card_dir_next(int32_t fd, void *buf) { (void)fd;(void)buf; return 1u; }
uint32_t fx_port_raw_card_rename(const char *a, const char *b) { (void)a;(void)b; return 1u; }
uint64_t fx_port_menu_observation_disconnect_epoch(int bump) { (void)bump; return 1u; }
void fx_port_observation_cancel(FxPortState *s, uint32_t reason) { (void)s;(void)reason; }
int fx_port_observation_quiesced(FxPortState *s) { (void)s; return 1; }
uint32_t fx_port_observation_request(FxPortState *s, const uint8_t *in, uint32_t bytes, uint8_t *out, uint32_t *count) {
    (void)s;(void)in;(void)bytes;(void)out; *count = 0u; return FX_PTP_UNSUPPORTED;
}
void fx_linux_revoke(void) {}
int fx_linux_quiesced(void) { return 1; }
void fx_linux_tick(uint64_t sess, uint32_t gen, int en) { (void)sess;(void)gen;(void)en; }
uint32_t fx_linux_request(const uint8_t *in, uint32_t b, uint8_t *out, uint32_t *c) {
    (void)in;(void)b;(void)out; *c = 0u; return FX_PTP_UNSUPPORTED;
}
int fx_rtos_quiesced(void) { return 1; }
uint32_t fx_rtos_debug(const uint8_t *in, uint32_t b, uint8_t *out, uint32_t *c) {
    (void)in;(void)b;(void)out; *c = 0u; return FX_PTP_UNSUPPORTED;
}
const FxNativePtpDescriptor *fx_native_ptp_lookup(uint32_t op) { (void)op; return 0; }
void fx_native_ptp_session(uint32_t sess) { (void)sess; }
uint32_t fx_native_ptp_operations(uint8_t *o, uint32_t cap, const uint8_t *ops) { (void)o;(void)cap;(void)ops; return 0u; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return 0; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return 0; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **b, uint32_t *n, uint32_t *c, uint32_t *d) {
    (void)w;(void)b;(void)n;(void)c;(void)d; return 0;
}

static void *gui_thread(void *arg) {
    (void)arg;
    for (int i = 0; i < 600; ++i) {
        fx_port_ptp_set_enabled(&g_state, 1);
        fx_port_ptp_set_enabled(&g_state, 0);
    }
    atomic_store(&g_stop, 1);
    return 0;
}

static void *loader_thread(void *arg) {
    (void)arg;
    while (!atomic_load(&g_stop)) {
        fx_port_ptp_poll();
    }
    return 0;
}

static void *usb_thread(void *arg) {
    (void)arg;
    uint8_t hello[64], req[64], resp[64];
    uint32_t req_id = 1u;
    while (!atomic_load(&g_stop)) {
        if (fx_ptp_hello(&g_ptp, hello) == FX_PTP_OK) {
            uint64_t sess = fx_ptp_get64(hello + 8u);
            memset(req, 0, sizeof(req));
            memcpy(req, "FXP2", 4u);
            req[4] = FX_PTP_VERSION;
            req[6] = FX_PTP_ECHO;
            fx_ptp_put64(req + 8u, sess);
            fx_ptp_put32(req + 16u, req_id++);
            fx_ptp_put32(req + 20u, 8u);
            memcpy(req + 32u, "TSANPING", 8u);
            fx_ptp_put32(req + 28u, fx_ptp_crc(req, 40u));
            if (fx_ptp_submit(&g_ptp, req, 40u) == FX_PTP_OK) {
                uint32_t got = 0u;
                (void)fx_ptp_fetch(&g_ptp, sess, req_id - 1u, 0u, resp, sizeof(resp), &got);
            }
        }
    }
    return 0;
}

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    fx_ptp_init(&g_ptp);
    g_ptp_prof.capacity = stub_capacity;
    g_svc.abi = FX_PORT_SERVICES_ABI;
    g_svc.bytes = sizeof(g_svc);
    g_svc.hal = &g_hal;
    g_svc.board = &g_board;
    g_svc.comm.ptp = &g_ptp_prof;

    /* 1. Verify fx_ptp_attach_buffers rejects double-attach with FX_PTP_BUSY (zero leak). */
    static uint8_t a1[2080], a2[2080], a3[2080], b1[2080], b2[2080], b3[2080];
    assert(fx_ptp_attach_buffers(&g_ptp, a1, a2, a3, 2048u) == FX_PTP_OK);
    assert(fx_ptp_attach_buffers(&g_ptp, b1, b2, b3, 2048u) == FX_PTP_BUSY);
    uint8_t *dq = 0;
    assert(fx_ptp_detach_buffers(&g_ptp, &dq, 0, 0) == FX_PTP_OK && dq == a1);

    /* 2. Verify ladder dedup when 16384 < max_pay < 65536 (32768 must NOT be retried twice). */
    atomic_store(&g_hw_cap, FX_PTP_HEADER + 32768u);
    atomic_store(&g_fail_allocs, 1);
    g_alloc_log_count = 0u;
    fx_port_ptp_ensure_buffers(&g_state);
    assert(g_alloc_log_count == 2u);
    assert(g_alloc_sizes[0] > g_alloc_sizes[1]);
    atomic_store(&g_fail_allocs, 0);
    atomic_store(&g_state.ptp_ext_tried, 0u);

    /* 3. 3-thread TSan stress: GUI toggle + Loader poll + USB HELLO/SUBMIT/FETCH. */
    atomic_store(&g_hw_cap, FX_PTP_HEADER + 65536u);
    atomic_store(&g_stop, 0);
    pthread_t t_gui, t_ldr, t_usb;
    assert(pthread_create(&t_gui, 0, gui_thread, 0) == 0);
    assert(pthread_create(&t_ldr, 0, loader_thread, 0) == 0);
    assert(pthread_create(&t_usb, 0, usb_thread, 0) == 0);
    pthread_join(t_gui, 0);
    pthread_join(t_ldr, 0);
    pthread_join(t_usb, 0);

    /* Clean disable + detach -> MUST leave zero live allocations! */
    fx_port_ptp_set_enabled(&g_state, 0);
    fx_port_ptp_poll();
    fx_port_ptp_try_detach_buffers(&g_state);
    pthread_mutex_lock(&g_alloc_mu);
    uint32_t leaked = g_live_count;
    pthread_mutex_unlock(&g_alloc_mu);
    assert(leaked == 0u);

    /* 4a. #282 Regression: disconnect try-lock miss leaving stale QUEUED & DONE jobs + !active shutdown! */
    for (int mode = 0; mode < 2; ++mode) {
        atomic_store(&g_ptp_active, 1);
        fx_port_ptp_set_enabled(&g_state, 1);
        assert(atomic_load(&g_state.ptp_ext_attached) == 1u);
        uint8_t h[64], rq[64];
        assert(fx_ptp_hello(&g_ptp, h) == FX_PTP_OK);
        uint64_t sess = fx_ptp_get64(h + 8u);
        memset(rq, 0, sizeof(rq));
        memcpy(rq, "FXP2", 4u);
        rq[4] = FX_PTP_VERSION;
        rq[6] = FX_PTP_ECHO;
        fx_ptp_put64(rq + 8u, sess);
        fx_ptp_put32(rq + 16u, (uint32_t)(1000 + mode));
        fx_ptp_put32(rq + 20u, 4u);
        memcpy(rq + 32u, "W282", 4u);
        fx_ptp_put32(rq + 28u, fx_ptp_crc(rq, 36u));
        assert(fx_ptp_submit(&g_ptp, rq, 36u) == FX_PTP_OK);
        if (mode == 1) {
            fx_port_ptp_poll();
            assert(g_ptp.job == FX_PTP_DONE);
        } else {
            assert(g_ptp.job == FX_PTP_QUEUED);
        }
        /* Hold p->locked so fx_ptp_enable(0)->fx_ptp_disconnect() misses lock(p) and bumps generation only! */
        atomic_store(&g_ptp.locked, 1u);
        fx_ptp_enable(&g_ptp, 0);
        atomic_store(&g_ptp.locked, 0u);
        assert(atomic_load(&g_ptp.generation) != g_ptp.observed_generation);
        /* Shutdown transitions active=0 so fx_port_ptp_poll takes early !active branch without calling fx_ptp_poll. */
        atomic_store(&g_ptp_active, 0);
        fx_port_ptp_poll();
        assert(atomic_load(&g_state.ptp_ext_attached) == 0u);
        pthread_mutex_lock(&g_alloc_mu);
        assert(g_live_count == 0u);
        pthread_mutex_unlock(&g_alloc_mu);
    }

    /* 4b. #282 Regression: deferred completed=1 (backend exited, missed lock) + !active -> immediate detach! */
    atomic_store(&g_ptp_active, 1);
    fx_port_ptp_set_enabled(&g_state, 1);
    assert(atomic_load(&g_state.ptp_ext_attached) == 1u);
    g_ptp.job = FX_PTP_RUNNING;
    g_ptp.completion_bytes = FX_PTP_HEADER;
    g_ptp.completion_generation = g_ptp.observed_generation;
    atomic_store(&g_ptp.completed, 1u);
    atomic_store(&g_ptp.locked, 1u);
    fx_ptp_enable(&g_ptp, 0);
    atomic_store(&g_ptp.locked, 0u);
    atomic_store(&g_ptp_active, 0);
    fx_port_ptp_poll();
    assert(atomic_load(&g_state.ptp_ext_attached) == 0u);
    assert(atomic_load(&g_ptp.completed) == 0u);
    pthread_mutex_lock(&g_alloc_mu);
    assert(g_live_count == 0u);
    pthread_mutex_unlock(&g_alloc_mu);

    /* 4c. #282 Regression: genuinely RUNNING (!completed) MUST still return FX_PTP_BUSY, while stale-gen QUEUED allows attach! */
    atomic_store(&g_ptp_active, 1);
    fx_port_ptp_set_enabled(&g_state, 1);
    g_ptp.job = FX_PTP_RUNNING;
    atomic_store(&g_ptp.completed, 0u);
    fx_ptp_enable(&g_ptp, 0);
    assert(fx_ptp_detach_buffers(&g_ptp, &dq, 0, 0) == FX_PTP_BUSY);
    g_ptp.job = FX_PTP_IDLE;
    atomic_store(&g_ptp_active, 0);
    fx_port_ptp_poll();
    assert(atomic_load(&g_state.ptp_ext_attached) == 0u);
    /* Stale-generation QUEUED job reconciled cleanly on fx_ptp_attach_buffers */
    g_ptp.job = FX_PTP_QUEUED;
    atomic_fetch_add(&g_ptp.generation, 1u);
    assert(fx_ptp_attach_buffers(&g_ptp, a1, a2, a3, 2048u) == FX_PTP_OK);
    assert(fx_ptp_detach_buffers(&g_ptp, &dq, 0, 0) == FX_PTP_OK && dq == a1);

    puts("PTP_SLAB_TSAN_3THREAD_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-ptp-tsan-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 'ptp_tsan.c'
            exe = td / 'ptp_tsan.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-pthread',
                '-fsanitize=thread', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/platform/common/port_ptp_shell.c'),
                to_runner_path(ROOT / 'src/ptp.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=90)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*tsan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=90)
            self.assertEqual(ran.returncode, 0, f'TSan run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('PTP_SLAB_TSAN_3THREAD_PASS', ran.stdout)

    def test_06_v4_null_rtos_profile_op5_and_linux_op1_revoke_tsan(self) -> None:
        """#294: native_rtos op=5 with v4 NULL .state/.ptp profile + native_linux op=1 vs fx_linux_revoke TSan."""
        from _native_runner import default_tmp_root, ensure_tsan_ready, run_cmd, to_runner_path, tsan_exec_prefix
        ensure_tsan_ready(self)
        harness = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_native_rtos.h"
#include "fenestra_native_linux.h"
#include "fenestra_port_services.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxRtos g_rtos;
static FxLinuxBridge g_linux;
static FxPtp g_ptp;
static FxPortServicesV4 g_svc;

static uint8_t g_pool[1024u * 1024u] __attribute__((aligned(4096)));
static uint8_t g_lin_ready = 1u;
static uint64_t g_pool_addr = 0u;
static uint32_t g_pool_size = sizeof(g_pool);
static _Atomic uintptr_t g_lin_cb = 0u;
static uintptr_t g_lin_queue = 0u;
static _Atomic int g_stop = 0;

static uint32_t stub_rx(uint32_t op, const uint8_t *pl) { (void)op; (void)pl; return 0u; }
static uint8_t *stub_pool_alloc(uint32_t bytes) {
    static uint32_t off = 4096u;
    uint32_t a = (off + 4095u) & ~4095u;
    if (a + bytes > sizeof(g_pool)) return 0;
    off = a + bytes;
    return g_pool + a;
}
static void stub_pool_free(void *p) { (void)p; }
static int32_t stub_pool_off(const void *p) { return (int32_t)((const uint8_t *)p - g_pool); }
static int32_t stub_zero(void *p) { (void)p; return 0; }
static int32_t stub_enq(uintptr_t q, const void *m, uint32_t w) { (void)q;(void)m;(void)w; return 0; }
static int32_t stub_ntf(uintptr_t q) { (void)q; return 0; }

static int32_t stub_task_create(const FxRtosNativeTask *t) { (void)t; return 9; }
static int32_t stub_task_resume(int32_t id) { (void)id; return 0; }
static int32_t stub_task_delay(uint32_t t) { (void)t; return 0; }
static void stub_command(const char *cmd, char *args) { (void)cmd; (void)args; }

/* Exact v4 thin-Port profiles: .state == NULL and .ptp == NULL (resolved via Core weak helpers). */
static FxNativeRtosProfile g_rtos_prof = {
    .state = 0, .ptp = 0,
    .command = stub_command,
    .create = stub_task_create, .resume = stub_task_resume, .delay = stub_task_delay,
};
static FxNativeLinuxProfile g_linux_prof;

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
FxRtos *fx_port_menu_rtos(void) { return &g_rtos; }
FxLinuxBridge *fx_port_menu_linux(void) { return &g_linux; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
int fx_native_ram_contains(const void *p, uint32_t n, int w) { (void)p;(void)n;(void)w; return 1; }
int32_t fx_native_mmu_query_attr_locked(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*qa)(void *, uint64_t, uint32_t *, int32_t), uint64_t va, uint32_t *a) {
    (void)c;(void)t;(void)u;(void)qa;(void)va; if (a) *a = 0u; return 0;
}
int32_t fx_native_mmu_protect_all_roots(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*p)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t),
    uint64_t va, uint64_t bytes, uint32_t attr) {
    (void)c;(void)t;(void)u;(void)p;(void)va;(void)bytes;(void)attr; return 0;
}

static void *revoke_thread(void *arg) {
    (void)arg;
    while (!atomic_load(&g_stop)) {
        fx_linux_revoke();
        (void)fx_linux_quiesced();
        (void)fx_linux_ready();
        fx_linux_tick(0u, 0u, 1);
    }
    return 0;
}

static void *init_thread(void *arg) {
    (void)arg;
    uint8_t in[12], out[64];
    for (uint64_t i = 1u; i <= 400u; ++i) {
        fx_ptp_put32(in, 1u);
        fx_ptp_put64(in + 4u, UINT64_C(0x5500000000000000) | i);
        uint32_t n = sizeof(out);
        uint32_t rc = fx_linux_request(in, 12u, out, &n);
        assert(rc == FX_PTP_OK || rc == FX_PTP_BUSY || rc == FX_PTP_CLOSED);
        uint8_t *sh = __atomic_load_n(&g_linux.shared, __ATOMIC_ACQUIRE);
        if (sh) {
            /* Published buffer MUST already carry intact FXL3 magic & size (never uninitialized!). */
            assert(memcmp(sh, "FXL3", 4u) == 0);
            assert(fx_ptp_get32(sh + 4u) == FX_LINUX_SHARED_BYTES);
        }
    }
    atomic_store(&g_stop, 1);
    return 0;
}

int main(void) {
    memset(&g_rtos, 0, sizeof(g_rtos));
    memset(&g_linux, 0, sizeof(g_linux));
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    g_pool_addr = (uint64_t)(uintptr_t)g_pool;
    atomic_store(&g_lin_cb, (uintptr_t)stub_rx);
    g_linux_prof = (FxNativeLinuxProfile){
        .state = 0, .ptp = 0,
        .ready = &g_lin_ready, .pool_address = &g_pool_addr, .pool_size = &g_pool_size,
        .callback = &g_lin_cb, .queue = &g_lin_queue,
        .pool = g_pool_addr, .queue_block_end = g_pool_addr + sizeof(g_pool),
        .pool_bytes = sizeof(g_pool), .bootstrap_token = "v4",
        .receive = stub_rx, .allocate = stub_pool_alloc, .release = stub_pool_free,
        .offset = stub_pool_off, .try_lock = stub_zero, .unlock = stub_zero,
        .enqueue = stub_enq, .notify = stub_ntf, .release_opcode = 4u, .release_zero_offset = 1u,
    };
    g_svc.abi = FX_PORT_SERVICES_ABI;
    g_svc.bytes = sizeof(g_svc);
    g_svc.comm.rtos = &g_rtos_prof;
    g_svc.comm.linux_ipc = &g_linux_prof;

    /* 1. #294 Critical: native_rtos op=5 kind=0 (cmd) AND kind=1 (call) with v4 NULL .ptp profile! */
    uint8_t cmd_in[32], out[64];
    memset(cmd_in, 0, sizeof(cmd_in));
    fx_ptp_put32(cmd_in, 5u);
    fx_ptp_put32(cmd_in + 4u, 0u); /* kind=0 cmd */
    fx_ptp_put32(cmd_in + 8u, 1000u);
    memcpy(cmd_in + 12u, "help", 4u);
    uint32_t n = sizeof(out);
    assert(fx_rtos_request(cmd_in, 16u, out, &n) == FX_PTP_OK && n == 4u && fx_ptp_get32(out) == 1u);
    atomic_store(&g_rtos.phase, FX_RTOS_IDLE);

    uint8_t call_in[84];
    memset(call_in, 0, sizeof(call_in));
    fx_ptp_put32(call_in, 5u);
    fx_ptp_put32(call_in + 4u, 1u); /* kind=1 call */
    fx_ptp_put32(call_in + 8u, 1000u);
    fx_ptp_put64(call_in + 12u, UINT64_C(0x40100000));
    n = sizeof(out);
    assert(fx_rtos_request(call_in, sizeof(call_in), out, &n) == FX_PTP_OK && n == 4u && fx_ptp_get32(out) == 2u);
    atomic_store(&g_rtos.phase, FX_RTOS_IDLE);

    /* 2. #294 High: op=1 returns FX_PTP_CLOSED when p->enabled == 0. */
    fx_ptp_enable(&g_ptp, 0);
    uint8_t init_in[12];
    fx_ptp_put32(init_in, 1u);
    fx_ptp_put64(init_in + 4u, UINT64_C(0x1111222233334444));
    n = sizeof(out);
    assert(fx_linux_request(init_in, 12u, out, &n) == FX_PTP_CLOSED);
    assert(__atomic_load_n(&g_linux.shared, __ATOMIC_ACQUIRE) == 0);

    /* 3. #294 High: Concurrent op=1 (first init + 400 re-inits) vs fx_linux_revoke() under TSan! */
    fx_ptp_enable(&g_ptp, 1);
    atomic_store(&g_stop, 0);
    pthread_t t_init, t_rev;
    assert(pthread_create(&t_init, 0, init_thread, 0) == 0);
    assert(pthread_create(&t_rev, 0, revoke_thread, 0) == 0);
    pthread_join(t_init, 0);
    pthread_join(t_rev, 0);

    puts("ISSUE_294_RTOS_OP5_AND_LINUX_TSAN_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-294-tsan-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 't294.c'
            exe = td / 't294.elf'
            src.write_text(harness, encoding='ascii', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-pthread',
                '-fsanitize=thread', '-fno-omit-frame-pointer', '-DFX_UNIVERSAL_CORE=1',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(src),
                to_runner_path(ROOT / 'src/native_rtos.c'),
                to_runner_path(ROOT / 'src/native_linux.c'),
                to_runner_path(ROOT / 'src/transfers.c'),
                to_runner_path(ROOT / 'src/ptp.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe),
            ], capture_output=True, text=True, timeout=90)
            self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*tsan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=90)
            self.assertEqual(ran.returncode, 0, f'TSan run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('ISSUE_294_RTOS_OP5_AND_LINUX_TSAN_PASS', ran.stdout)

    def test_07_about_easter_egg_concurrent_tsan(self) -> None:
        """#298: fx_about_set_fenestra_easter_egg vs about_page_opened & fx_port_about_ensure TSan/ABA."""
        from _native_runner import default_tmp_root, ensure_tsan_ready, run_cmd, to_runner_path, tsan_exec_prefix
        ensure_tsan_ready(self)
        harness = r"""
#define _POSIX_C_SOURCE 200809L
#include "port_state.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxPortState g_state;
static FxNativeMenu g_core_menu;
static FxNativeFont g_font;
static FxTextRegions g_regions;
static FxTextRegion g_slots[4];
static FxNativeEvent g_nav[5] = {
    {0x298u, 0u, 0u, 0u}, {0x29du, 0u, 0u, 0u},
    {0x2b1u, 0u, 0u, 0u}, {0x2c0u, 0u, 0u, 0u},
    {0x3cau, 0u, 0u, 0u}
};
static uint8_t g_hdr[340];
static FxNativeRow g_dlg_rows[2];
static FxNativeDescriptor g_dlg_desc;
static FxNativeDialogStyle g_dlg_style;
static FxNativeUiReaderProfile g_rdr_prof = {.width = 720u, .height = 480u};
static FxNativeFontProfile g_font_prof = {0};
static FxPortHal g_hal;
static FxPortBoardProfile g_board;
static FxPortServicesV4 g_svc;

static pthread_mutex_t g_alloc_mu = PTHREAD_MUTEX_INITIALIZER;
static uint32_t g_live_allocs = 0u;
static _Atomic int g_stop = 0;
static _Atomic int g_go = 0;

static const FxAboutEasterEgg g_egg1 = {.title = "Egg1", .body = "Alpha"};
static const FxAboutEasterEgg g_egg2 = {.title = "Egg2", .body = "Beta"};

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_core_menu; }
FxNativeFont *fx_port_core_font(FxPortState *s) { (void)s; return &g_font; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_regions; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) {
    (void)s; return slot < 4u ? &g_slots[slot] : 0;
}
uint32_t fx_port_about_text_base(void) { return FX_PORT_TEXT_BASE + 26u + FX_NATIVE_UI_TEXTS; }
void *fx_port_allocate(uint32_t bytes) {
    void *p = calloc(1u, bytes ? bytes : 1u);
    assert(p != 0);
    pthread_mutex_lock(&g_alloc_mu);
    ++g_live_allocs;
    pthread_mutex_unlock(&g_alloc_mu);
    return p;
}
void fx_port_release(void *memory) {
    if (!memory) return;
    pthread_mutex_lock(&g_alloc_mu);
    assert(g_live_allocs > 0u);
    --g_live_allocs;
    pthread_mutex_unlock(&g_alloc_mu);
    free(memory);
}
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *ctx) { (void)ctx; return 1u; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *row, uint64_t back) {
    (void)s;
    return (FxNativeMenuProfile){
        .page = parent, .row = row, .navigation = g_nav,
        .terminal = 0x3cau, .back_event = 0x297u,
        .select_events = {0x298u, 0x29du, 0x2b1u, 0x2c0u},
        .stay = 0x749u, .back = back,
    };
}
FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxDemoScene *sc) { (void)d;(void)p;(void)sc; return FX_OK; }
void fx_native_display_detach(FxNativeDisplay *d) { (void)d; }
FxResult fx_native_backdrop_open(FxNativePage *p) { (void)p; return FX_OK; }
void fx_native_backdrop_close(FxNativePage *p) { (void)p; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p; return FX_OK; }
FxResult fx_native_title_object(const FxNativeTitleProfile *t, FxNativePage *p, void **out) { (void)t;(void)p;(void)out; return FX_CAPABILITY; }
FxResult fx_native_title_prepare(const FxNativeTitleProfile *t, FxNativePage *p) { (void)t;(void)p; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *t, FxNativePage *p, uint32_t r,
                                uint32_t l, uint32_t v, int e, FxNativeUi *u) {
    (void)t;(void)p;(void)r;(void)l;(void)v;(void)e;(void)u; return FX_OK;
}
void fx_native_font_enter(FxNativeFont *f, const FxNativeFontProfile *p, const FxTextRegions *r, const void *req) {
    (void)f;(void)p;(void)r;(void)req;
}
uint32_t fx_native_font_line_metrics(FxNativeFont *f, const FxNativeFontProfile *p, uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)f;(void)p;(void)e;(void)l;(void)d; return 1u;
}
void fx_native_font_leave(FxNativeFont *f, const FxNativeFontProfile *p) { (void)f;(void)p; }

static void assert_fenestra_row_converged(FxAboutState *ab) {
    const FxAboutEasterEgg *truth = fx_about_get_fenestra_easter_egg();
    const FxAboutEasterEgg *cached = __atomic_load_n(&ab->fenestra_egg, __ATOMIC_ACQUIRE);
    assert(cached == truth);
    uint64_t expected = (uint64_t)FX_NATIVE_ABOUT_READER_PAGE;
    uint32_t matched = 0u;
    for (uint32_t j = 0u; j < FX_NATIVE_EVENTS; ++j) {
        uint32_t ev = (uint32_t)(ab->menu.handlers[1][j].event & 65535u);
        if (ev == 0x3cau) break;
        if (ev == 0x298u || ev == 0x29du || ev == 0x2b1u || ev == 0x2c0u) {
            uint64_t nxt = __atomic_load_n(&ab->menu.handlers[1][j].next, __ATOMIC_ACQUIRE);
            assert(nxt == expected);
            ++matched;
        }
    }
    assert(matched == 4u);
}

static void *setter_thread(void *arg) {
    const FxAboutEasterEgg *end_val = (const FxAboutEasterEgg *)arg;
    for (int i = 0; i < 600; ++i) {
        fx_about_set_fenestra_easter_egg(&g_egg1);
        fx_about_set_fenestra_easter_egg(&g_egg2);
        fx_about_set_fenestra_easter_egg(0);
    }
    fx_about_set_fenestra_easter_egg(end_val);
    atomic_store(&g_stop, 1);
    return 0;
}

static void *setter2_thread(void *arg) {
    (void)arg;
    while (!atomic_load(&g_stop)) {
        fx_about_set_fenestra_easter_egg(&g_egg2);
        (void)fx_about_get_fenestra_easter_egg();
        fx_about_set_fenestra_easter_egg(0);
    }
    return 0;
}

static void *gui_open_thread(void *arg) {
    FxAboutState *ab = (FxAboutState *)arg;
    uint32_t (*on_open)(void *) = (uint32_t (*)(void *))(uintptr_t)ab->menu.callbacks[0];
    while (!atomic_load(&g_stop)) {
        (void)on_open(&ab->menu.page);
    }
    (void)on_open(&ab->menu.page);
    return 0;
}

static void *ensure_race_thread(void *arg) {
    (void)arg;
    while (!atomic_load(&g_go)) {}
    FxAboutState *ab = fx_port_about_ensure(&g_state);
    assert(ab != 0);
    return 0;
}

static void *set_race_thread(void *arg) {
    (void)arg;
    while (!atomic_load(&g_go)) {}
    fx_about_set_fenestra_easter_egg(&g_egg1);
    return 0;
}

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_core_menu, 0, sizeof(g_core_menu));
    memset(&g_regions, 0, sizeof(g_regions));
    memset(g_slots, 0, sizeof(g_slots));
    memset(&g_hal, 0, sizeof(g_hal));
    memset(&g_board, 0, sizeof(g_board));

    uint32_t bg_id = 30u, txt_id = 31u;
    memcpy(g_hdr + 4u, &bg_id, 4u);
    memcpy(g_hdr + 72u, &txt_id, 4u);
    g_dlg_desc.flags = UINT32_C(0x80000008);
    g_dlg_desc.header = (uintptr_t)g_hdr;
    g_dlg_desc.rows = (uintptr_t)g_dlg_rows;
    g_dlg_desc.count = 2u;
    g_dlg_style = (FxNativeDialogStyle){&g_dlg_desc, g_dlg_rows, 340u, 2u};
    g_hal.menu.nav_terminal = 0x3cau;
    g_hal.menu.nav_back_event = 0x297u;
    g_hal.menu.nav_select_events[0] = 0x298u;
    g_hal.menu.nav_select_events[1] = 0x29du;
    g_hal.menu.nav_select_events[2] = 0x2b1u;
    g_hal.menu.nav_select_events[3] = 0x2c0u;
    g_hal.ui.dialog = &g_dlg_style;
    g_hal.ui.reader = &g_rdr_prof;

    g_board.model = "ZR";
    g_board.version = "C 1.10";
    g_board.record_identity = 110u;
    g_board.setup_stock_row_count = 45u;
    g_board.setup_template_row_index = 42u;
    g_board.menu_stay_selector = 0x749u;
    g_board.about.port_author = "R3tr0ooo";
    g_board.about.port_version = "1.0.0";
    g_board.about.port_copyright = "Copyright (c) 2026 R3tr0ooo";
    g_board.about.port_tag = "ZR-C110";

    g_svc.abi = FX_PORT_SERVICES_ABI;
    g_svc.bytes = sizeof(g_svc);
    g_svc.hal = &g_hal;
    g_svc.board = &g_board;
    g_svc.display_ui.font = &g_font_prof;

    g_state.setup.header = (uintptr_t)g_hdr;
    g_state.setup.rows = (uintptr_t)g_state.rows;
    g_state.setup.count = 45u;
    g_core_menu.page.identity = (FX_PORT_FENESTRA_ID << 16) | 2u;
    g_core_menu.page.descriptor = (uintptr_t)&g_state.setup;

    /* 1. Concurrent set(egg1/egg2/NULL) x2 vs GUI about_page_opened() under TSan. */
    FxAboutState *ab = fx_port_about_ensure(&g_state);
    assert(ab != 0);
    for (int round = 0; round < 2; ++round) {
        const FxAboutEasterEgg *end_val = (round == 0) ? &g_egg1 : 0;
        atomic_store(&g_stop, 0);
        pthread_t t_set1, t_set2, t_gui;
        assert(pthread_create(&t_set1, 0, setter_thread, (void *)end_val) == 0);
        assert(pthread_create(&t_set2, 0, setter2_thread, 0) == 0);
        assert(pthread_create(&t_gui, 0, gui_open_thread, ab) == 0);
        pthread_join(t_set1, 0);
        pthread_join(t_set2, 0);
        pthread_join(t_gui, 0);
        assert_fenestra_row_converged(ab);
        /* Deterministic post-settle flip check in both directions. */
        fx_about_set_fenestra_easter_egg(end_val);
        assert(fx_about_get_fenestra_easter_egg() == end_val);
        assert_fenestra_row_converged(ab);
    }
    atomic_store(&g_state.about, 0);
    fx_port_release(ab);
    assert(g_live_allocs == 0u);

    /* 2. Concurrent fx_port_about_ensure() vs fx_about_set_fenestra_easter_egg(&g_egg1) Dekker check. */
    for (int iter = 0; iter < 120; ++iter) {
        memset(&g_regions, 0, sizeof(g_regions));
        memset(g_slots, 0, sizeof(g_slots));
        atomic_store(&g_state.about, 0);
        fx_about_set_fenestra_easter_egg(0);
        atomic_store(&g_go, 0);
        pthread_t t_ens, t_set;
        assert(pthread_create(&t_ens, 0, ensure_race_thread, 0) == 0);
        assert(pthread_create(&t_set, 0, set_race_thread, 0) == 0);
        atomic_store(&g_go, 1);
        pthread_join(t_ens, 0);
        pthread_join(t_set, 0);
        FxAboutState *pub = atomic_load(&g_state.about);
        assert(pub != 0);
        assert(fx_about_get_fenestra_easter_egg() == &g_egg1);
        assert_fenestra_row_converged(pub);
        atomic_store(&g_state.about, 0);
        fx_port_release(pub);
        assert(g_live_allocs == 0u);
    }

    puts("ISSUE_298_ABOUT_EGG_TSAN_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fx-298-tsan-', dir=str(default_tmp_root())) as tmp:
            td = Path(tmp)
            src = td / 't298.c'
            src.write_text(harness, encoding='ascii', newline='\n')
            for tag, extra in (('core', ['-DFX_UNIVERSAL_CORE=1']), ('xip', ['-DFX_FREESTANDING=1'])):
                exe = td / f't298_{tag}.elf'
                comp = run_cmd([
                    'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-pthread',
                    '-fsanitize=thread', '-fno-omit-frame-pointer', *extra,
                    '-I', to_runner_path(ROOT / 'include'),
                    '-I', to_runner_path(ROOT / 'src'),
                    '-I', to_runner_path(ROOT / 'src/platform/common'),
                    to_runner_path(src),
                    to_runner_path(ROOT / 'src/platform/common/port_about_ui.c'),
                    to_runner_path(ROOT / 'src/native_menu.c'),
                    to_runner_path(ROOT / 'src/text_page.c'),
                    to_runner_path(ROOT / 'src/text_regions.c'),
                    to_runner_path(ROOT / 'src/memory.c'),
                    '-o', to_runner_path(exe),
                ], capture_output=True, text=True, timeout=90)
                self.assertEqual(comp.returncode, 0, f'{tag} compile failed:\n{comp.stdout}\n{comp.stderr}')
                ran = run_cmd([*tsan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=90)
                self.assertEqual(ran.returncode, 0, f'{tag} TSan run failed:\n{ran.stdout}\n{ran.stderr}')
                self.assertIn('ISSUE_298_ABOUT_EGG_TSAN_PASS', ran.stdout)


if __name__ == '__main__':
    unittest.main()
