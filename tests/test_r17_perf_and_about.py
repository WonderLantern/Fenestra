"""Control-variable tests for A2 load optimizations (O1-O5) and A3 About page (0x7002/0x7003)."""
import ctypes
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))

from _native_runner import default_tmp_root

CLANG = shutil.which("clang") or ""


def _run_c_harness(name: str, src: str, sources: list[str], extra_flags: list[str] | None = None) -> subprocess.CompletedProcess:
    tmp_root = default_tmp_root()
    with tempfile.TemporaryDirectory(prefix=f"fx_{name}_", dir=str(tmp_root)) as td:
        tdir = Path(td)
        cfile = tdir / f"{name}.c"
        exe = tdir / f"{name}.exe"
        cfile.write_text(src, encoding="utf-8", newline="\n")
        cmd = [
            CLANG, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            "-D_CRT_SECURE_NO_WARNINGS",
            "-I", str(ROOT / "include"),
            "-I", str(ROOT / "src"),
            str(cfile),
            *[str(ROOT / s) for s in sources],
            *(extra_flags or []),
            "-o", str(exe),
        ]
        build = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if build.returncode != 0:
            raise AssertionError(f"clang failed for {name}:\nCMD: {cmd}\nSTDOUT:\n{build.stdout}\nSTDERR:\n{build.stderr}")
        run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
        if run.returncode != 0:
            raise AssertionError(f"harness {name} failed (rc={run.returncode}):\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}")
        return run


class PerfAndAboutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not CLANG:
            if os.environ.get("FENESTRA_STRICT_TESTS") == "1" or os.environ.get("FENESTRA_REQUIRE_CLANG") == "1":
                raise AssertionError("clang required for PerfAndAboutTests")
            raise unittest.SkipTest("clang not available")
    def test_about_page_logo_docs_and_pagination(self):
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_about.h"
#include "fenestra_scene.h"
#include "fenestra_native_menu.h"

static FxNativePage *g_cur_page = NULL;
static FxAboutState *g_ab = NULL;
static uint32_t g_modal_id = 0x4fc0u;
static uint32_t stub_dummy(void *p) { (void)p; return 1u; }
static uint32_t stub_release_text(void *o) { (void)o; return 1u; }
static uint32_t stub_measure(void *o, int16_t sz[2]) {
    (void)o;
    uint32_t col = 0u, max_col = 0u, lines = 1u;
    for (uint32_t i = 0u; i < g_ab->work.units; ++i) {
        if (g_ab->work.text[i] == '\n') {
            if (col > max_col) max_col = col;
            col = 0u;
            ++lines;
        } else {
            ++col;
        }
    }
    if (col > max_col) max_col = col;
    sz[0] = (int16_t)(max_col * 10u);
    sz[1] = (int16_t)(lines * 24u);
    return 1u;
}
static void stub_bounds(void *o, int16_t b[4]) { (void)o; b[0] = 0; b[1] = 0; b[2] = 300; b[3] = 120; }
static void stub_mark_dirty(void *o, uint32_t f) { (void)o; (void)f; }
static _Alignas(8) uint8_t g_modal_obj[0x100];
static void *stub_current_page(void) { return g_cur_page; }
static void *stub_find_row(uint32_t id, void *parent) {
    (void)parent;
    memset(g_modal_obj, 0, sizeof(g_modal_obj));
    uint32_t *w = (uint32_t *)(void *)g_modal_obj;
    w[0] = id;
    w[2] = 4007u; /* about_text_base + 7u */
    w[3] = 2u;
    uintptr_t dtor = (uintptr_t)stub_dummy;
    memcpy(g_modal_obj + 0x58u, &dtor, sizeof(dtor));
    /* Modal body rect at +0xd0: 300 x 120 => ~5 lines per page. */
    int16_t b[4] = {0, 0, 300, 120};
    memcpy(g_modal_obj + 0xd0, b, sizeof(b));
    return g_modal_obj;
}

static FxNativeEvent g_nav[6] = {
    {0x297u, 0, 0, 0},
    {0x298u, 0, 0, 0},
    {0x29du, 0, 0, 0},
    {0x2b1u, 0, 0, 0},
    {0x2c0u, 0, 0, 0},
    {0x3cau, 0, 0, 0},
};
static uint8_t g_parent_hdr[340];
static FxNativeDescriptor g_parent_desc;
static FxNativePage g_parent_page;
static FxNativeRow g_parent_row;
static uint8_t g_dlg_hdr[340];
static FxNativeDescriptor g_dlg_desc;
static FxNativeRow g_dlg_rows[2];

static uint32_t row_noop(void *p) { (void)p; return 1u; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t remote, void *local, uint32_t bytes, uint32_t write) {
    (void)o; (void)remote; (void)local; (void)bytes; (void)write;
    return FX_CAPABILITY;
}

