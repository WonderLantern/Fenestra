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

CLANG = shutil.which("clang") or r"D:\mingw64\bin\clang.exe"


def _run_c_harness(name: str, src: str, sources: list[str], extra_flags: list[str] | None = None) -> subprocess.CompletedProcess:
    tmp_root = Path(os.environ.get("FENESTRA_TMP_DIR") or r"D:\CodexWork\tmp")
    tmp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"fx_{name}_", dir=str(tmp_root)) as td:
        tdir = Path(td)
        cfile = tdir / f"{name}.c"
        exe = tdir / f"{name}.exe"
        cfile.write_text(src, encoding="utf-8", newline="\n")
        cmd = [
            CLANG, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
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


@unittest.skipUnless(Path(CLANG).exists(), "clang not available")
class PerfAndAboutTests(unittest.TestCase):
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
    uintptr_t acts[6] = {(uintptr_t)row_noop, (uintptr_t)row_noop, (uintptr_t)row_noop,
                         (uintptr_t)row_noop, (uintptr_t)row_noop, (uintptr_t)row_noop};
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

    /* 4. License and Credits content match PolyForm NC 1.0.0 + EXCEPTIONS.md + NOTICE */
    fx_about_select_doc(ab, FX_ABOUT_DOC_LICENSE, "Nikon ZR", "2.00", 0x00010200u);
    assert(strstr(ab->doc_buf, "PolyForm Noncommercial License 1.0.0") != NULL);
    assert(strstr(ab->doc_buf, "EXCEPTIONS.md") != NULL);
    assert(strstr(ab->doc_buf, "Derivative .wlm modules") != NULL);
    assert(strstr(ab->doc_buf, "GPL") == NULL);
    assert(strstr(ab->doc_buf, "CC-BY") == NULL);

    fx_about_select_doc(ab, FX_ABOUT_DOC_CREDITS, "Nikon Z9", "5.33", 0x00090533u);
    assert(strstr(ab->doc_buf, "Required Notice: Fenestra (Copyright the Fenestra contributors). Not affiliated with or endorsed by Nikon or RED.") != NULL);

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
#include "{prefix}_c{'532' if prefix == 'z9' else '201'}/address_space.h"
"""
            # Check exact header path
            hdr = "address_space.h"
            harness = f"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <windows.h>
#include "{hdr}"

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
    void *tables = VirtualAlloc((void *)(uintptr_t)0x200000000ULL, 8u * 4096u, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!tables) tables = VirtualAlloc(NULL, 8u * 4096u, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    assert(tables != NULL && (uintptr_t)tables < (UINT64_C(1) << 39));

    /* 1. Single-pass: 4 pages => exactly 4 resolve calls (not 8) */
    ProbeCtx p = {{0, 0}};
    Fx{prefix.capitalize()}AddressSpace s = {{0}};
    assert(fx_{prefix}_space_init(&s, tables, 8u, &p, owned_cb) == FX_OK);
    assert(fx_{prefix}_space_map_resolved(&s, 0x100000u, 4u * 4096u, FX_{prefix.upper()}_MAP_READ, resolve_cb) == FX_OK);
    assert(p.calls == 4);

    /* 2. First-page failure does not poison unpublished view */
    ProbeCtx p1 = {{0, 1}};
    memset(&s, 0, sizeof(s));
    assert(fx_{prefix}_space_init(&s, tables, 8u, &p1, owned_cb) == FX_OK);
    assert(fx_{prefix}_space_map_resolved(&s, 0x200000u, 2u * 4096u, FX_{prefix.upper()}_MAP_READ, resolve_cb) == FX_CAPABILITY);
    assert(s.sealed == 0u);

    /* 3. Mid-span failure poisons view (sealed == 2) */
    ProbeCtx p2 = {{0, 2}};
    memset(&s, 0, sizeof(s));
    assert(fx_{prefix}_space_init(&s, tables, 8u, &p2, owned_cb) == FX_OK);
    assert(fx_{prefix}_space_map_resolved(&s, 0x300000u, 3u * 4096u, FX_{prefix.upper()}_MAP_READ, resolve_cb) == FX_CAPABILITY);
    assert(s.sealed == 2u);
    VirtualFree(tables, 0, MEM_RELEASE);
    puts("ADDR_SINGLE_PASS_OK");
    return 0;
}}
"""
            run = _run_c_harness(
                f"addr_single_{port}",
                harness,
                [f"src/platform/{port}/address_space.c", "src/memory.c"],
                extra_flags=["-I", str(ROOT / f"src/platform/{port}")],
            )
            self.assertIn("ADDR_SINGLE_PASS_OK", run.stdout)

    def test_z9_z63_menu_source_wiring_sanity(self):
        # Quick static check that z9/z63/zr all wire FX_NATIVE_ABOUT_PAGE & single-open cleanly.
        for rel in ("src/platform/zr_c110/menu.c", "src/platform/z9_c532/menu.c", "src/platform/z63_c201/menu.c"):
            txt = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("FX_NATIVE_ABOUT_PAGE", txt)
            self.assertIn("FX_NATIVE_ABOUT_READER_PAGE", txt)
            self.assertIn("fx_about_build_pages", txt)
            self.assertIn("fx_about_menu_text", txt)
        for rel in ("src/platform/z9_c532/menu.c", "src/platform/z63_c201/menu.c", "src/platform/zr_c110/services.c"):
            txt = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("FX_DISCOVER_ENUMERATE_ONLY", txt)
        self.assertIn("single_open_preflight", (ROOT / "src/platform/zr_c110/demo_worker.c").read_text(encoding="utf-8"))
        self.assertIn("single_open_read", (ROOT / "src/platform/zr_c110/demo_worker.c").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
