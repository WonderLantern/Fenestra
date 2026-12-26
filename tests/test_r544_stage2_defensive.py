"""Regression tests for Stage-2 Core Defensive Hardening (R337, R46/R57, R21-02, R21-01, R116, R128)."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


def _run_host_c(tc: unittest.TestCase, sources: list[str], code: str) -> str:
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('host C compiler unavailable')
        tc.skipTest('host C compiler unavailable')
    tmp_root = os.environ.get('FENESTRA_TMP_DIR') or None
    if tmp_root:
        Path(tmp_root).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fenestra-s2-def-', dir=tmp_root) as tmp:
        td = Path(tmp)
        src = td / 'defensive_driver.c'
        exe = td / ('defensive_driver.exe' if os.name == 'nt' else 'defensive_driver')
        src.write_text(code, encoding='utf-8', newline='\n')
        san_flags = []
        if 'clang' in Path(cc).name.lower():
            san_flags = ['-fsanitize=undefined', '-fsanitize-trap=undefined']
        cmd = [
            cc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-D_CRT_SECURE_NO_WARNINGS',
            *san_flags,
            '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
            str(src), *[str(ROOT / s) for s in sources],
            '-o', str(exe),
        ]
        comp = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
        if comp.returncode != 0:
            raise AssertionError(f'C compile failed ({comp.returncode}):\n{comp.stdout}\n{comp.stderr}')
        run = subprocess.run([str(exe)], cwd=ROOT, capture_output=True, text=True, timeout=60)
        if run.returncode != 0:
            raise AssertionError(f'C test failed ({run.returncode}):\nstdout={run.stdout}\nstderr={run.stderr}')
        return run.stdout


class Stage2DefensiveHardeningTests(unittest.TestCase):
    def test_r337_and_r46_native_display_restore_and_ungated_detach(self) -> None:
        """R337 (depth 64 + pre-clear validation) & R46/R57 (ungated detach removal verify)."""
        code = r'''
#include "fenestra_native_display.h"
#include "fenestra_native_menu.h"
#include "fenestra_native_scene.h"
#include "fenestra_hooks.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef struct {
    FxNativePage pages[70];
    _Alignas(8) unsigned char objects[140][512];
} Arena;
static Arena g_arena;
static uint32_t g_draw_order[140], g_draw_count = 0u, g_paint_count = 0u, g_bind_count = 0u;
static int g_remove_fails = 0;
static void *g_attached_obj = NULL;

FxHookRegistry *fx_native_hooks(void) { return NULL; }
FxSceneLayerRegistry *fx_core_scene_layers(void) { return NULL; }
uint32_t fx_native_vg_create_path(uintptr_t fn) { (void)fn; return 0u; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t a, void *b, uint32_t c, uint32_t d) {
    (void)o; (void)a; (void)b; (void)c; (void)d; return FX_CAPABILITY;
}

static uint32_t obj_id(void *p) {
    uintptr_t d = (uintptr_t)p - (uintptr_t)g_arena.objects;
    assert(d < sizeof(g_arena.objects) && (d % 512u) == 0u);
    return (uint32_t)(d / 512u);
}
static void m_lock(void *m) { (void)m; }
static void m_unlock(void *m) { (void)m; }
static void m_bind(void *p) { (void)p; ++g_bind_count; }
static uint32_t m_dim(void *p) { (void)p; return 640u | (480u << 16u); }
static void m_paint(const uint16_t *rect, const uint32_t *s, const void *brush, void *u) {
    (void)rect; (void)s; (void)brush; (void)u; ++g_paint_count;
}
static uint32_t m_dispatch(void *p, void *clip, void *u) {
    (void)clip; (void)u;
    assert(g_draw_count < 140u);
    g_draw_order[g_draw_count++] = obj_id(p);
    return 0u;
}
static void m_dirty(void *p, uint32_t v) { (void)p; assert(v == 1u); }
static uint32_t m_dev(uint32_t v) { (void)v; return 1u; }
static void m_rect(uint32_t a, uint32_t b, uint32_t dev, void *p) {
    (void)a; (void)b; (void)dev;
    ((uint16_t *)p)[2] = 640u; ((uint16_t *)p)[3] = 480u;
}
static uint32_t m_empty(const void *p) { (void)p; return 0u; }
static uint32_t m_remove(void *surf, void *obj) {
    (void)surf;
    if (!g_remove_fails && g_attached_obj == obj) g_attached_obj = NULL;
    return g_remove_fails ? 1u : 0u;
}
static void *m_find_row(uint32_t id, void *surf) {
    (void)id; (void)surf;
    return g_attached_obj;
}

const FxNativeDisplayProfile fx_native_display_profile = {
    .ram_begin = (uintptr_t)&g_arena,
    .ram_end = (uintptr_t)(&g_arena + 1),
    .native_mutex_acquire = (uintptr_t)m_lock,
    .native_mutex_release = (uintptr_t)m_unlock,
    .gui_bind_target = (uintptr_t)m_bind,
    .gui_target_dimensions = (uintptr_t)m_dim,
    .native_constant_paint_rectangle = (uintptr_t)m_paint,
    .native_object_dispatch = (uintptr_t)m_dispatch,
    .gui_object_remove = (uintptr_t)m_remove,
    .native_menu_find_row_by_id = (uintptr_t)m_find_row,
    .compound_draw = 1u,
    .second_compound_draw = 2u,
    .row_draw = 3u,
    .row_children_offset = 0x130u,
};

static void setup_chain(uint32_t n) {
    memset(&g_arena, 0, sizeof(g_arena));
    g_draw_count = g_paint_count = g_bind_count = 0u;
    for (uint32_t i = 0u; i < n; ++i) {
        g_arena.pages[i].previous = i ? (uintptr_t)&g_arena.pages[i - 1u] : 0u;
        g_arena.pages[i].surface = (uintptr_t)g_arena.objects[2u * i];
        g_arena.pages[i].content = (uintptr_t)g_arena.objects[2u * i + 1u];
        *(uintptr_t *)(g_arena.objects[2u * i] + 0x48u) = 0x10000u;
        *(uintptr_t *)(g_arena.objects[2u * i + 1u] + 0x48u) = 0x10000u;
    }
}

int main(void) {
    FxNativeMenuDrawProfile p = {
        .dirty = (uintptr_t)m_dirty, .dispatch = (uintptr_t)m_dispatch,
        .device = (uintptr_t)m_dev, .rectangle = (uintptr_t)m_rect,
        .empty = (uintptr_t)m_empty, .restore = (uintptr_t)fx_native_menu_restore,
    };

    /* 1. R337: depths 1, 8, 9, 32, 64 all restore cleanly with paint_count==1 and full draw order! */
    const uint32_t ok_depths[5] = {1u, 8u, 9u, 32u, 64u};
    for (uint32_t k = 0u; k < 5u; ++k) {
        uint32_t n = ok_depths[k];
        setup_chain(n);
        FxResult r = fx_native_menu_draw(&p, &g_arena.pages[n - 1u]);
        if (r != FX_OK || g_paint_count != 1u || g_draw_count != 2u * n) {
            fprintf(stderr, "R337 REPRO: depth=%u got r=%d paint=%u draw=%u\n", n, (int)r, g_paint_count, g_draw_count);
            return 10;
        }
        for (uint32_t j = 0u; j < 2u * n; ++j) {
            if (g_draw_order[j] != j || g_arena.objects[j][0x3cu] != 1u) return 11;
        }
    }

    /* 2. R337 pre-clear validation: depth 65, cycle, and out-of-RAM previous MUST return FX_INTEGRITY with paint_count==0! */
    setup_chain(65u);
    if (fx_native_menu_restore(&g_arena.pages[64]) != FX_INTEGRITY || g_paint_count != 0u || g_draw_count != 0u) {
        fprintf(stderr, "R337 PRE-CLEAR REPRO: depth65 paint=%u draw=%u\n", g_paint_count, g_draw_count);
        return 12;
    }
    setup_chain(4u);
    g_arena.pages[0].previous = (uintptr_t)&g_arena.pages[2];
    if (fx_native_menu_restore(&g_arena.pages[3]) != FX_INTEGRITY || g_paint_count != 0u || g_draw_count != 0u) {
        fprintf(stderr, "R337 PRE-CLEAR REPRO: cycle paint=%u draw=%u\n", g_paint_count, g_draw_count);
        return 13;
    }
    setup_chain(3u);
    g_arena.pages[0].previous = (uintptr_t)0x1000u; /* outside native_ram */
    if (fx_native_menu_restore(&g_arena.pages[2]) != FX_INTEGRITY || g_paint_count != 0u || g_draw_count != 0u) {
        fprintf(stderr, "R337 PRE-CLEAR REPRO: oob paint=%u draw=%u\n", g_paint_count, g_draw_count);
        return 14;
    }

    /* 3. R46/R57: ungated FxNativeDisplay (d.gate == NULL) MUST verify removal via find_row_by_id! */
    static FxNativeDisplay disp;
    memset(&disp, 0, sizeof(disp));
    disp.surface = g_arena.objects[0];
    disp.object_id = 0x7fe0u;
    disp.width = 640u;
    disp.height = 480u;
    disp.gate = NULL; /* ungated, e.g. About logo */
    atomic_store(&disp.attached, 1u);
    g_attached_obj = disp.object;
    g_remove_fails = 1;
    fx_native_display_detach(&disp);
    if (atomic_load(&disp.attached) != 1u) {
        fprintf(stderr, "R46/R57 REPRO: ungated detach cleared attached=0 despite failed removal!\n");
        return 20;
    }
    g_remove_fails = 0;
    fx_native_display_detach(&disp);
    if (atomic_load(&disp.attached) != 0u) return 21;

    puts("R337_R46_OK");
    return 0;
}
'''
        out = _run_host_c(self, ['src/native_display.c', 'src/native_display_restore.c', 'src/native_display_vg.c', 'src/native_menu.c', 'src/scene.c', 'src/memory.c'], code)
        self.assertIn('R337_R46_OK', out)

    def test_r21_02_nor_window_read_propagates_fx_close(self) -> None:
        """R21-02: fx_nor_window_read & fx_nor_view_read must never swallow chunk-2 FX_CLOSE into FX_OK."""
        code = r'''
#include "fenestra_nor.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int32_t g_mutex = 7;
static uint32_t g_calls = 0u;
static int g_mode = 0; /* 1 = unlock fail on chunk 2 (FX_CLOSE), 2 = try_lock busy on chunk 2 (FX_BUSY) */

static int32_t m_try_lock(int32_t m) {
    (void)m;
    ++g_calls;
    if (g_mode == 2 && g_calls == 2u) return -50;
    return 0;
}
static int32_t m_unlock(int32_t m) {
    (void)m;
    if (g_mode == 1 && g_calls == 2u) return -1;
    return 0;
}
static FxResult m_words(void *ctx, uint64_t mapped, uint64_t phys, uint32_t *out, uint32_t count) {
    (void)ctx; (void)mapped; (void)phys;
    for (uint32_t i = 0u; i < count; ++i) out[i] = 0x11223344u;
    return FX_OK;
}

int main(void) {
    FxNorGuard guard = {&g_mutex, m_try_lock, m_unlock, {NULL, m_words}};
    FxNorWindow win = {{0x10000000ULL, 0x20000000ULL, 0u, 4096u}, {&guard, fx_nor_guarded_words}};
    uint8_t buf[512];
    uint32_t actual = 999u;

    /* Chunk 2 unlock error -> MUST propagate FX_CLOSE with actual=0 (never FX_OK with 256)! */
    g_calls = 0u; g_mode = 1;
    FxResult r = fx_nor_window_read(&win, 0u, buf, sizeof(buf), &actual);
    if (r != FX_CLOSE || actual != 0u) {
        fprintf(stderr, "R21-02 REPRO: window_read got r=%d actual=%u (expected FX_CLOSE/0)\n", (int)r, actual);
        return 10;
    }

    /* Via fx_nor_view_read: must also surface exact FX_CLOSE (not FX_IO or FX_OK)! */
    FxNorView view;
    FxOverlayRangeIO io = {&win, fx_nor_window_read};
    uint8_t app[32] = {0};
    uint32_t req = 0u;
    if (fx_nor_view_init(&view, io, 0u, 4096u, app, NULL, 0u, NULL, 0u, &req) != FX_OK) return 11;
    g_calls = 0u; g_mode = 1; actual = 999u;
    r = fx_nor_view_read(&view, 0u, buf, sizeof(buf), &actual);
    if (r != FX_CLOSE || actual != 0u) {
        fprintf(stderr, "R21-02 REPRO: view_read got r=%d actual=%u (expected FX_CLOSE/0)\n", (int)r, actual);
        return 12;
    }

    /* Control: chunk 2 transient FX_BUSY preserves partial-read contract (FX_OK, actual=256). */
    g_calls = 0u; g_mode = 2; actual = 0u;
    r = fx_nor_window_read(&win, 0u, buf, sizeof(buf), &actual);
    if (r != FX_OK || actual != 256u) return 13;

    puts("R21_02_OK");
    return 0;
}
'''
        out = _run_host_c(self, ['src/nor.c', 'src/overlay_ranges.c', 'src/sha256.c', 'src/memory.c'], code)
        self.assertIn('R21_02_OK', out)

    def test_r21_01_and_r116_native_font_restore_error_handling(self) -> None:
        """R21-01 & R116: retain saved handle on select_font restore error; propagate set_layout restore error."""
        code = r'''
#include "fenestra_native_font.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint8_t g_engine_mem[0x200];
static uintptr_t g_engine_root = (uintptr_t)g_engine_mem;
static uint32_t g_select_rc = 0u;
static uintptr_t g_current_slot3 = 0x5000u;
static uint32_t g_set_calls = 0u;
static uint32_t g_set_restore_rc = 0u;
static int32_t g_layout_mem[16];
static uint32_t g_measure_calls = 0u;

static void m_lock(void) {}
static void m_unlock(void) {}
static uintptr_t m_open_font(uintptr_t eng, uint32_t a, uintptr_t data, uint32_t bytes) {
    (void)eng; (void)a; (void)data; (void)bytes;
    return 0x9000u;
}
static uint32_t m_select_font(uintptr_t eng, uintptr_t face, uint32_t slot) {
    (void)eng; (void)slot;
    if (g_select_rc != 0u) return g_select_rc;
    g_current_slot3 = face;
    return 0u;
}
static uint32_t m_measure(uintptr_t eng, uintptr_t lay, int32_t dim[2]) {
    (void)eng; (void)lay;
    ++g_measure_calls;
    if (g_measure_calls == 1u) { dim[0] = 20; dim[1] = 0; }
    else { dim[0] = 20; dim[1] = 48; }
    return 0u;
}
static uint32_t m_set_layout(uintptr_t lay, uint32_t k, const int32_t b[2]) {
    (void)lay; (void)k;
    ++g_set_calls;
    if (g_set_calls == 2u && g_set_restore_rc != 0u) return g_set_restore_rc;
    g_layout_mem[4] = b[0];
    g_layout_mem[5] = b[1];
    return 0u;
}

int main(void) {
    *(uintptr_t *)(g_engine_mem + 0x100u) = 0x5000u;
    uint16_t fallback_str[4] = {'H', 'i', 0, 0};
    FxTextRegions reg;
    FxTextRegion node;
    memset(&reg, 0, sizeof(reg));
    memset(&node, 0, sizeof(node));
    if (fx_text_regions_add(&reg, &node, fallback_str, sizeof(fallback_str)) != FX_OK) return 9;
    uint8_t req_fb[0x30] = {0};
    *(uintptr_t *)(req_fb + 0x20u) = (uintptr_t)fallback_str;
    uint8_t req_stock[0x30] = {0};

    FxNativeFontProfile prof = {0};
    prof.lock = (uintptr_t)m_lock;
    prof.unlock = (uintptr_t)m_unlock;
    prof.engine_root = (uintptr_t)&g_engine_root;
    prof.open_font = (uintptr_t)m_open_font;
    prof.select_font = (uintptr_t)m_select_font;
    prof.measure = (uintptr_t)m_measure;
    prof.set_layout = (uintptr_t)m_set_layout;
    prof.fallback_data = (uintptr_t)fallback_str;
    prof.fallback_bytes = sizeof(fallback_str);

    FxNativeFont st;
    memset(&st, 0, sizeof(st));

    /* 1. R21-01: select_font restore failure on leave() MUST retain s.active=1 & s.saved_valid=1 & s.saved=0x5000! */
    fx_native_font_enter(&st, &prof, &reg, req_fb);
    if (!st.active || !st.saved_valid || st.saved != 0x5000u || g_current_slot3 != 0x9000u) return 10;
    g_select_rc = 7u;
    fx_native_font_leave(&st, &prof);
    if (!st.active || !st.saved_valid || st.saved != 0x5000u || st.error != 7u) {
        fprintf(stderr, "R21-01 REPRO: active=%u saved_valid=%u saved=%llx error=%u\n",
                st.active, st.saved_valid, (unsigned long long)st.saved, st.error);
        return 11;
    }
    /* Next non-fallback enter with healthy select_font automatically restores original stock handle 0x5000! */
    g_select_rc = 0u;
    fx_native_font_enter(&st, &prof, &reg, req_stock);
    if (st.active != 0u || g_current_slot3 != 0x5000u) return 12;
    fx_native_font_leave(&st, &prof);
    if (st.saved_valid != 0u) return 13;

    /* 2. R116: set_layout restore failure MUST NOT return 0! */
    fx_native_font_enter(&st, &prof, &reg, req_fb);
    g_layout_mem[4] = 100; g_layout_mem[5] = 24;
    g_set_calls = 0u; g_measure_calls = 0u; g_set_restore_rc = 9u;
    int32_t dim[2] = {0, 0};
    uint32_t mr = fx_native_font_line_metrics(&st, &prof, g_engine_root, (uintptr_t)g_layout_mem, dim);
    if (mr != 9u || st.error != 9u) {
        fprintf(stderr, "R116 REPRO: line_metrics swallowed restore failure mr=%u error=%u\n", mr, st.error);
        return 20;
    }
    /* Healthy control succeeds and updates dimensions. */
    g_layout_mem[4] = 100; g_layout_mem[5] = 24;
    g_set_calls = 0u; g_measure_calls = 0u; g_set_restore_rc = 0u;
    dim[0] = dim[1] = 0;
    mr = fx_native_font_line_metrics(&st, &prof, g_engine_root, (uintptr_t)g_layout_mem, dim);
    if (mr != 0u || dim[1] != 48 || g_layout_mem[5] != 24) return 21;
    fx_native_font_leave(&st, &prof);

    puts("R21_01_R116_OK");
    return 0;
}
'''
        out = _run_host_c(self, ['src/native_font.c', 'src/text_regions.c', 'src/memory.c'], code)
        self.assertIn('R21_01_R116_OK', out)

    def test_r128_native_linux_receive_masks_low16_opcodes(self) -> None:
        """R128: native_linux receive() masks low 16 bits uniformly for op1 (log), op2 (complete), and release."""
        code = r'''
#include "fenestra_native_linux.h"
#include "fenestra_memory.h"
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static _Alignas(64) uint8_t g_pool[4096];
static FxLinuxBridge g_state;
static uint8_t g_ready = 1u;
static uint64_t g_pool_addr = (uint64_t)(uintptr_t)g_pool;
static uint32_t g_pool_size = sizeof(g_pool);
static _Atomic uintptr_t g_callback = 0u;
static uintptr_t g_queue_slot = 0u;
static uint32_t g_stock_recv_calls = 0u;

void fx_rtos_revoke(void) {}
uint32_t fx_rtos_request(const uint8_t *in, uint32_t n, uint8_t *out, uint32_t *out_n) {
    (void)in; (void)n; (void)out; if (out_n) *out_n = 0u; return 0u;
}
int fx_native_ram_contains(const void *p, uint32_t bytes, uint32_t align) {
    (void)p; (void)bytes; (void)align; return 1;
}
static FxLinuxBridge *m_state(void) { return &g_state; }
static uint32_t m_stock_recv(uint32_t op, const uint8_t *pay) {
    (void)op; (void)pay; ++g_stock_recv_calls; return 0u;
}
static uint8_t *m_alloc(uint32_t n) { (void)n; return NULL; }
static void m_rel(void *p) { (void)p; }
static int32_t m_off(const void *p) { return (int32_t)((uintptr_t)p - (uintptr_t)g_pool); }
static int32_t m_trylock(void *l) { (void)l; return 0; }
static int32_t m_unlock(void *l) { (void)l; return 0; }
static int32_t m_enq(uintptr_t q, const void *m, uint32_t w) { (void)q; (void)m; (void)w; return 0; }
static int32_t m_notify(uintptr_t q) { (void)q; return 0; }

const FxNativeLinuxProfile fx_native_linux_profile = {
    .state = m_state,
    .ready = &g_ready,
    .pool_address = &g_pool_addr,
    .pool_size = &g_pool_size,
    .queue = &g_queue_slot,
    .callback = &g_callback,
    .receive = m_stock_recv,
    .allocate = m_alloc,
    .release = m_rel,
    .offset = m_off,
    .try_lock = m_trylock,
    .unlock = m_unlock,
    .enqueue = m_enq,
    .notify = m_notify,
    .pool = (uint64_t)(uintptr_t)g_pool,
    .pool_bytes = sizeof(g_pool),
    .queue_block_end = (uint64_t)(uintptr_t)(g_pool + sizeof(g_pool)),
    .release_opcode = 4u,
};

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    atomic_store(&g_callback, (uintptr_t)m_stock_recv);
    uint8_t req[12] = {0}, out[128] = {0};
    uint32_t out_n = 0u;
    fx_ptp_put32(req, 1u);       /* op=1 calls install(s) */
    fx_ptp_put64(req + 4u, 77u); /* nonzero nonce */
    (void)fx_linux_request(req, 12u, out, &out_n);
    uintptr_t hooked = atomic_load(&g_callback);
    if (hooked == (uintptr_t)m_stock_recv) {
        fprintf(stderr, "setup error: receive hook not installed\n");
        return 9;
    }
    uint32_t (*recv_fn)(uint32_t, const uint8_t *) = (uint32_t (*)(uint32_t, const uint8_t *))hooked;

    /* Simulate running command, deliver op1 log and op2 completion with nonzero upper-16 bits! */
    atomic_store(&g_state.command_running, 1u);
    memcpy(g_pool + 512u, "[Linux]HELLO_R128", 18u);
    uint8_t payload[8] = {0};
    fx_ptp_put32(payload, 512u);
    (void)recv_fn(0x00030001u, payload);
    if (g_state.log_end != 10u || memcmp(g_state.log, "HELLO_R128", 10u) != 0) {
        fprintf(stderr, "R128 REPRO: op=0x00030001 dropped log (log_end=%llu)\n",
                (unsigned long long)g_state.log_end);
        return 10;
    }
    (void)recv_fn(0x00070002u, payload);
    if ((atomic_load(&g_state.command_running) & 1u) != 0u || atomic_load(&g_state.command_completions) != 1u) {
        fprintf(stderr, "R128 REPRO: op=0x00070002 missed completion (running=%u comps=%u)\n",
                atomic_load(&g_state.command_running), atomic_load(&g_state.command_completions));
        return 11;
    }

    puts("R128_OK");
    return 0;
}
'''
        out = _run_host_c(self, ['src/native_linux.c', 'src/transfers.c', 'src/ptp.c', 'src/memory.c'], code)
        self.assertIn('R128_OK', out)


if __name__ == '__main__':
    unittest.main()
