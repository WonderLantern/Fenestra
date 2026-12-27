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

static const FxAboutEasterEgg g_fen_egg = {
    .title = "Secret Fenestra",
    .body = "Hidden Fenestra message for AArch64 Unicorn test.",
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
    g_board.about.port_author = "Xizhe Wang";
    g_board.about.port_version = "1.0.0";
    g_board.about.port_copyright = "Copyright (c) 2026 Xizhe Wang";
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

    /* Default: Fenestra Author (row 1) and Port Author (row 3) stay on menu_stay_selector (non-enterable). */
    if (row_select_next(ab, 0u) != FX_NATIVE_ABOUT_READER_PAGE) return 20u;
    if (row_select_next(ab, 1u) != 0x749u) return 21u;
    if (row_select_next(ab, 2u) != FX_NATIVE_ABOUT_READER_PAGE) return 22u;
    if (row_select_next(ab, 3u) != 0x749u) return 23u;
    if (row_select_next(ab, 4u) != FX_NATIVE_ABOUT_READER_PAGE) return 24u;
    if (row_select_next(ab, 5u) != FX_NATIVE_ABOUT_READER_PAGE) return 25u;
    if (row_select_next(ab, 6u) != FX_PORT_FENESTRA_ID) return 26u;

    /* Credits (row 5) must carry exact FX_ABOUT_FENESTRA_COPYRIGHT ("Copyright (c) 2026 Xizhe Wang"). */
    if (invoke_about_row(ab, 5u) != 1u) return 30u;
    if (!buf_contains(ab->doc_buf, ab->doc_bytes, "Copyright (c) 2026 Xizhe Wang")) return 31u;

    /* Author row 1 returns 0 when easter egg is NULL; activates dynamically when registered! */
    if (invoke_about_row(ab, 1u) != 0u) return 40u;
    fx_about_set_fenestra_easter_egg(&g_fen_egg);
    if (row_select_next(ab, 1u) != FX_NATIVE_ABOUT_READER_PAGE) return 41u;
    if (invoke_about_row(ab, 1u) != 1u) return 42u;
    if (!buf_contains(ab->doc_buf, ab->doc_bytes, "Hidden Fenestra message")) return 43u;

    /* Clearing easter egg reverts row 1 to non-enterable stay selector. */
    fx_about_set_fenestra_easter_egg(0);
    if (row_select_next(ab, 1u) != 0x749u) return 44u;
    if (invoke_about_row(ab, 1u) != 0u) return 45u;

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


if __name__ == '__main__':
    unittest.main()