int main(void) {
    /* 1. Namespace separation check */
    assert(FX_NATIVE_ABOUT_PAGE == 0x7002u);
    assert(FX_NATIVE_ABOUT_READER_PAGE == 0x7003u);
    assert(FX_NATIVE_ABOUT_PAGE != FX_NATIVE_FENESTRA_PAGE);
    assert(FX_NATIVE_ABOUT_PAGE != FX_NATIVE_WONDER_PAGE);
    assert(FX_NATIVE_ABOUT_READER_PAGE < FX_NATIVE_MANAGER_PAGE_BASE);
    assert(FX_ABOUT_LOGO_OBJ != FX_ABOUT_ROW_OVERVIEW);
    assert(FX_ABOUT_READER_NEXT < 0x7ff0u);

    /* 2. Build pages via real fx_native_menu_build / build_style / reader_layout */
    memset(g_dlg_hdr, 0, sizeof(g_dlg_hdr));
    uint32_t bg = 30u, fg = 31u;
    memcpy(g_dlg_hdr + 4u, &bg, 4u);
    memcpy(g_dlg_hdr + 72u, &fg, 4u);
    g_parent_desc = (FxNativeDescriptor){0x80000001u, 0u, (uintptr_t)g_parent_hdr, (uintptr_t)&g_parent_row, 0u, 1u, {0}};
    g_parent_page.identity = (FX_NATIVE_FENESTRA_PAGE << 16) | 2u;
    g_parent_page.descriptor = (uintptr_t)&g_parent_desc;
    g_dlg_desc = (FxNativeDescriptor){0x80000008u, 0u, (uintptr_t)g_dlg_hdr, (uintptr_t)g_dlg_rows, 0u, 2u, {0}};
    FxNativeDialogStyle dialog = {&g_dlg_desc, g_dlg_rows, 340u, 2u};
    FxNativeMenuProfile prof = {
        &g_parent_page, &g_parent_row, g_nav, 0x3cau, 0x297u,
        {0x298u, 0x29du, 0x2b1u, 0x2c0u}, 0x7fffu, FX_NATIVE_FENESTRA_PAGE
    };
    FxNativeUiReaderProfile rprof = {
        {(uintptr_t)stub_current_page, (uintptr_t)stub_find_row, (uintptr_t)stub_release_text,
         (uintptr_t)stub_mark_dirty, (uintptr_t)stub_dummy, (uintptr_t)stub_dummy, g_modal_id},
        (uintptr_t)stub_measure, (uintptr_t)stub_bounds, 720u, 480u
    };
    FxAboutState *ab = (FxAboutState *)calloc(1, sizeof(*ab));
    assert(ab != NULL);
    g_ab = ab;
    uintptr_t acts[FX_ABOUT_ROW_COUNT] = {(uintptr_t)row_noop, (uintptr_t)row_noop, (uintptr_t)row_noop,
                         (uintptr_t)row_noop, (uintptr_t)row_noop, (uintptr_t)row_noop, (uintptr_t)row_noop};
    uintptr_t cbs[5] = {(uintptr_t)stub_dummy, (uintptr_t)stub_dummy, (uintptr_t)stub_dummy,
                        (uintptr_t)stub_dummy, (uintptr_t)stub_dummy};
    assert(fx_about_build_pages(ab, &prof, &dialog, &rprof, 4000u, 3900u, 3901u, 3902u,
                                acts, (uintptr_t)row_noop, (uintptr_t)row_noop, cbs, cbs) == FX_OK);
    assert((ab->menu.page.identity >> 16) == FX_NATIVE_ABOUT_PAGE);
    assert((ab->reader.page.identity >> 16) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(ab->menu.descriptor.count == FX_ABOUT_ROW_COUNT);
    assert(ab->reader.descriptor.count == 2u);
    /* Back row on About page routes back to Fenestra page */
    int found_back = 0;
    for (int j = 0; j < 6; ++j) {
        if ((ab->menu.handlers[FX_ABOUT_ROW_COUNT - 1][j].event & 0xffffu) == 0x298u) {
            assert(ab->menu.handlers[FX_ABOUT_ROW_COUNT - 1][j].next == FX_NATIVE_FENESTRA_PAGE);
            found_back = 1;
        }
    }
    assert(found_back);

    /* 3. Logo scene passes real fx_scene_validate() and contains non-empty badge pixels */
    assert(fx_scene_validate(&ab->logo.scene) == FX_OK);
    uint32_t pixels[FX_ABOUT_LOGO_SIZE * FX_ABOUT_LOGO_SIZE];
    memcpy(pixels, ab->logo.data + sizeof(FxSceneImage), sizeof(pixels));
    int opaque = 0, transparent = 0;
    for (uint32_t i = 0; i < FX_ABOUT_LOGO_SIZE * FX_ABOUT_LOGO_SIZE; ++i) {
        if ((pixels[i] >> 24) == 0xffu) ++opaque;
        if (pixels[i] == 0u) ++transparent;
    }
    assert(opaque > 20 && transparent > 20);

    /* 4. License and Credits content match PolyForm NC 1.0.0 + URL + EXCEPTIONS.md + NOTICE */
    fx_about_select_doc(ab, FX_ABOUT_DOC_LICENSE, "Nikon ZR", "2.00", 0x00010200u);
    assert(ab->doc_bytes < FX_ABOUT_DOC_BYTES);
    assert(strstr(ab->doc_buf, "PolyForm Noncommercial License 1.0.0") != NULL);
    assert(strstr(ab->doc_buf, "https://polyformproject.org/licenses/noncommercial/1.0.0") != NULL);
    assert(strstr(ab->doc_buf, "EXCEPTIONS.md") != NULL);
    assert(strstr(ab->doc_buf, "Derivative .wlm modules") != NULL);
    assert(strstr(ab->doc_buf, "GPL") == NULL);
    assert(strstr(ab->doc_buf, "CC-BY") == NULL);
    assert(atomic_load_explicit(&ab->initialized, memory_order_acquire) == 1u);
    assert(atomic_load_explicit(&ab->display.preserve_backdrop, memory_order_acquire) == 1u);

    fx_about_select_doc(ab, FX_ABOUT_DOC_CREDITS, "Nikon Z9", "5.33", 0x00090533u);
    assert(strstr(ab->doc_buf, "Required Notice: Fenestra (" FX_ABOUT_FENESTRA_COPYRIGHT "). Not affiliated with or endorsed by Nikon or RED.") != NULL);

    fx_about_select_doc(ab, FX_ABOUT_DOC_VERSION, "Nikon Z9", "5.33", 0x00090533u);
    assert(strstr(ab->doc_buf, "Nikon Z9") != NULL);
    assert(strstr(ab->doc_buf, "5.33") != NULL);
    assert(strstr(ab->doc_buf, "0x00090533") != NULL);

    /* 5. Real fx_text_page pagination via fx_about_reader_refresh */
    fx_about_select_doc(ab, FX_ABOUT_DOC_LICENSE, "Nikon ZR", "1.10", 0x00010110u);
    /* Give modal page a fake non-NULL surface so fx_native_title_object succeeds */
    static _Alignas(8) uint8_t fake_surface[0x100] = {0};
    ab->reader.page.surface = (uintptr_t)fake_surface;
    g_cur_page = &ab->reader.page;
    FxResult rr = fx_about_reader_refresh(ab, &rprof);
    if (rr != FX_OK) { fprintf(stderr, "rr=%d\n", (int)rr); return 2; }
    assert(ab->ready == 1u && ab->pending == 0u);
    assert(fx_about_reader_enabled(ab, 0u) == 0);
    assert(ab->next > 0u && ab->next < ab->doc_bytes);
    assert(fx_about_reader_enabled(ab, 1u) == 1);
    uint32_t first_next = ab->next;
    assert(fx_about_reader_step(ab, 1u) == 1);
    assert(fx_about_reader_refresh(ab, &rprof) == FX_OK);
    assert(ab->offset == first_next && ab->history_len == 1u);
    assert(fx_about_reader_enabled(ab, 0u) == 1);
    assert(fx_about_reader_step(ab, 0u) == 1);
    assert(fx_about_reader_refresh(ab, &rprof) == FX_OK);
    assert(ab->offset == 0u && ab->history_len == 0u);

    free(ab);
    puts("ABOUT_OK");
    return 0;
}
"""
        run = _run_c_harness(
            "about_page",
            harness,
            ["src/native_menu.c", "src/native_title.c", "src/text_page.c", "src/scene.c", "src/memory.c"],
            extra_flags=["-DFX_PORT_DDR_MIN=UINT64_C(0)", "-DFX_PORT_DDR_MAX=UINT64_C(0x7fffffffffff)"],
        )
        self.assertIn("ABOUT_OK", run.stdout)

    def test_enumerate_only_skips_file_reads_vs_preflight(self):
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_services.h"

typedef struct {
    int idx;
    int read_calls;
    int open_calls;
} MockDir;

static FxResult d_open(void *ctx) { MockDir *m = ctx; m->idx = 0; ++m->open_calls; return FX_OK; }
static FxResult d_close(void *ctx) { (void)ctx; return FX_OK; }
static FxResult d_next(void *ctx, FxModuleDirectoryEntry *out) {
    MockDir *m = ctx;
    if (m->idx > 0) return FX_EMPTY;
    ++m->idx;
    memset(out, 0, sizeof(*out));
    strcpy(out->name, "demo-abc.wlm");
    out->bytes = 256u;
    return FX_OK;
}
static FxResult d_read(void *ctx, const char *file, uint8_t *out, uint32_t cap, uint32_t *got) {
    (void)file;
    MockDir *m = ctx;
    ++m->read_calls;
    memset(out, 0, cap);
    *got = cap;
    return FX_OK;
}
static void *h_alloc(void *ctx, uint32_t n) { (void)ctx; return calloc(1, n); }
static void h_free(void *ctx, void *p) { (void)ctx; free(p); }

int main(void) {
    uint8_t fw[32] = {0};
    uint8_t scratch[1024];
    FxIndexMemory mem = {0, h_alloc, h_free};

    /* Control: FX_DISCOVER_PREFLIGHT invokes d_read */
    MockDir mc = {0};
    FxModuleDirectory ioc = {&mc, d_open, d_next, d_close, d_read};
    FxModuleInventory invc = {0};
    assert(fx_modules_discover_accounted_ex(&ioc, fw, 0u, scratch, sizeof(scratch), &invc, mem,
                                            (FxAllocationObserver){0}, (FxAllocationObserver){0},
                                            FX_DISCOVER_PREFLIGHT) == FX_OK);
    assert(mc.read_calls == 1);
    fx_modules_destroy(&invc);

    /* Optimization O1: FX_DISCOVER_ENUMERATE_ONLY performs 0 file reads */
    MockDir mo = {0};
    FxModuleDirectory ioo = {&mo, d_open, d_next, d_close, d_read};
    FxModuleInventory invo = {0};
    assert(fx_modules_discover_accounted_ex(&ioo, fw, 0u, scratch, sizeof(scratch), &invo, mem,
                                            (FxAllocationObserver){0}, (FxAllocationObserver){0},
                                            FX_DISCOVER_ENUMERATE_ONLY) == FX_OK);
    assert(mo.read_calls == 0);
    assert(invo.count == 1u);
    assert(invo.entries[0].preflight_only == 1u);
    assert(invo.entries[0].image_bytes == 0u);
    assert(invo.entries[0].bytes == 256u);
    fx_modules_destroy(&invo);
    puts("ENUM_ONLY_OK");
    return 0;
}
"""
        run = _run_c_harness(
            "enum_only",
            harness,
            ["src/services.c", "src/module.c", "src/sha256.c", "src/memory.c", "src/accounting.c"],
        )
        self.assertIn("ENUM_ONLY_OK", run.stdout)

    def test_address_space_single_pass_resolve(self):
        for port in ("z9_c532", "z63_c201"):
            prefix = "z9" if port == "z9_c532" else "z63"
            harness = f"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#else
#include <sys/mman.h>
#endif
#include "port_common.h"

typedef struct {{
    int calls;
    int fail_at;
}} ProbeCtx;

static int resolve_cb(void *ctx, uintptr_t va, uint32_t flags, uint64_t *pa) {{
    (void)flags;
    ProbeCtx *p = (ProbeCtx *)ctx;
    ++p->calls;
    if (p->fail_at > 0 && p->calls == p->fail_at) return 0;
    *pa = (uint64_t)va;
    return 1;
}}
static int owned_cb(void *ctx, uintptr_t va, uint32_t flags) {{
    (void)ctx; (void)va; (void)flags;
    return 1;
}}

int main(void) {{
#ifdef _WIN32
    void *tables = VirtualAlloc((void *)(uintptr_t)0x200000000ULL, 8u * 4096u, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!tables) tables = VirtualAlloc(NULL, 8u * 4096u, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
#else
    void *tables = NULL;
    {{
        const uintptr_t hints[] = {{
            (uintptr_t)0x20000000ULL,
            (uintptr_t)0x40000000ULL,
            (uintptr_t)0x80000000ULL,
            (uintptr_t)0x100000000ULL,
            (uintptr_t)0x200000000ULL,
            (uintptr_t)0x400000000ULL,
            (uintptr_t)0
        }};
        for (size_t hi = 0; hi < sizeof(hints) / sizeof(hints[0]); ++hi) {{
            int mflags = MAP_PRIVATE | MAP_ANONYMOUS;
#ifdef MAP_32BIT
            if (hints[hi] == 0) mflags |= MAP_32BIT;
#endif
            void *cand = mmap((void *)hints[hi], 8u * 4096u, PROT_READ | PROT_WRITE, mflags, -1, 0);
            if (cand != MAP_FAILED) {{
                if ((uintptr_t)cand < (UINT64_C(1) << 39)) {{
                    tables = cand;
                    break;
                }}
                munmap(cand, 8u * 4096u);
            }}
        }}
    }}
#endif
    assert(tables != NULL && (uintptr_t)tables < (UINT64_C(1) << 39));

    /* 1. Single-pass: 4 pages => exactly 4 resolve calls (not 8) */
    ProbeCtx p = {{0, 0}};
    FxPortAddressSpace s = {{0}};
    assert(fx_port_space_init(&s, tables, 8u, &p, owned_cb) == FX_OK);
    assert(fx_port_space_map_resolved(&s, 0x100000u, 4u * 4096u, FX_PORT_MAP_READ, resolve_cb) == FX_OK);
    assert(p.calls == 4);

    /* 2. First-page failure does not poison unpublished view */
    ProbeCtx p1 = {{0, 1}};
    memset(&s, 0, sizeof(s));
    assert(fx_port_space_init(&s, tables, 8u, &p1, owned_cb) == FX_OK);
    assert(fx_port_space_map_resolved(&s, 0x200000u, 2u * 4096u, FX_PORT_MAP_READ, resolve_cb) == FX_CAPABILITY);
    assert(s.sealed == 0u);

    /* 3. Mid-span failure poisons view (sealed == 2) */
    ProbeCtx p2 = {{0, 2}};
    memset(&s, 0, sizeof(s));
    assert(fx_port_space_init(&s, tables, 8u, &p2, owned_cb) == FX_OK);
    assert(fx_port_space_map_resolved(&s, 0x300000u, 3u * 4096u, FX_PORT_MAP_READ, resolve_cb) == FX_CAPABILITY);
    assert(s.sealed == 2u);
#ifdef _WIN32
    VirtualFree(tables, 0, MEM_RELEASE);
#else
    munmap(tables, 8u * 4096u);
#endif
    puts("ADDR_SINGLE_PASS_OK");
    return 0;
}}
"""
            run = _run_c_harness(
                f"addr_single_{port}",
                harness,
                ["src/platform/common/port_address_space.c", "src/memory.c"],
                extra_flags=["-I", str(ROOT / "src/platform/common"), "-I", str(ROOT / f"src/platform/{port}")],
            )
            self.assertIn("ADDR_SINGLE_PASS_OK", run.stdout)

    def test_about_logo_preserves_backdrop_and_reader_busy(self):
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_about.h"
#include "fenestra_native_display.h"
#include "fenestra_native_scene.h"
#include "fenestra_hooks.h"

static FxNativePage *g_cur_page = NULL;
static _Alignas(8) uint8_t g_surface[0x140];
static _Alignas(8) uint8_t g_ram_lo[1];
static int g_touch_calls = 0;
static int g_paint_calls = 0;
static int g_vg_clear_calls = 0;
static int g_vg_draw_img_calls = 0;
static int g_remove_calls = 0;
static int g_insert_calls = 0;
static int g_measure_busy = 1;
static int16_t g_modal_w = 300;
static int16_t g_modal_h = 120;
static int g_vg_next_img = 1;
static _Alignas(8) uint8_t g_modal_obj[0x100];

static void m_lock(void *m) { (void)m; }
static void m_unlock(void *m) { (void)m; }
static void m_gfx_acq(void) {}
static void m_gfx_rel(void) {}
static void m_base_init(void *o) { (void)o; }
static void m_bind(void *o) { (void)o; }
static uint32_t m_dims(void *o) { (void)o; return 1280u | (800u << 16); }
static uint32_t m_get_vis(void *o) { (void)o; return 1u; }
static void m_set_vis(void *o, uint32_t v) { (void)o; (void)v; }
static uint32_t m_tgt_en_get(uint32_t a, uint32_t b, uint32_t c) { (void)a;(void)b;(void)c; return 1u; }
static void m_tgt_en_set(uint32_t a, uint32_t b, uint32_t c, uint32_t v) { (void)a;(void)b;(void)c;(void)v; }
static uint32_t m_insert(void *s, void *o) { (void)s;(void)o; ++g_insert_calls; return 1u; }
static uint32_t m_remove(void *s, void *o) { (void)s;(void)o; ++g_remove_calls; return 1u; }
static void m_touch_clear(const uint16_t *r, const uint32_t *sz, void *p) { (void)r;(void)sz;(void)p; ++g_touch_calls; }
static void m_paint_rect(const uint16_t *r, const uint32_t *sz, const void *b, void *p) { (void)r;(void)sz;(void)b;(void)p; ++g_paint_calls; }
static uint32_t m_vgi(uint32_t k) { (void)k; return 0u; }
static void m_vggetfv(uint32_t k, int32_t c, void *o) { (void)k; memset(o, 0, (size_t)c * 4u); }
static void m_vgseti(uint32_t k, int32_t v) { (void)k;(void)v; }
static void m_vgsetfv(uint32_t k, int32_t c, const void *v) { (void)k;(void)c;(void)v; }
static void m_vggetmat(void *o) { memset(o, 0, 36u); }
static void m_vgloadmat(const void *m) { (void)m; }
static void m_vgclear(int32_t x, int32_t y, int32_t w, int32_t h) { (void)x;(void)y;(void)w;(void)h; ++g_vg_clear_calls; }
static uint32_t m_vgerr(void) { return 0u; }
static uint32_t m_vg_create_img(uint32_t f, int32_t w, int32_t h, uint32_t q) { (void)f;(void)w;(void)h;(void)q; return (uint32_t)(g_vg_next_img++); }
static void m_vg_destroy_img(uint32_t h) { (void)h; }
static void m_vg_subdata(uint32_t h, const void *p, int32_t s, uint32_t f, int32_t x, int32_t y, int32_t w, int32_t ht) {
    (void)h;(void)p;(void)s;(void)f;(void)x;(void)y;(void)w;(void)ht;
}
static void m_vg_draw_img(uint32_t h) { (void)h; ++g_vg_draw_img_calls; }
static void *m_cur_page(void) { return g_cur_page; }
static void m_rgba_float(uint32_t rgba, void *out) { (void)rgba; memset(out, 0, 16u); }
static uint32_t stub_dummy(void *p) { (void)p; return 1u; }
static void *stub_find_row_keep(uint32_t id, void *parent) {
    (void)parent;
    uint32_t *w = (uint32_t *)(void *)g_modal_obj;
    w[0] = id; w[2] = 4007u; w[3] = 2u;
    uintptr_t dtor = (uintptr_t)stub_dummy;
    memcpy(g_modal_obj + 0x58u, &dtor, sizeof(dtor));
    int16_t b[4] = {0, 0, g_modal_w, g_modal_h};
    memcpy(g_modal_obj + 0xd0, b, sizeof(b));
    return g_modal_obj;
}
static int g_observed_shade = -1;
static uint32_t m_device(uint32_t x) { (void)x; return 0u; }
static void m_rect(uint32_t a, uint32_t b, uint32_t c, void *o) { (void)a;(void)b;(void)c; memset(o, 0, 8u); }
static uint32_t m_empty(const void *r) { (void)r; return 1u; }
static uint32_t m_dispatch_shade(void *o, void *a, void *b) { (void)o;(void)a;(void)b; g_observed_shade = g_modal_obj[0xceu]; return 1u; }
static uint32_t stub_release_text(void *o) { (void)o; return 1u; }
static FxAboutState *g_ab_c3 = NULL;
static uint32_t stub_measure(void *o, int16_t sz[2]) {
    (void)o;
    if (g_measure_busy) return 0u;
    uint32_t col = 0u, max_col = 0u, lines = 1u;
    for (uint32_t i = 0u; g_ab_c3 && i < g_ab_c3->work.units; ++i) {
        if (g_ab_c3->work.text[i] == '\n') {
            if (col > max_col) max_col = col;
            col = 0u;
            ++lines;
        } else {
            ++col;
        }
    }
    if (col > max_col) max_col = col;
    sz[0] = (int16_t)(max_col * 10u);
    sz[1] = (int16_t)(lines * 24u);
    return 1u;
}
static void stub_bounds(void *o, int16_t b[4]) { (void)o; b[0] = 0; b[1] = 0; b[2] = 300; b[3] = 120; }
static void stub_mark_dirty(void *o, uint32_t f) { (void)o;(void)f; }
static void *stub_find_row(uint32_t id, void *parent) {
    (void)parent;
    memset(g_modal_obj, 0, sizeof(g_modal_obj));
    uint32_t *w = (uint32_t *)(void *)g_modal_obj;
    w[0] = id; w[2] = 4007u; w[3] = 2u;
    uintptr_t dtor = (uintptr_t)stub_dummy;
    memcpy(g_modal_obj + 0x58u, &dtor, sizeof(dtor));
    int16_t b[4] = {0, 0, g_modal_w, g_modal_h};
    memcpy(g_modal_obj + 0xd0, b, sizeof(b));
    return g_modal_obj;
}

static int g_mutex = 0;
uint32_t fx_native_vg_create_path(uintptr_t fn) { (void)fn; return 0u; }
const FxNativeDisplayProfile fx_native_display_profile = {
    .ram_begin = (uintptr_t)0x1000u,
    .ram_end = UINTPTR_MAX - 0x1000u,
    .gui_mutex = (uintptr_t)&g_mutex,
    .native_mutex_acquire = (uintptr_t)m_lock,
    .native_mutex_release = (uintptr_t)m_unlock,
    .native_graphics_acquire = (uintptr_t)m_gfx_acq,
    .native_graphics_release = (uintptr_t)m_gfx_rel,
    .native_current_page = (uintptr_t)m_cur_page,
    .gui_draw_body = (uintptr_t)1u,
    .compound_draw = (uintptr_t)2u,
    .second_compound_draw = (uintptr_t)3u,
    .row_draw = (uintptr_t)4u,
    .gui_base_initialize = (uintptr_t)m_base_init,
    .gui_bind_target = (uintptr_t)m_bind,
    .gui_target_dimensions = (uintptr_t)m_dims,
    .gui_get_visible = (uintptr_t)m_get_vis,
    .gui_set_visible = (uintptr_t)m_set_vis,
    .native_graphics_target_enabled = (uintptr_t)m_tgt_en_get,
    .native_graphics_target_enable = (uintptr_t)m_tgt_en_set,
    .gui_object_insert = (uintptr_t)m_insert,
    .gui_object_remove = (uintptr_t)m_remove,
    .native_transparent_clear_rectangle = (uintptr_t)m_touch_clear,
    .native_constant_paint_rectangle = (uintptr_t)m_paint_rect,
    .native_rgba_float_conversion = (uintptr_t)m_rgba_float,
    .vgGeti = (uintptr_t)m_vgi,
    .vgGetfv = (uintptr_t)m_vggetfv,
    .vgSeti = (uintptr_t)m_vgseti,
    .vgSetfv = (uintptr_t)m_vgsetfv,
    .vgGetMatrix = (uintptr_t)m_vggetmat,
    .vgLoadMatrix = (uintptr_t)m_vgloadmat,
    .vgClear = (uintptr_t)m_vgclear,
    .vgGetError = (uintptr_t)m_vgerr,
    .vgCreateImage = (uintptr_t)m_vg_create_img,
    .vgDestroyImage = (uintptr_t)m_vg_destroy_img,
    .vgImageSubData = (uintptr_t)m_vg_subdata,
    .vgDrawImage = (uintptr_t)m_vg_draw_img,
};
FxHookRegistry *fx_native_hooks(void) { return NULL; }
FxSceneLayerRegistry *fx_core_scene_layers(void) { return NULL; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t remote, void *local, uint32_t bytes, uint32_t write) {
    (void)o;(void)remote;(void)local;(void)bytes;(void)write; return FX_CAPABILITY;
}

int main(void) {
    (void)g_ram_lo;

    static FxNativeEvent nav[6] = {{0x297u,0,0,0},{0x298u,0,0,0},{0x29du,0,0,0},{0x2b1u,0,0,0},{0x2c0u,0,0,0},{0x3cau,0,0,0}};
    static uint8_t phdr[340], dhdr[340];
    static FxNativeRow prow, drows[2];
    static FxNativeDescriptor pdesc, ddesc;
    static FxNativePage ppage;
    uint32_t bg = 30u, fg = 31u;
    memcpy(dhdr + 4u, &bg, 4u);
    memcpy(dhdr + 72u, &fg, 4u);
    pdesc = (FxNativeDescriptor){0x80000001u,0,(uintptr_t)phdr,(uintptr_t)&prow,0,1u,{0}};
    ppage.identity = (FX_NATIVE_FENESTRA_PAGE << 16) | 2u;
    ppage.descriptor = (uintptr_t)&pdesc;
    ddesc = (FxNativeDescriptor){0x80000008u,0,(uintptr_t)dhdr,(uintptr_t)drows,0,2u,{0}};
    FxNativeDialogStyle dlg = {&ddesc, drows, 340u, 2u};
    FxNativeMenuProfile prof = {&ppage, &prow, nav, 0x3cau, 0x297u, {0x298u,0x29du,0x2b1u,0x2c0u}, 0x7fffu, FX_NATIVE_FENESTRA_PAGE};
    FxNativeUiReaderProfile rprof = {
        {(uintptr_t)m_cur_page, (uintptr_t)stub_find_row, (uintptr_t)stub_release_text,
         (uintptr_t)stub_mark_dirty, (uintptr_t)stub_dummy, (uintptr_t)stub_dummy, 0x4fc0u},
        (uintptr_t)stub_measure, (uintptr_t)stub_bounds, 720u, 480u
    };
    FxAboutState *ab = (FxAboutState *)calloc(1, sizeof(*ab));
    assert(ab != NULL);
    g_ab_c3 = ab;
    uintptr_t acts[6] = {(uintptr_t)stub_dummy,(uintptr_t)stub_dummy,(uintptr_t)stub_dummy,(uintptr_t)stub_dummy,(uintptr_t)stub_dummy,(uintptr_t)stub_dummy};
    uintptr_t cbs[5] = {(uintptr_t)stub_dummy,(uintptr_t)stub_dummy,(uintptr_t)stub_dummy,(uintptr_t)stub_dummy,(uintptr_t)stub_dummy};
    assert(fx_about_build_pages(ab, &prof, &dlg, &rprof, 4000u, 3900u, 3901u, 3902u,
                                acts, (uintptr_t)stub_dummy, (uintptr_t)stub_dummy, cbs, cbs) == FX_OK);
    assert(atomic_load_explicit(&ab->display.preserve_backdrop, memory_order_acquire) == 1u);

    /* Attach & invoke the real draw callback installed by native_display.c (C3) */
    uintptr_t leaf_cb = (uintptr_t)stub_dummy;
    memcpy(g_surface + 0x48u, &leaf_cb, sizeof(leaf_cb));
    ab->menu.page.surface = (uintptr_t)g_surface;
    ab->menu.page.content = (uintptr_t)g_surface;
    g_cur_page = &ab->menu.page;
    assert(fx_native_display_attach(&ab->display, &ab->menu.page, &ab->logo.scene) == FX_OK);
    assert(g_insert_calls == 1);
    uint32_t (*draw_fn)(void *, void *) = NULL;
    memcpy(&draw_fn, ab->display.object + 0x48u, sizeof(draw_fn));
    assert(draw_fn != NULL);
    assert(draw_fn(ab->display.object, NULL) == 1u);
    assert(g_touch_calls == 0);
    assert(g_paint_calls == 0);
    assert(g_vg_clear_calls == 0);
    assert(g_vg_draw_img_calls == 1);

    /* Detach must NOT clear the menu rows beneath a preserve_backdrop overlay (C3) */
    fx_native_display_detach(&ab->display);
    assert(g_remove_calls == 1);
    assert(g_touch_calls == 0);

    /* Exhaustive FxAboutState reader state-machine checks (R20 findings 1 & 2):
     * (a) initial load + FX_BUSY -> retry=1, step(1) keeps pending=1u (no fake history!) */
    fx_about_select_doc(ab, FX_ABOUT_DOC_LICENSE, "Nikon ZR", "2.00", 200u);
    ab->reader.page.surface = (uintptr_t)g_surface;
    g_cur_page = &ab->reader.page;
    g_measure_busy = 1;
    assert(fx_about_reader_refresh(ab, &rprof) == FX_BUSY);
    assert(ab->pending == 1u && ab->ready == 0u && ab->retry == 1u);
    assert(fx_about_reader_enabled(ab, 0u) == 0 && fx_about_reader_enabled(ab, 1u) == 1);
    assert(fx_about_reader_step(ab, 0u) == 0);
    assert(fx_about_reader_step(ab, 1u) == 1 && ab->pending == 1u);
    /* (b) initial load + zero modal bounds -> FX_STATE, stays ready=0 retry=1 */
    g_measure_busy = 0; g_modal_w = 0; g_modal_h = 0;
    assert(fx_about_reader_refresh(ab, &rprof) == FX_STATE);
    assert(ab->pending == 1u && ab->ready == 0u && ab->retry == 1u && ab->history_len == 0u);
    /* (c) initial load + valid bounds -> FX_OK, ready=1 pending=0 retry=0 history_len=0 */
    g_modal_w = 300; g_modal_h = 120;
    assert(fx_about_reader_refresh(ab, &rprof) == FX_OK);
    assert(ab->pending == 0u && ab->ready == 1u && ab->retry == 0u && ab->history_len == 0u && ab->offset == 0u);
    /* (d) page 1 -> step Next -> FX_BUSY rolls back cleanly (pending=0, retry=0, buttons intact) */
    uint32_t p2 = ab->next;
    assert(p2 > 0u && p2 < ab->doc_bytes);
    assert(fx_about_reader_step(ab, 1u) == 1 && ab->pending == 2u);
    g_measure_busy = 1;
    assert(fx_about_reader_refresh(ab, &rprof) == FX_BUSY);
    assert(ab->pending == 0u && ab->ready == 1u && ab->retry == 0u && ab->offset == 0u && ab->history_len == 0u);
    assert(fx_about_reader_enabled(ab, 0u) == 0 && fx_about_reader_enabled(ab, 1u) == 1);
    /* (e) step to page 2, then try Next -> FX_BUSY, then step Prev MUST go back to page 1 (not page 3!) */
    g_measure_busy = 0;
    assert(fx_about_reader_step(ab, 1u) == 1 && fx_about_reader_refresh(ab, &rprof) == FX_OK);
    assert(ab->offset == p2 && ab->history_len == 1u);
    assert(fx_about_reader_enabled(ab, 0u) == 1 && fx_about_reader_enabled(ab, 1u) == 1);
    uint32_t p3 = ab->next;
    assert(p3 > p2 && p3 < ab->doc_bytes);
    assert(fx_about_reader_step(ab, 1u) == 1);
    g_measure_busy = 1;
    assert(fx_about_reader_refresh(ab, &rprof) == FX_BUSY);
    assert(ab->pending == 0u && ab->retry == 0u && ab->offset == p2 && ab->history_len == 1u);
    g_measure_busy = 0;
    assert(fx_about_reader_step(ab, 0u) == 1 && fx_about_reader_refresh(ab, &rprof) == FX_OK);
    assert(ab->offset == 0u && ab->history_len == 0u);
    /* (f) advance to final page, try Prev -> FX_STATE (zero bounds): Prev stays enabled, Next stays disabled */
    uint32_t guard = 0u;
    while (fx_about_reader_enabled(ab, 1u) && guard++ < 16u) {
        assert(fx_about_reader_step(ab, 1u) == 1 && fx_about_reader_refresh(ab, &rprof) == FX_OK);
    }
    assert(fx_about_reader_enabled(ab, 0u) == 1 && fx_about_reader_enabled(ab, 1u) == 0);
    uint32_t last_off = ab->offset, last_hist = ab->history_len;
    assert(fx_about_reader_step(ab, 0u) == 1);
    g_modal_w = 0;
    assert(fx_about_reader_refresh(ab, &rprof) == FX_STATE);
    assert(ab->pending == 0u && ab->retry == 0u && ab->offset == last_off && ab->history_len == last_hist);
    assert(fx_about_reader_enabled(ab, 0u) == 1 && fx_about_reader_enabled(ab, 1u) == 0);
    /* (g) terminal initial error (FX_ARGUMENT via offset > doc_bytes) never fabricates ready=1 */
    g_modal_w = 300;
    fx_about_select_doc(ab, FX_ABOUT_DOC_OVERVIEW, "Nikon ZR", "2.00", 200u);
    ab->doc_bytes = 0u;
    ab->offset = 1u;
    assert(fx_about_reader_refresh(ab, &rprof) == FX_ARGUMENT);
    assert(ab->ready == 0u && ab->pending == 0u && ab->retry == 0u);
    assert(fx_about_reader_enabled(ab, 0u) == 0 && fx_about_reader_enabled(ab, 1u) == 0);
    /* (h) select_doc clears retry cleanly */
    fx_about_select_doc(ab, FX_ABOUT_DOC_OVERVIEW, "Nikon ZR", "2.00", 200u);
    ab->retry = 1u;
    fx_about_select_doc(ab, FX_ABOUT_DOC_CREDITS, "Nikon ZR", "2.00", 200u);
    assert(ab->retry == 0u && ab->pending == 1u && ab->ready == 0u);
    /* (i) initial load via FX_STATE (no current page) -> retry=1, then open succeeds */
    g_cur_page = NULL;
    assert(fx_about_reader_refresh(ab, &rprof) == FX_STATE);
    assert(ab->ready == 0u && ab->pending == 1u && ab->retry == 1u);
    assert(fx_about_reader_enabled(ab, 1u) == 1 && fx_about_reader_enabled(ab, 0u) == 0);
    g_cur_page = &ab->reader.page;
    assert(fx_about_reader_step(ab, 1u) == 1 && ab->pending == 1u);
    assert(fx_about_reader_refresh(ab, &rprof) == FX_OK);
    assert(ab->ready == 1u && ab->pending == 0u && ab->retry == 0u && ab->history_len == 0u);

    /* fx_native_menu_draw() with backdrop.image == 0 suppresses modal body +0xce shade alpha (F3) */
    g_modal_obj[0xceu] = 0x80u;
    g_observed_shade = -1;
    ab->reader.backdrop.image = 0u;
    FxNativeMenuDrawProfile draw_prof = {
        (uintptr_t)stub_mark_dirty, (uintptr_t)m_dispatch_shade,
        (uintptr_t)m_device, (uintptr_t)m_rect, (uintptr_t)m_empty,
        (uintptr_t)stub_find_row_keep, 0x4fc0u, (uintptr_t)fx_native_backdrop_restore
    };
    assert(fx_native_menu_draw(&draw_prof, &ab->reader.page) == FX_OK);
    assert(g_observed_shade == 0 && g_modal_obj[0xceu] == 0x80u); /* suppressed during draw, restored after */

    free(ab);
    puts("DISPLAY_PRESERVE_AND_BUSY_OK");
    return 0;
}
"""
        run = _run_c_harness(
            "about_display_c3",
            harness,
            ["src/native_display.c", "src/native_display_restore.c", "src/native_display_vg.c", "src/native_menu.c", "src/native_title.c", "src/text_page.c", "src/scene.c", "src/memory.c"],
            extra_flags=["-DFX_PORT_DDR_MIN=UINT64_C(0)", "-DFX_PORT_DDR_MAX=UINT64_C(0x7fffffffffff)"],
        )
        self.assertIn("DISPLAY_PRESERVE_AND_BUSY_OK", run.stdout)

    def test_session_init_zeroes_stacks_and_handles_poison(self):
        import platform_profiles

        for port, prefix, prof_key, magic in (
            ("z9_c532", "z9", "z9-c532", "0x46504d53u"),
            ("z63_c201", "z63", "z63-c201", "0x46504d53u"),
        ):
            fw_id = bytes.fromhex(platform_profiles.PROFILES[prof_key]["module_identity"])
            fw_id_init = "{" + ",".join(str(b) for b in fw_id) + "}"
            with tempfile.TemporaryDirectory(prefix=f"fx_sess_inc_{prefix}_", dir=str(default_tmp_root())) as inc_td:
                inc_dir = Path(inc_td)
                (inc_dir / "platform_port_profile.h").write_text(
                    "#pragma once\n"
                    "#include <stdint.h>\n"
                    "#define FX_PORT_DDR_MIN UINT64_C(0)\n"
                    "#define FX_PORT_DDR_MAX UINT64_C(0x7fffffffffff)\n"
                    "#define FX_PORT_BOOT_DRIVE 'A'\n"
                    "#define FX_PORT_HEAP_ALLOCATE UINT64_C(0x40d30458)\n"
                    "#define FX_PORT_HEAP_RELEASE UINT64_C(0x40d30498)\n"
                    f"#define FX_PORT_TARGET_IDENTITY {fw_id_init}\n",
                    encoding="ascii", newline="\n",
                )
                (inc_dir / "native_translation_impl.h").write_text(
                    "#pragma once\n"
                    "#include <stdint.h>\n"
                    "#define FX_TRANSLATE_EL1_READ 0u\n"
                    "#define FX_TRANSLATE_EL1_WRITE 1u\n"
                    "static inline uint64_t fx_translation_probe(uint64_t va, uint32_t kind) { (void)kind; return (va & ~UINT64_C(4095)) | (UINT64_C(0xff) << 56); }\n",
                    encoding="ascii", newline="\n",
                )
                sess_src = (ROOT / "src/platform/common/port_module_session.c").read_text(encoding="utf-8")
                sess_src = sess_src.replace('#include "../../native_translation_impl.h"', '#include "native_translation_impl.h"')
                sess_src = sess_src.replace(
                    '__asm__ volatile("mrs %0,cntpct_el0; mrs %1,cntfrq_el0":"=r"(count),"=r"(freq));',
                    "count = 1u; freq = 1000u;",
                )
                sess_src = sess_src.replace(
                    '__asm__ volatile("mov %0,sp":"=r"(sp));',
                    "sp = (uintptr_t)s->native_stack + s->layout.native_stack_bytes;",
                )
                sess_file = inc_dir / f"{prefix}_module_session_host.c"
                sess_file.write_text(sess_src, encoding="utf-8", newline="\n")
                harness = f"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "port_worker.h"
#include "port_hal.h"
#include "platform_port_profile.h"
#include "fenestra_exec.h"
#include "fenestra_module_load_buffer.h"

static const FxPortBoardProfile g_sess_board = {{
    .ddr_min = FX_PORT_DDR_MIN, .ddr_max = FX_PORT_DDR_MAX,
    .boot_drive = (uint32_t)(uint8_t)FX_PORT_BOOT_DRIVE,
    .heap_allocate = FX_PORT_HEAP_ALLOCATE, .heap_release = FX_PORT_HEAP_RELEASE,
    .module_identity = FX_PORT_TARGET_IDENTITY,
}};
const FxPortBoardProfile *fx_port_board(void) {{ return &g_sess_board; }}

int fx_port_user_call(uintptr_t e, const void *a, uintptr_t r, uintptr_t sp, FxPortExecContext *c) {{
    (void)e;(void)a;(void)r;(void)sp;(void)c; return 0;
}}
FxResult fx_port_exec_call(FxPortExecContext *c, uintptr_t r, int (*op)(FxPortExecContext *)) {{
    (void)c;(void)r;(void)op; return FX_CAPABILITY;
}}
FxResult fx_port_module_stage(FxPortModuleStage *st, const char *np, const char *lp, uint32_t b,
    const uint8_t *d, uint64_t caps, uint8_t *pb, uint32_t pcap, uint8_t *s, uint32_t scap, uint8_t *img, uint32_t icap, uint64_t now) {{
    (void)st;(void)np;(void)lp;(void)b;(void)d;(void)caps;(void)pb;(void)pcap;(void)s;(void)scap;(void)img;(void)icap;(void)now;
    return FX_CAPABILITY;
}}
FxResult fx_port_module_stage_memory(FxPortModuleStage *st, const char *np, const char *lp, uint32_t b,
    const uint8_t *d, uint64_t caps, uint8_t *pb, uint32_t pcap, uint8_t *img, uint32_t icap, uint64_t now) {{
    (void)st;(void)np;(void)lp;(void)b;(void)d;(void)caps;(void)pb;(void)pcap;(void)img;(void)icap;(void)now;
    return FX_CAPABILITY;
}}
FxResult fx_account_acquire(FxAccountRow *r, uint64_t b, uint64_t u, uint32_t ret) {{ (void)r;(void)b;(void)u;(void)ret; return FX_OK; }}
const uint8_t fx_port_user_return[4] = {{0}};
FxResult fx_loader_activate_mapped(FxLoader *l, FxExecArena *a, uint64_t now) {{ (void)l;(void)a;(void)now; return FX_CAPABILITY; }}
FxResult fx_loader_source_released(FxLoader *l) {{ (void)l; return FX_CAPABILITY; }}
FxResult fx_execution_idle(FxRuntime *r, uint64_t now) {{ (void)r;(void)now; return FX_CAPABILITY; }}
FxResult fx_execution_resume(FxRuntime *r, uint64_t now) {{ (void)r;(void)now; return FX_CAPABILITY; }}
FxResult fx_acquire(FxRuntime *r, uint32_t g, uint64_t now, FxLease *l) {{ (void)r;(void)g;(void)now;(void)l; return FX_CAPABILITY; }}
FxResult fx_release(FxRuntime *r, FxLease l, uint64_t now) {{ (void)r;(void)l;(void)now; return FX_CAPABILITY; }}
FxResult fx_heartbeat(FxRuntime *r, uint64_t now) {{ (void)r;(void)now; return FX_CAPABILITY; }}
FxResult fx_panic(FxRuntime *r, FxResult e, uint64_t elr) {{ (void)r;(void)e;(void)elr; return e; }}
FxResult fx_module_load_buffer_account(FxModuleLoadBuffer *b, FxAccountRow *row) {{ (void)b;(void)row; return FX_OK; }}
FxResult fx_module_load_buffer_open(FxModuleLoadBuffer *b, FxIndexMemory mem, uint32_t bytes) {{ (void)b;(void)mem;(void)bytes; return FX_CAPABILITY; }}
FxResult fx_module_load_buffer_finish(FxModuleLoadBuffer *b, FxFileCard *f, const FxCardReceipt *c, FxResult r) {{ (void)b;(void)f;(void)c;(void)r; return r; }}
const uint8_t __fx_core_code_begin[4096];
const uint8_t __fx_core_code_end[1];

int main(void) {{
    FxModuleStacks stacks = {{65536u, 65536u}};
    FxExecLayout layout;
    assert(fx_port_session_layout_stacks(4096u, 8192u, stacks, &layout) == FX_OK);
    uint32_t sbytes = layout.bytes + 4096u;
    uint8_t *raw = (uint8_t *)malloc(sbytes);
    assert(raw != NULL);
    memset(raw, 0xA5, sbytes);

    uintptr_t sbase = ((uintptr_t)raw + 4095u) & ~(uintptr_t)4095u;
    size_t sprefix = (size_t)(sbase - (uintptr_t)raw) + (size_t)layout.image;
    uint32_t stale[2] = {{{magic}, 1u}};
    memcpy((void *)sbase, stale, sizeof(stale));
    FxPortModuleSession *sess = NULL;
    FxPortSessionBuffers bufs;
    assert(fx_port_session_init_stacks(raw, sbytes, 4096u, 8192u, stacks, &sess, &bufs) == FX_BUSY);

    memset(raw, 0, sprefix);
    memset((void *)(sbase + layout.native_stack), 0x5A, layout.native_stack_bytes);
    memset((void *)(sbase + layout.user_stack), 0x5A, layout.user_stack_bytes);
    sess = NULL;
    assert(fx_port_session_init_stacks(raw, sbytes, 4096u, 8192u, stacks, &sess, &bufs) == FX_OK);
    for (uint32_t i = 0u; i < layout.native_stack_bytes; ++i)
        assert(((uint8_t *)(sbase + layout.native_stack))[i] == 0u);
    for (uint32_t i = 0u; i < layout.user_stack_bytes; ++i)
        assert(((uint8_t *)(sbase + layout.user_stack))[i] == 0u);
    FxPortModuleSession *sess2 = NULL;
    assert(fx_port_session_init_stacks(raw, sbytes, 4096u, 8192u, stacks, &sess2, &bufs) == FX_BUSY);
    free(raw);
    puts("SESSION_ZERO_OK");
    return 0;
}}
"""
                run = _run_c_harness(
                    f"session_zero_{port}",
                    harness,
                    ["src/platform/common/port_address_space.c", "src/exec.c", "src/module.c", "src/sha256.c", "src/memory.c"],
                    extra_flags=[str(sess_file), "-I", str(inc_dir), "-I", str(ROOT / "src/platform/common"), "-I", str(ROOT / f"src/platform/{port}")],
                )
                self.assertIn("SESSION_ZERO_OK", run.stdout)

    def test_file_card_zeroes_buffer_on_open_failure(self):
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "fenestra_file_card.h"

static int32_t f_open(void *c, const char *p, uint32_t m) { (void)c;(void)p;(void)m; return -7; }
static uint32_t f_read(void *c, int32_t fd, void *b, uint32_t n, uint32_t *d) { (void)c;(void)fd;(void)b;(void)n;(void)d; return 1u; }
static uint32_t f_close(void *c, int32_t fd) { (void)c;(void)fd; return 0u; }

int main(void) {
    uint8_t buf[64];
    memset(buf, 0xA5, sizeof(buf));
    FxFileCard card = {0};
    FxTextFiles files = {.open = f_open, .read = f_read, .close = f_close};
    assert(fx_file_card_load_observed(&card, &files, "A:/missing.wlm", "missing.wlm", buf, sizeof(buf), 31u, (FxFileObserver){0}) == FX_IO);
    for (uint32_t i = 0u; i <= 31u; ++i) assert(buf[i] == 0u);
    assert(buf[32] == 0xA5u);
    puts("FILE_CARD_CLEAR_OK");
    return 0;
}
"""
        run = _run_c_harness("file_card_clear", harness, ["src/file_card.c", "src/memory.c"])
        self.assertIn("FILE_CARD_CLEAR_OK", run.stdout)

    def test_zr_c200_text_count_and_editor_events_consistency(self):
        import build_c110_menu
        import platform_profiles

        for tgt, spec in build_c110_menu.ZR_ADDR_MAPS.items():
            ev_keys = [k for k in spec if k.startswith("EV_") and k != "EV_END"]
            ev_vals = [spec[k] for k in ev_keys]
            self.assertEqual(len(ev_vals), len(set(ev_vals)), f"duplicate EV_* IDs in {tgt}: {ev_keys}")
            self.assertNotEqual(spec["ED_CB_334"], spec["ED_CB_2E2"], tgt)
            self.assertNotEqual(spec["ED_CB_336"], spec["ED_CB_334"], tgt)
        self.assertEqual(platform_profiles.PROFILES["zr-c200"]["port"]["STOCK_TEXT_COUNT"], 3491)
        self.assertEqual(build_c110_menu.ZR_ADDR_MAPS["zr-c200"]["EV_334"], 0x335)
        self.assertEqual(build_c110_menu.ZR_ADDR_MAPS["zr-c200"]["EV_336"], 0x337)
        self.assertEqual(build_c110_menu.ZR_ADDR_MAPS["zr-c200"]["ED_CB_334"], 0x4052ecbc)
        self.assertEqual(build_c110_menu.ZR_ADDR_MAPS["zr-c200"]["ED_CB_336"], 0x4052ecc0)

        zr200_fw = os.environ.get("FENESTRA_TEST_ZR200_FW")
        if zr200_fw and Path(zr200_fw).is_file():
            import struct
            buf = Path(zr200_fw).read_bytes()
            base = 0x40160000
            t0, t1 = struct.unpack_from("<QQ", buf, 0x434c5ef0 - base)
            self.assertEqual((t1 - t0) // 4 - 1, platform_profiles.PROFILES["zr-c200"]["port"]["STOCK_TEXT_COUNT"])
            tbl = 0x43e42ca0
            pairs = {}
            for i in range(20):
                ev, cb, _cond, _nxt = struct.unpack_from("<QQQQ", buf, tbl + i * 32 - base)
                if ev == 0x3fe:
                    break
                if ev:
                    pairs[ev] = cb
            spec = build_c110_menu.ZR_ADDR_MAPS["zr-c200"]
            self.assertEqual(pairs[spec["EV_2E2"]], spec["ED_CB_2E2"])
            self.assertEqual(pairs[spec["EV_334"]], spec["ED_CB_334"])
            self.assertEqual(pairs[spec["EV_336"]], spec["ED_CB_336"])
            print("ZR200_ROM_VERIFIED=1")

    def test_dist_and_sdk_license_files_and_targets(self):
        from unittest import mock
        import build_dist
        import export_sdk
        import platform_profiles

        with tempfile.TemporaryDirectory(prefix="fx_lic_test_", dir=str(default_tmp_root())) as td:
            base = Path(td)
            sdk_dir = base / "sdk"
            export_sdk.export(sdk_dir)
            for name in ("LICENSE", "EXCEPTIONS.md", "NOTICE"):
                self.assertEqual((sdk_dir / name).read_bytes(), (ROOT / name).read_bytes())
            readme = (sdk_dir / "README.md").read_text(encoding="utf-8")
            for target in sorted(platform_profiles.PROFILES):
                self.assertIn(f"--target {target}", readme)

            fw = base / "fw.bin"
            fw.write_bytes(b"fw")
            dist_dir = base / "dist"

            def fake_core(out, **_kw):
                boot_path = out / "FENESTRA" / "BOOT.BIN"
                boot_path.parent.mkdir(parents=True, exist_ok=True)
                raw = b"core"
                boot_path.write_bytes(raw)
                return {
                    "abi": 2, "core_abi_sha256": "0" * 64, "core_sha256": "1" * 64,
                    "core_bytes": len(raw), "boot_bytes": len(raw), "rx_bytes": len(raw), "rw_mem_bytes": 0,
                    "total_mem_bytes": len(raw), "reloc_count": 0, "export_count": 0,
                }

            def fake_port(target, _fw, _core_dir, out, **_kw):
                import hashlib
                port_path = out / "FENESTRA" / "PORTS" / "P_TEST00.BIN"
                port_path.parent.mkdir(parents=True, exist_ok=True)
                raw = b"port"
                port_path.write_bytes(raw)
                return {
                    "target": target, "firmware_tag": "TEST00",
                    "boot_file": "FENESTRA/BOOT.BIN", "boot_sha256": hashlib.sha256(b"core").hexdigest(),
                    "port_file": "FENESTRA/PORTS/P_TEST00.BIN",
                    "port_bytes": len(raw), "port_rx_bytes": len(raw), "port_rw_mem_bytes": 0,
                    "port_sha256": hashlib.sha256(raw).hexdigest(), "port_total_mem_bytes": len(raw),
                    "port_reloc_count": 0, "port_core_imports": 0, "veneer_island_bytes": 0,
                    "routes": [], "safe_format_protection": True, "nvm_persistence_guard": True,
                }

            def fake_loader(target, _fw, out, **_kw):
                import hashlib
                out.mkdir(parents=True, exist_ok=True)
                raw = b"ldr"
                (out / "loader.zplugin").write_bytes(raw)
                return {
                    "target": target, "boot_drive": "A", "loader_abi": 3,
                    "boot_file": "FENESTRA/BOOT.BIN",
                    "zplugin_file": "loader.zplugin", "zplugin_bytes": len(raw),
                    "zplugin_sha256": hashlib.sha256(raw).hexdigest(), "zplugin_records": 1,
                    "zplugin_touched_units": [1], "loader_bytes": 100,
                    "loader_capacity": 8192, "loader_headroom_bytes": 8092,
                    "safe_format_protection": True, "nvm_persistence_guard": True,
                }

            with mock.patch.object(build_dist, "build_card_core", side_effect=fake_core), \
                 mock.patch.object(build_dist, "build_card_port", side_effect=fake_port), \
                 mock.patch.object(build_dist, "build_loader", side_effect=fake_loader):
                manifest = build_dist.build_dist({"zr-c200": fw}, dist_dir, include_embedded=False)
            self.assertEqual(manifest["license_files"], ["LICENSE", "EXCEPTIONS.md", "NOTICE"])
            for name in ("LICENSE", "EXCEPTIONS.md", "NOTICE"):
                self.assertEqual((dist_dir / name).read_bytes(), (ROOT / name).read_bytes())

    def test_native_ui_repaint_rows_32_row_full_mask_m22(self):
        """M22: d->count == 32u under structural change must return full UINT32_MAX (bit 31 set)."""
        harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "fenestra_native_ui.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_extensions.h"

void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return 0; }
void fx_native_ui_capture_task(void) {}
uint32_t fx_ui_dispatch_span_links(uint32_t f, uint32_t c) { (void)f;(void)c; return 1u; }
FxResult fx_ui_dispatch_bind_span(FxNativeUiDispatch *d, FxNativeUi *u, FxUiPageSpan *s, FxUiPageRoute *r,
    uint32_t l, uint32_t f, uint32_t c, uint32_t lg) { (void)d;(void)u;(void)s;(void)r;(void)l;(void)f;(void)c;(void)lg; return FX_OK; }
FxNativeUi *fx_ui_dispatch_resolve_page(const FxNativeUiDispatch *d, uint32_t p, uint32_t *l) { (void)d;(void)p;(void)l; return 0; }
FxNativeUi *fx_ui_dispatch_find_page(const FxNativeUiDispatch *d, uint32_t p) { (void)d;(void)p; return 0; }
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};

int main(void) {
    FxNativeUi ui;
    FxNativePage page;
    FxNativeDescriptor desc;
    FxNativeRow rows[32];
    memset(&ui, 0, sizeof(ui));
    memset(&page, 0, sizeof(page));
    memset(&desc, 0, sizeof(desc));
    memset(rows, 0, sizeof(rows));
    ui.row_base = 0x7000u;
    for (uint32_t i = 0u; i < 32u; ++i) rows[i].word[6] = ui.row_base + i;
    desc.rows = (uintptr_t)rows;
    desc.count = 32u;
    page.descriptor = (uintptr_t)&desc;

    /* Exactly 32 rows with structural change MUST set all 32 bits (UINT32_MAX, not 0x7fffffffu)! */
    assert(fx_native_ui_repaint_rows(&ui, &page, FX_NATIVE_UI_STRUCTURE) == UINT32_MAX);
    desc.count = 31u;
    assert(fx_native_ui_repaint_rows(&ui, &page, FX_NATIVE_UI_STRUCTURE) == UINT32_C(0x7fffffff));
    desc.count = 4u;
    assert(fx_native_ui_repaint_rows(&ui, &page, FX_NATIVE_UI_STRUCTURE) == 0xfu);
    assert(fx_native_ui_repaint_rows(&ui, &page, (1u << 2u)) == (1u << 2u));
    puts("UI_REPAINT_M22_OK");
    return 0;
}
"""
        run = _run_c_harness(
            "ui_repaint_m22",
            harness,
            [
                "src/native_ui_values.c", "src/native_ui.c", "src/native_ui_build.c",
                "src/native_ui_callbacks.c", "src/native_ui_editor.c", "src/native_ui_pager.c",
                "src/native_ui_reader.c", "src/native_ui_routes.c", "src/native_editor.c",
                "src/native_menu.c", "src/native_text.c", "src/native_title.c",
                "src/native_font.c", "src/text_fit.c", "src/text_page.c", "src/text_regions.c",
                "src/platform.c", "src/platform_bindings.c", "src/platform_ui_store.c",
                "src/platform_ui_snapshot.c", "src/platform_ui_events.c", "src/binding_store.c",
                "src/module_bus.c", "src/module_manager.c", "src/services.c", "src/ui_document.c",
                "src/module.c", "src/runtime.c", "src/slot_pool.c", "src/capacity.c", "src/extensions.c",
                "src/extensions_providers.c", "src/extensions_streams.c", "src/accounting.c",
                "src/observation.c", "src/ptp.c", "src/native_call.c", "src/stream.c",
                "src/frame_broker.c", "src/overlay_service.c", "src/overlay_file.c",
                "src/overlay_bulk.c", "src/overlay_ranges.c", "src/overlay.c", "src/hud.c",
                "src/sha256.c", "src/memory.c",
            ],
        )
        self.assertIn("UI_REPAINT_M22_OK", run.stdout)

    def test_zr_about_reader_nonrecursive_lock(self):
        # Compile real src/platform/common/port_about_ui.c + src/native_menu.c with a strictly
        # non-recursive GUI_MUTEX mock to verify F1 (zero re-entrant lock) and F3 (shade suppression)
        # across all 3 cameras (Z9, Z6III, ZR).
        with tempfile.TemporaryDirectory(prefix="fx_about_lock_inc_", dir=str(default_tmp_root())) as inc_td:
            inc_dir = Path(inc_td)
            (inc_dir / "platform_port_profile.h").write_text(
                "#pragma once\n#include <stdint.h>\n"
                "extern void test_gui_lock(void *);\nextern void test_gui_unlock(void *);\n"
                "extern void *test_cur_page(void);\nextern void *test_find_row(uint32_t, void *);\n"
                "extern void test_mark_dirty(void *, uint32_t);\n"
                "extern void test_submit(void *, uint32_t, uint32_t);\n"
                "extern int g_test_gui_mutex;\n"
                "#define FX_TARGET_MODEL \"Nikon ZR\"\n#define FX_TARGET_VERSION \"C 1.10\"\n"
                "#define FX_TARGET_RECORD_IDENTITY 110u\n#define FX_PORT_PTP_VERSION_CODE 110u\n"
                "#define FX_PORT_DDR_MIN UINT64_C(0)\n#define FX_PORT_DDR_MAX UINT64_C(0x7fffffffffff)\n"
                "#define FX_PORT_SETUP_PAGE_ID 708u\n#define FX_PORT_SETUP_STOCK_ROW_COUNT 53u\n"
                "#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 50u\n#define FX_PORT_STOCK_TEXT_COUNT 3479u\n"
                "#define FX_PORT_STOCK_LANGUAGE_COUNT 30u\n"
                "#define FX_PORT_GUI_MUTEX ((uintptr_t)&g_test_gui_mutex)\n"
                "#define FX_PORT_GUI_LOCK_FN ((uintptr_t)test_gui_lock)\n"
                "#define FX_PORT_GUI_UNLOCK_FN ((uintptr_t)test_gui_unlock)\n"
                "#define FX_PORT_GUI_CURRENT_PAGE ((uintptr_t)test_cur_page)\n"
                "#define FX_PORT_GUI_FIND_ROW ((uintptr_t)test_find_row)\n"
                "#define FX_PORT_GUI_MARK_DIRTY ((uintptr_t)test_mark_dirty)\n"
                "#define FX_PORT_GUI_COMPOSITOR_SUBMIT ((uintptr_t)test_submit)\n"
                "#define FX_PORT_GUI_COMPOSITOR_CTX ((uintptr_t)&g_test_gui_mutex)\n"
                "#define FX_PORT_GUI_TITLE_CHILD_ID 0x4fb7u\n"
                "#define FX_PORT_FONT_LOCK_FN 0u\n#define FX_PORT_FONT_UNLOCK_FN 0u\n"
                "#define FX_PORT_FONT_ENGINE_PTR 0u\n#define FX_PORT_FONT_SELECT_FN 0u\n"
                "#define FX_PORT_FONT_PREPARE_FN 0u\n#define FX_PORT_FONT_FALLBACK_DATA 0u\n"
                "#define FX_PORT_FONT_FALLBACK_BYTES 0u\n#define FX_PORT_FONT_MEASURE_FN 0u\n"
                "#define FX_PORT_FONT_SET_LAYOUT_FN 0u\n",
                encoding="ascii", newline="\n",
            )
            harness = r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "platform_port_profile.h"
#include "port_state.h"

int g_test_gui_mutex = 0;
static int g_locked = 0, g_max_depth = 0, g_submit_calls = 0, g_dispatch_calls = 0;
static int g_observed_shade = -1, g_refresh_rc = FX_OK;
static int g_prev_en = -1, g_next_en = -1;
static _Alignas(8) uint8_t g_surface[0x140];
static _Alignas(8) uint8_t g_modal[0x100];
static _Alignas(8) uint8_t g_row[0x160];
static FxNativeDescriptor g_desc;
static FxNativeRow g_rows[2];
static FxPortState g_state;
static FxAboutState g_about;
static FxNativeUiReaderProfile g_reader_profile;

void test_gui_lock(void *m) { (void)m; assert(g_locked == 0); g_locked = 1; g_max_depth = 1; }
void test_gui_unlock(void *m) { (void)m; assert(g_locked == 1); g_locked = 0; }
void *test_cur_page(void) { return &g_about.reader.page; }
void *test_find_row(uint32_t id, void *p) { (void)p; return id == 0x4fb7u ? (void *)g_modal : (void *)g_row; }
void test_mark_dirty(void *o, uint32_t f) { (void)o; (void)f; }
static uint32_t test_release_text(void *o) { (void)o; return 0u; }
static uint32_t test_measure(void *o, int16_t *dims) { (void)o; dims[0] = 12; dims[1] = 20; return 1u; }
static void test_bounds(void *o, int16_t *b) { (void)o; b[0] = 0; b[1] = 0; b[2] = 400; b[3] = 200; }
static uint32_t test_obj_dispatch(void *o, void *a, void *b) {
    (void)o; (void)a; (void)b; assert(g_locked == 1); g_observed_shade = g_modal[0xceu]; ++g_dispatch_calls; return 1u;
}
static uint32_t test_device(uint32_t x) { (void)x; return 0u; }
static void test_rect(uint32_t a, uint32_t b, uint32_t c, void *o) { (void)a;(void)b;(void)c; memset(o, 0, 8u); }
static uint32_t test_empty(const void *r) { (void)r; return 1u; }
void test_submit(void *c, uint32_t a, uint32_t b) { (void)c; (void)a; (void)b; assert(g_locked == 1); ++g_submit_calls; }

static FxPortHal g_hal;
static const FxPortBoardProfile g_board = {
    .model = FX_TARGET_MODEL, .version = FX_TARGET_VERSION,
    .record_identity = FX_TARGET_RECORD_IDENTITY,
    .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT,
    .setup_template_row_index = FX_PORT_SETUP_TEMPLATE_ROW_INDEX,
    .stock_text_count = FX_PORT_STOCK_TEXT_COUNT,
    .stock_language_count = FX_PORT_STOCK_LANGUAGE_COUNT,
    .gui_mutex = FX_PORT_GUI_MUTEX,
    .gui_lock_fn = FX_PORT_GUI_LOCK_FN,
    .gui_unlock_fn = FX_PORT_GUI_UNLOCK_FN,
    .gui_current_page = FX_PORT_GUI_CURRENT_PAGE,
    .gui_find_row = FX_PORT_GUI_FIND_ROW,
    .gui_mark_dirty = FX_PORT_GUI_MARK_DIRTY,
    .gui_compositor_submit = FX_PORT_GUI_COMPOSITOR_SUBMIT,
    .gui_compositor_ctx = FX_PORT_GUI_COMPOSITOR_CTX,
    .gui_title_child_id = FX_PORT_GUI_TITLE_CHILD_ID,
};
static const FxPortServicesV4 g_svc = { .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc), .hal = &g_hal, .board = &g_board };
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
void *fx_port_allocate(uint32_t n) { (void)n; return NULL; }
void fx_port_release(void *p) { (void)p; }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *p) { (void)p; return 1u; }
uint32_t fx_port_about_text_base(void) { return 3600u; }
static FxNativeMenu g_core_menu;
static FxNativeFont g_font_scope;
static FxTextRegions g_text_regions;
static FxTextRegion g_about_region;
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_core_menu; }
FxNativeFont *fx_port_core_font(FxPortState *s) { (void)s; return &g_font_scope; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_text_regions; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) { (void)s; (void)slot; return &g_about_region; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *p, const FxNativeRow *r, uint64_t b) {
    (void)s; (void)p; (void)r; (void)b; FxNativeMenuProfile out = {0}; return out;
}
FxResult fx_native_text_regions_add(FxTextRegions *r, FxTextRegion *reg, const void *b, size_t n) { (void)r;(void)reg;(void)b;(void)n; return FX_OK; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; assert(g_locked == 1);
    if (g_refresh_rc == FX_OK) *out = (void *)g_modal;
    return (FxResult)g_refresh_rc;
}
FxResult fx_native_title_prepare(const FxNativeTitleProfile *p, FxNativePage *pg) { (void)p;(void)pg; assert(g_locked == 1); return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *p, FxNativePage *pg, uint32_t r, uint32_t l, uint32_t v, int en, FxNativeUi *u) {
    (void)p;(void)pg;(void)l;(void)v;(void)u; assert(g_locked == 1);
    if (r == FX_ABOUT_READER_PREV) g_prev_en = en;
    if (r == FX_ABOUT_READER_NEXT) g_next_en = en;
    return FX_OK;
}
FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxDemoScene *s) { (void)d;(void)p;(void)s; return FX_OK; }
void fx_native_display_detach(FxNativeDisplay *d) { (void)d; }
FxResult fx_native_backdrop_open(FxNativePage *p) { (void)p; return FX_OK; }
void fx_native_backdrop_close(FxNativePage *p) { (void)p; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p; return FX_EMPTY; }
void fx_native_font_enter(FxNativeFont *f, const FxNativeFontProfile *p, const FxTextRegions *r, const void *q) { (void)f;(void)p;(void)r;(void)q; }
uint32_t fx_native_font_line_metrics(FxNativeFont *f, const FxNativeFontProfile *p, uintptr_t e, uintptr_t l, int32_t d[2]) { (void)f;(void)p;(void)e;(void)l;(void)d; return 0u; }
void fx_native_font_leave(FxNativeFont *f, const FxNativeFontProfile *p) { (void)f;(void)p; }

#include "platform/common/port_about_ui.c"

int main(void) {
    g_reader_profile = (FxNativeUiReaderProfile){
        {(uintptr_t)test_cur_page, (uintptr_t)test_find_row, (uintptr_t)test_release_text,
         (uintptr_t)test_mark_dirty, 0u, 0u, 0x4fb7u},
        (uintptr_t)test_measure, (uintptr_t)test_bounds, 400u, 200u
    };
    g_hal.ui.current_page = test_cur_page;
    g_hal.ui.reader = &g_reader_profile;
    g_hal.ui.menu_draw = (FxNativeMenuDrawProfile){
        (uintptr_t)test_mark_dirty, (uintptr_t)test_obj_dispatch, (uintptr_t)test_device,
        (uintptr_t)test_rect, (uintptr_t)test_empty, (uintptr_t)test_find_row, 0x4fb7u, 0u
    };
    g_rows[0].word[0] = 3900u; g_rows[0].word[6] = FX_ABOUT_READER_PREV;
    g_rows[1].word[0] = 3901u; g_rows[1].word[6] = FX_ABOUT_READER_NEXT;
    g_desc = (FxNativeDescriptor){0x80000008u, 0u, 0u, (uintptr_t)g_rows, 0u, 2u, {0}};
    g_about.reader.page.identity = (FX_NATIVE_ABOUT_READER_PAGE << 16) | 2u;
    g_about.reader.page.surface = (uintptr_t)g_surface;
    g_about.reader.page.descriptor = (uintptr_t)&g_desc;
    memset(g_about.doc_buf, 'A', 120u);
    g_about.doc_buf[120u] = 0;
    g_about.doc_bytes = 120u;
    g_about.ready = 1u;
    g_about.offset = 0u;
    g_about.next = 60u;
    int16_t mb[4] = {0, 0, 400, 200};
    memcpy(g_modal + 0xd0u, mb, sizeof(mb));
    atomic_store(&g_about.initialized, 1u);
    atomic_store(&g_state.about, &g_about);
    g_modal[0xceu] = 0x80u;

    /* 1. FX_BUSY leaves modal untouched, single non-recursive lock */
    g_refresh_rc = FX_BUSY;
    assert(about_reader_step(1u) == 1u);
    assert(g_locked == 0 && g_dispatch_calls == 0 && g_submit_calls == 0);

    /* 2. FX_OK updates rows, suppresses shade alpha +0xce when backdrop empty, single non-recursive lock,
     * and M06: stepping onto the last page enables Prev (1) and disables Next (0)! */
    g_refresh_rc = FX_OK;
    assert(about_reader_step(1u) == 1u);
    assert(g_locked == 0 && g_max_depth == 1 && g_dispatch_calls >= 1 && g_submit_calls == 1);
    assert(g_observed_shade == 0 && g_modal[0xceu] == 0x80u);
    assert(g_prev_en == 1 && g_next_en == 0);
    puts("PORT_ABOUT_NONREC_LOCK_OK");
    return 0;
}
"""
            run = _run_c_harness(
                "port_about_nonrec_lock",
                harness,
                ["src/native_menu.c", "src/text_page.c", "src/memory.c"],
                extra_flags=["-I", str(inc_dir), "-I", str(ROOT / "src/platform/common"), "-I", str(ROOT / "src")],
            )
            self.assertIn("PORT_ABOUT_NONREC_LOCK_OK", run.stdout)


if __name__ == "__main__":
    unittest.main()
