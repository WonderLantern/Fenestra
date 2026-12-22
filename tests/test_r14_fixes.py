"""Regression and positive-control mutant tests for R14 fixes (852973e..0e086f3)."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tsan_exec_prefix,
)

ROOT = Path(__file__).resolve().parents[1]


def _build_and_run(
    testcase: unittest.TestCase,
    folder: Path,
    name: str,
    sources: list[Path],
    *,
    tsan: bool = False,
    extra_includes: list[Path] | None = None,
    cflags: list[str] | None = None,
    expect_fail: bool = False,
) -> subprocess.CompletedProcess:
    exe = folder / name
    cmd = [
        'gcc',
        '-std=c11',
        '-O1' if tsan else '-O2',
        '-g',
        '-Wall',
        '-Wextra',
        '-Werror',
        '-I',
        to_runner_path(ROOT / 'include'),
        '-I',
        to_runner_path(ROOT / 'src'),
    ]
    for inc in extra_includes or ():
        cmd += ['-I', to_runner_path(inc)]
    if cflags:
        cmd += cflags
    if tsan:
        cmd += ['-fsanitize=thread', '-pthread']
    else:
        cmd += ['-fsanitize=address,undefined', '-fno-omit-frame-pointer', '-pthread']
    cmd += [to_runner_path(s) for s in sources]
    cmd += ['-o', to_runner_path(exe)]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=180)
    testcase.assertEqual(comp.returncode, 0, f'compile failed for {name}:\n{comp.stdout}\n{comp.stderr}')
    prefix = tsan_exec_prefix() if tsan else asan_exec_prefix()
    run = run_cmd([*prefix, to_runner_path(exe)], capture_output=True, text=True, timeout=120)
    if expect_fail:
        testcase.assertNotEqual(run.returncode, 0, f'mutant {name} unexpectedly passed!\n{run.stdout}\n{run.stderr}')
    else:
        testcase.assertEqual(run.returncode, 0, f'run failed for {name}:\n{run.stdout}\n{run.stderr}')
    return run


class R14FixesTests(unittest.TestCase):
    def test_display_sticky_error_baseline_and_atomics_asan_tsan(self) -> None:
        ensure_tsan_ready(self)
        harness = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_native_display.h"
#include "fenestra_hooks.h"
#include "fenestra_scene.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static FxHookRegistry g_hooks;
FxHookRegistry *fx_native_hooks(void) { return &g_hooks; }
uint32_t fx_native_vg_create_path(uintptr_t a) { (void)a; return 1u; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t a, void *d, uint32_t n, uint32_t w) {
    (void)o; (void)a; (void)d; (void)n; (void)w; return FX_OK;
}

static pthread_mutex_t g_gui_mu = PTHREAD_MUTEX_INITIALIZER;
static uint8_t g_surf[0x120] __attribute__((aligned(8)));
static uint8_t g_page[0x120] __attribute__((aligned(8)));
static void *volatile g_cur_view_ptr = g_page;
static void *g_obj_list[8];
static uint32_t g_obj_count = 0u;
static _Atomic uint32_t g_cur_dev = 1u, g_cur_tgt = 1u, g_insert_fail = 0u;
static _Atomic uint32_t g_hw_vis = 0u, g_hw_en = 0u, g_vis_writes = 0u, g_en_writes = 0u;
static _Atomic uint32_t g_vg_err = 0u, g_stop = 0u;
static FxNativeDisplay *g_layers[2];

static void m_lock(void *m) { (void)m; pthread_mutex_lock(&g_gui_mu); }
static void m_unlock(void *m) { (void)m; pthread_mutex_unlock(&g_gui_mu); }
static void *m_find_row(uint32_t id, void *s) { (void)id; (void)s; return NULL; }
static uint32_t m_remove(void *s, void *o) {
    (void)s;
    for (uint32_t i = 0u; i < g_obj_count; ++i) {
        if (g_obj_list[i] == o) {
            for (uint32_t j = i + 1u; j < g_obj_count; ++j) g_obj_list[j - 1u] = g_obj_list[j];
            g_obj_list[--g_obj_count] = NULL;
            return 1u;
        }
    }
    return 1u;
}
static uint32_t m_insert(void *s, void *o) {
    (void)s;
    if (atomic_load(&g_insert_fail)) return 0u;
    for (uint32_t i = 0u; i < g_obj_count; ++i) assert(g_obj_list[i] != o);
    assert(g_obj_count < 8u);
    g_obj_list[g_obj_count++] = o;
    return 1u;
}
static void *m_cur_page(void) { return g_page; }
static uint32_t m_page_id(void *p) { (void)p; return 1u; }
static uint32_t m_view_state(void *p) { (void)p; return 1u; }
static uint32_t m_get_vis(void *s) { (void)s; return atomic_load(&g_hw_vis); }
static void m_set_vis(void *s, uint32_t v) { (void)s; atomic_store(&g_hw_vis, v & 1u); atomic_fetch_add(&g_vis_writes, 1u); }
static uint32_t m_get_tgt_en(uint32_t a, uint32_t b, uint32_t c) { (void)a;(void)b;(void)c; return atomic_load(&g_hw_en); }
static void m_set_tgt_en(uint32_t a, uint32_t b, uint32_t c, uint32_t v) {
    (void)a;(void)b;(void)c; atomic_store(&g_hw_en, v & 1u); atomic_fetch_add(&g_en_writes, 1u);
}
static uint32_t m_cur_dev(void) { return atomic_load(&g_cur_dev); }
static uint32_t m_global_tgt(uint32_t idx) { (void)idx; return atomic_load(&g_cur_tgt); }
static void *m_global_surf(void *ctx, uint32_t idx) { (void)ctx; (void)idx; return g_surf; }
static void m_surf_init(void *s, const void *d) { (void)s; (void)d; }
static void m_base_init(void *o) { (void)o; }
static void m_bind(void *o) { (void)o; }
static uint32_t m_dims(void *s) { (void)s; return 64u | (64u << 16u); }
static uint32_t m_backing(uint32_t a, uint32_t b, uint32_t c, void *vp) {
    (void)a;(void)b;(void)c;
    uint16_t *r = vp; r[0] = 0u; r[1] = 0u; r[2] = 64u; r[3] = 64u;
    return 1u;
}
static uint32_t m_draw_body(void *s, void *a, void *b) {
    (void)s; (void)a; (void)b;
    uint32_t ok = 1u;
    for (uint32_t i = 0u; i < g_obj_count; ++i) {
        FxNativeDisplay *d = g_obj_list[i];
        uintptr_t fn = *(uintptr_t *)(d->object + 0x48u);
        if (fn && !((uint32_t (*)(void *, void *))fn)(d, 0)) ok = 0u;
    }
    return ok;
}
static void m_submit(void *p, uint32_t a, uint32_t b) { (void)p;(void)a;(void)b; }
static void m_clear_rect(const uint16_t *r, const uint32_t *s, void *x) { (void)r;(void)s;(void)x; }
static void m_paint_rect(const uint16_t *r, const uint32_t *s, const void *br, void *x) { (void)r;(void)s;(void)br;(void)x; }
static void m_gfx_acq(void) {}
static void m_gfx_rel(void) {}
static uint32_t m_vg_geti(uint32_t k) { (void)k; return 0u; }
static void m_vg_getfv(uint32_t k, int32_t n, void *out) { (void)k; memset(out, 0, (size_t)n * 4u); }
static void m_vg_seti(uint32_t k, int32_t v) { (void)k;(void)v; }
static void m_vg_setfv(uint32_t k, int32_t n, const void *v) { (void)k;(void)n;(void)v; }
static void m_vg_getmat(void *m) { memset(m, 0, 36u); }
static void m_vg_loadmat(const void *m) { (void)m; }
static void m_vg_clear(int32_t x, int32_t y, int32_t w, int32_t h) { (void)x;(void)y;(void)w;(void)h; }
static uint32_t m_vg_getpaint(uint32_t mode) { (void)mode; return 0u; }
static uint32_t m_vg_create_paint(void) { return 2u; }
static void m_vg_set_parami(uint32_t p, uint32_t k, int32_t v) { (void)p;(void)k;(void)v; }
static void m_vg_set_paramfv(uint32_t p, uint32_t k, int32_t n, const void *v) { (void)p;(void)k;(void)n;(void)v; }
static void m_vg_set_paint(uint32_t p, uint32_t m) { (void)p;(void)m; }
static void m_vg_clear_path(uint32_t p, uint32_t c) { (void)p;(void)c; }
static void m_vg_append_path(uint32_t p, int32_t n, const void *s, const void *d) { (void)p;(void)n;(void)s;(void)d; }
static void m_vg_draw_path(uint32_t p, uint32_t m) { (void)p;(void)m; }
static void m_vg_destroy_path(uint32_t p) { (void)p; }
static void m_vg_destroy_paint(uint32_t p) { (void)p; }
static void m_rgba_float(uint32_t c, void *out) { (void)c; memset(out, 0, 16u); }
static uint32_t m_vg_geterr(void) { return atomic_load(&g_vg_err); }

const FxNativeDisplayProfile fx_native_display_profile = {
    .ram_begin = 0x1000u,
    .ram_end = UINTPTR_MAX,
    .gui_mutex = 1u,
    .native_mutex_acquire = (uintptr_t)m_lock,
    .native_mutex_release = (uintptr_t)m_unlock,
    .gui_object_remove = (uintptr_t)m_remove,
    .gui_object_insert = (uintptr_t)m_insert,
    .native_current_page = (uintptr_t)m_cur_page,
    .native_transparent_clear_rectangle = (uintptr_t)m_clear_rect,
    .native_constant_paint_rectangle = (uintptr_t)m_paint_rect,
    .gui_get_visible = (uintptr_t)m_get_vis,
    .gui_set_visible = (uintptr_t)m_set_vis,
    .gui_extended_draw_body = (uintptr_t)m_draw_body,
    .native_menu_compositor_submit = (uintptr_t)m_submit,
    .native_graphics_target_enabled = (uintptr_t)m_get_tgt_en,
    .native_graphics_target_enable = (uintptr_t)m_set_tgt_en,
    .gui_bind_target = (uintptr_t)m_bind,
    .gui_base_initialize = (uintptr_t)m_base_init,
    .gui_surface_initialize = (uintptr_t)m_surf_init,
    .gui_target_dimensions = (uintptr_t)m_dims,
    .native_graphics_backing_rectangle = (uintptr_t)m_backing,
    .native_global_surface = (uintptr_t)m_global_surf,
    .native_view_id = (uintptr_t)m_page_id,
    .native_view_state = (uintptr_t)m_view_state,
    .current_view_pointer = (uintptr_t)&g_cur_view_ptr,
    .native_graphics_current_device = (uintptr_t)m_cur_dev,
    .native_global_target = (uintptr_t)m_global_tgt,
    .native_menu_find_row_by_id = (uintptr_t)m_find_row,
    .gui_draw_body = 0xdeadbeefu,
    .compound_draw = 0xdeadbef0u,
    .second_compound_draw = 0xdeadbef1u,
    .row_draw = 0xdeadbef2u,
    .native_graphics_acquire = (uintptr_t)m_gfx_acq,
    .native_graphics_release = (uintptr_t)m_gfx_rel,
    .vgGeti = (uintptr_t)m_vg_geti,
    .vgGetfv = (uintptr_t)m_vg_getfv,
    .vgSeti = (uintptr_t)m_vg_seti,
    .vgSetfv = (uintptr_t)m_vg_setfv,
    .vgGetMatrix = (uintptr_t)m_vg_getmat,
    .vgLoadMatrix = (uintptr_t)m_vg_loadmat,
    .vgClear = (uintptr_t)m_vg_clear,
    .vgGetPaint = (uintptr_t)m_vg_getpaint,
    .vgCreatePaint = (uintptr_t)m_vg_create_paint,
    .vgSetParameteri = (uintptr_t)m_vg_set_parami,
    .vgSetParameterfv = (uintptr_t)m_vg_set_paramfv,
    .vgSetPaint = (uintptr_t)m_vg_set_paint,
    .vgClearPath = (uintptr_t)m_vg_clear_path,
    .vgAppendPathData = (uintptr_t)m_vg_append_path,
    .vgDrawPath = (uintptr_t)m_vg_draw_path,
    .vgDestroyPath = (uintptr_t)m_vg_destroy_path,
    .vgDestroyPaint = (uintptr_t)m_vg_destroy_paint,
    .vgGetError = (uintptr_t)m_vg_geterr,
    .native_rgba_float_conversion = (uintptr_t)m_rgba_float,
    .shooting_view_id = 1u,
    .native_menu_progress = 1u,
};

static void set_surf_target(uint32_t dev, uint32_t tgt) {
    *(uintptr_t *)(g_surf + 0xb0u) = (uintptr_t)m_draw_body;
    *(uint32_t *)(g_surf + 0x108u) = dev;
    *(uint32_t *)(g_surf + 0x10cu) = 1u;
    *(uint32_t *)(g_surf + 0x110u) = tgt;
}
static uint32_t collect_fn(void *ctx, FxNativeDisplay **out, uint32_t cap) {
    (void)ctx;
    uint32_t n = 0u;
    for (uint32_t i = 0u; i < 2u && n < cap; ++i)
        if (g_layers[i] && atomic_load_explicit(&g_layers[i]->attached, memory_order_acquire))
            out[n++] = g_layers[i];
    return n;
}
static void *race_worker(void *arg) {
    (void)arg;
    for (int i = 0; i < 200 && !atomic_load(&g_stop); ++i)
        (void)fx_native_display_sync_global_order(collect_fn, NULL, NULL);
    return NULL;
}

int main(void) {
    set_surf_target(1u, 1u);
    FxDemoDraw cmds[2] = {{0}, {0}};
    cmds[0].kind = FX_DEMO_CLEAR;
    cmds[0].rgb = 0x112233u;
    cmds[1].kind = FX_DEMO_GLYPH;
    cmds[1].x = 16u;
    cmds[1].y = 16u;
    cmds[1].glyph = 'A';
    cmds[1].scale = 4u;
    cmds[1].rgb = 0x00ff00u;
    FxDemoScene scene = {.width = 1280u, .height = 800u, .capacity = FX_DEMO_DRAW_CAPACITY, .count = 2u, .commands = cmds};

    FxNativeDisplay d1 = {0}, d2 = {0};
    d1.object_id = 0x7fe0u;
    d2.object_id = 0x7fe1u;
    g_layers[0] = &d1;
    g_layers[1] = &d2;

    /* 4A: Sticky error from detach vgGetError() must clear on attach() before present(). */
    atomic_store(&g_hw_vis, 0u);
    atomic_store(&g_hw_en, 0u);
    assert(fx_native_display_attach_global(&d1, &scene) == FX_OK);
    assert(atomic_load(&g_hw_vis) == 1u && atomic_load(&g_hw_en) == 1u);
    atomic_store(&g_vg_err, 4u);
    fx_native_display_detach(&d1);
    assert(d1.error == 4u);
    assert(atomic_load(&g_hw_vis) == 0u && atomic_load(&g_hw_en) == 0u);
    atomic_store(&g_vg_err, 0u);
    assert(fx_native_display_attach_global(&d1, &scene) == FX_OK);
    if (d1.error != 0u) {
        fprintf(stderr, "4A_attach err=%u\n", d1.error);
        return 41;
    }
    FxResult pr = fx_native_display_present(&d1, &scene);
    if (pr != FX_OK || d1.error != 0u || d1.callbacks == 0u) {
        fprintf(stderr, "4A_1 pr=%d err=%u cb=%u\n", (int)pr, d1.error, d1.callbacks);
        return 42;
    }
    /* Transient OpenVG error during present() MUST report FX_IO and store d1.error=9,
     * then the next clean present() MUST clear sticky d1.error and return FX_OK. */
    atomic_store(&g_vg_err, 9u);
    FxResult pr2 = fx_native_display_present(&d1, &scene);
    if (pr2 != FX_IO || d1.error != 9u) {
        fprintf(stderr, "4A_2 pr2=%d err=%u cb=%u\n", (int)pr2, d1.error, d1.callbacks);
        return 42;
    }
    atomic_store(&g_vg_err, 0u);
    FxResult pr3 = fx_native_display_present(&d1, &scene);
    if (pr3 != FX_OK || d1.error != 0u) {
        fprintf(stderr, "4A_3 pr3=%d err=%u cb=%u\n", (int)pr3, d1.error, d1.callbacks);
        return 42;
    }
    fx_native_display_detach(&d1);
    assert(atomic_load(&g_hw_vis) == 0u && atomic_load(&g_hw_en) == 0u);

    /* 4B: !owns_target detach keeps stock 0/0 baseline via global_pad while NOT writing HW. */
    assert(fx_native_display_attach_global(&d1, &scene) == FX_OK);
    assert(atomic_load(&g_hw_vis) == 1u && atomic_load(&g_hw_en) == 1u);
    atomic_store(&g_vis_writes, 0u);
    atomic_store(&g_en_writes, 0u);
    atomic_store(&g_cur_dev, 99u); /* view/target switched away */
    fx_native_display_detach(&d1);
    assert(atomic_load(&g_vis_writes) == 0u && atomic_load(&g_en_writes) == 0u);
    assert(g_hooks.scene_layers.global_surface == NULL);
    assert(g_hooks.scene_layers.global_pad != 0u);
    /* Return to shooting view with HW still stuck at 1/1 -> next attach MUST preserve 0/0! */
    atomic_store(&g_cur_dev, 1u);
    assert(fx_native_display_attach_global(&d1, &scene) == FX_OK);
    if (d1.original_visible != 0u || d1.target_was_enabled != 0u) return 43;
    assert(g_hooks.scene_layers.global_pad == 0u);
    fx_native_display_detach(&d1);
    if (atomic_load(&g_hw_vis) != 0u || atomic_load(&g_hw_en) != 0u) return 43;

    /* 4B-2: reorder_global_locked !can_restore also preserves stock 0/0 baseline. */
    assert(fx_native_display_attach_global(&d1, &scene) == FX_OK);
    assert(fx_native_display_attach_global(&d2, &scene) == FX_OK);
    atomic_store(&g_cur_dev, 99u);
    atomic_store(&g_insert_fail, 1u);
    assert(fx_native_display_sync_global_order(collect_fn, NULL, NULL) == FX_IO);
    if (g_hooks.scene_layers.global_surface != NULL) return 99;
    if (g_hooks.scene_layers.global_pad == 0u) return 44;
    atomic_store(&g_insert_fail, 0u);
    atomic_store(&g_cur_dev, 1u);
    assert(fx_native_display_attach_global(&d1, &scene) == FX_OK);
    fx_native_display_detach(&d1);
    if (atomic_load(&g_hw_vis) != 0u || atomic_load(&g_hw_en) != 0u) return 44;

    /* 4B-3: Switching target[0] (e.g. LCD->EVF) MUST resample new target's baseline. */
    atomic_store(&g_hw_vis, 0u); atomic_store(&g_hw_en, 0u);
    assert(fx_native_display_attach_global(&d1, &scene) == FX_OK);
    atomic_store(&g_cur_dev, 99u);
    fx_native_display_detach(&d1);
    set_surf_target(2u, 2u);
    atomic_store(&g_cur_dev, 2u); atomic_store(&g_cur_tgt, 2u);
    atomic_store(&g_hw_vis, 1u); atomic_store(&g_hw_en, 1u);
    assert(fx_native_display_attach_global(&d1, &scene) == FX_OK);
    assert(d1.original_visible == 1u && d1.target_was_enabled == 1u);
    fx_native_display_detach(&d1);
    assert(atomic_load(&g_hw_vis) == 1u && atomic_load(&g_hw_en) == 1u);

    /* 4C: Concurrent sync_global_order vs attach/present/detach under TSan. */
    set_surf_target(1u, 1u);
    atomic_store(&g_cur_dev, 1u); atomic_store(&g_cur_tgt, 1u);
    pthread_t th;
    assert(pthread_create(&th, NULL, race_worker, NULL) == 0);
    for (int i = 0; i < 100; ++i) {
        if (fx_native_display_attach_global(&d1, &scene) == FX_OK) {
            (void)fx_native_display_present(&d1, &scene);
            fx_native_display_detach(&d1);
        }
    }
    atomic_store(&g_stop, 1u);
    pthread_join(th, NULL);
    return 0;
}
"""
        disp_src = (ROOT / 'src/native_display.c').read_text(encoding='utf-8')
        mut_sticky_attach = disp_src.replace(
            '    if(atomic_load_explicit(&d->attached,memory_order_relaxed)){unlock();return FX_STATE;}\n    d->error=0u;',
            '    if(atomic_load_explicit(&d->attached,memory_order_relaxed)){unlock();return FX_STATE;}',
            1,
        )
        self.assertNotEqual(mut_sticky_attach, disp_src)
        mut_sticky_present = disp_src.replace('    d->error=0u;\n    if(!d->scene->count)', '    if(!d->scene->count)', 1)
        mut_sticky_present = mut_sticky_present.replace('    d->scene=scene;\n    d->error=0u;', '    d->scene=scene;', 1)
        self.assertNotEqual(mut_sticky_present, disp_src)
        mut_base = disp_src.replace('if(r->global_attach_count==0u && r->global_pad==tag)', 'if(0 && tag==0u)', 1)
        self.assertNotEqual(mut_base, disp_src)
        mut_base2 = disp_src.replace(
            'r->global_pad=global_baseline_tag(last_failed->surface,last_failed->target);',
            'r->global_pad=0u;',
            1,
        )
        self.assertNotEqual(mut_base2, disp_src)
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r14-disp-') as td:
            folder = Path(td)
            h = folder / 'h.c'
            h.write_text(harness, encoding='ascii')
            _build_and_run(self, folder, 'disp_asan', [h, ROOT / 'src/native_display.c', ROOT / 'src/scene.c', ROOT / 'src/memory.c'])
            _build_and_run(self, folder, 'disp_tsan', [h, ROOT / 'src/native_display.c', ROOT / 'src/scene.c', ROOT / 'src/memory.c'], tsan=True)
            msa = folder / 'mut_sticky_attach.c'
            msa.write_text(mut_sticky_attach, encoding='utf-8')
            mr0 = _build_and_run(self, folder, 'mut_sticky_attach', [h, msa, ROOT / 'src/scene.c', ROOT / 'src/memory.c'], expect_fail=True)
            self.assertEqual(mr0.returncode, 41, mr0.stderr)
            msp = folder / 'mut_sticky_present.c'
            msp.write_text(mut_sticky_present, encoding='utf-8')
            mr1 = _build_and_run(self, folder, 'mut_sticky_present', [h, msp, ROOT / 'src/scene.c', ROOT / 'src/memory.c'], expect_fail=True)
            self.assertEqual(mr1.returncode, 42, mr1.stderr)
            mb = folder / 'mut_base.c'
            mb.write_text(mut_base, encoding='utf-8')
            mr2 = _build_and_run(self, folder, 'mut_base', [h, mb, ROOT / 'src/scene.c', ROOT / 'src/memory.c'], expect_fail=True)
            self.assertEqual(mr2.returncode, 43, mr2.stderr)
            mb2 = folder / 'mut_base2.c'
            mb2.write_text(mut_base2, encoding='utf-8')
            mr3 = _build_and_run(self, folder, 'mut_base2', [h, mb2, ROOT / 'src/scene.c', ROOT / 'src/memory.c'], expect_fail=True)
            self.assertEqual(mr3.returncode, 44, mr3.stderr)

    def test_unified_dirent_decode_all_ports_and_shim(self) -> None:
        ensure_gcc_ready(self)
        nm_txt = (ROOT / 'src/native_modules.c').read_text(encoding='utf-8')
        zr_txt = (ROOT / 'src/platform/zr_c110/services.c').read_text(encoding='utf-8')
        z9_txt = (ROOT / 'src/platform/z9_c532/menu.c').read_text(encoding='utf-8')
        z63_txt = (ROOT / 'src/platform/z63_c201/menu.c').read_text(encoding='utf-8')
        for label, txt in (('native_modules.c', nm_txt), ('zr services.c', zr_txt), ('z9 menu.c', z9_txt), ('z63 menu.c', z63_txt)):
            self.assertIn('fx_port_decode_module_dirent_name(data', txt, label)
            self.assertNotIn('ch > 127u', txt, label)
            self.assertNotIn('ch>127u', txt, label)
        fn_m = re.search(r'static int file_name\(const FxC110Services \*s,const uint8_t \*data,char file\[FX_MODULE_FILE_BYTES\]\)\s*\{.*?\n\}', zr_txt, re.S)
        self.assertIsNotNone(fn_m)
        harness = f"""
#include "fenestra_port_card_shim.h"
#include "fenestra_services.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdint.h>
#include <string.h>
typedef struct {{ char id[FX_MODULE_ID_BYTES]; }} FxC110Services;
{fn_m.group(0)}
static void set_lfn(uint8_t raw[0x220], const uint16_t *s) {{
    memset(raw, 0, 0x220);
    for (size_t i = 0u; s[i]; ++i) {{ raw[14u + 2u * i] = (uint8_t)(s[i] & 0xffu); raw[15u + 2u * i] = (uint8_t)(s[i] >> 8u); }}
}}
int main(void) {{
    uint8_t raw[0x220];
    char out[FX_MODULE_FILE_BYTES];

    /* Valid ASCII LFN & SFN .OFF -> .wlm.disabled */
    const uint16_t ok_lfn[] = {{'M','o','d','.','w','l','m',0}};
    set_lfn(raw, ok_lfn);
    fx_port_translate_module_dirent(raw);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(strcmp(out, "mod.wlm") == 0);

    memset(raw, 0, sizeof(raw)); memcpy(raw, "DEMO.OFF", 8);
    fx_port_translate_module_dirent(raw);
    assert(strcmp((const char *)raw, "demo.off") == 0);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(strcmp(out, "demo.wlm.disabled") == 0);

    /* Printable ASCII non-.off SFN (including 12-byte max 8.3) lowercases in place (f978ef2). */
    memset(raw, 0, sizeof(raw)); memcpy(raw, "DEMO.WLM", 8);
    fx_port_translate_module_dirent(raw);
    assert(strcmp((const char *)raw, "demo.wlm") == 0 && raw[14] == 0 && raw[15] == 0);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(strcmp(out, "demo.wlm") == 0);

    memset(raw, 0, sizeof(raw)); memcpy(raw, "ABCDEFGH.OFF", 12);
    fx_port_translate_module_dirent(raw);
    assert(strcmp((const char *)raw, "abcdefgh.off") == 0);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(strcmp(out, "abcdefgh.wlm.disabled") == 0);

    memset(raw, 0, sizeof(raw)); memcpy(raw, "ABCDEFGH.WLM", 12);
    fx_port_translate_module_dirent(raw);
    assert(strcmp((const char *)raw, "abcdefgh.wlm") == 0 && raw[14] == 0 && raw[15] == 0);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(strcmp(out, "abcdefgh.wlm") == 0);

    /* Reject control char, DEL, OEM >=0x80, '/', '\\', and 13-byte unterminated SFN without mutating SFN bytes */
    const uint16_t ctrl_lfn[] = {{'a',0x01u,'b','.','w','l','m',0}};
    set_lfn(raw, ctrl_lfn);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(out[0] == 0);
    const uint16_t del_lfn[] = {{'a',0x7fu,'b','.','w','l','m',0}};
    set_lfn(raw, del_lfn);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(out[0] == 0);
    uint8_t saved_sfn[13];
    memset(raw, 0, sizeof(raw)); memcpy(raw, "A\\x82.OFF", 6);
    memcpy(saved_sfn, raw, sizeof(saved_sfn));
    fx_port_translate_module_dirent(raw);
    assert(memcmp(raw, saved_sfn, sizeof(saved_sfn)) == 0);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(raw[14] == 0 && raw[15] == 0 && out[0] == 0);
    const uint16_t ctrl_off[] = {{'a',0x05u,'.','O','F','F',0}};
    set_lfn(raw, ctrl_off);
    fx_port_translate_module_dirent(raw);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(raw[14] == 'a' && out[0] == 0);
    memset(raw, 0, sizeof(raw)); memcpy(raw, "BAD/NAME", 8);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(out[0] == 0);
    memset(raw, 0, sizeof(raw)); memcpy(raw, "BAD\\\\NAME", 8);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(out[0] == 0);
    memset(raw, 0, sizeof(raw)); memcpy(raw, "ABCDEFGHIJKLM", 13);
    memcpy(saved_sfn, raw, sizeof(saved_sfn));
    fx_port_translate_module_dirent(raw);
    assert(memcmp(raw, saved_sfn, sizeof(saved_sfn)) == 0 && raw[14] == 0 && raw[15] == 0);
    fx_port_decode_module_dirent_name(raw, out, sizeof(out));
    assert(out[0] == 0);

    /* Legacy 32B file_name(): rejects empty suffix "<30-char-id>-", accepts "<29-char-id>-x" */
    FxC110Services svc = {{0}};
    uint8_t wire[32] = {{0}};
    memset(svc.id, 'a', 30u);
    memset(wire, 'a', 30u); wire[30] = '-';
    assert(file_name(&svc, wire, out) == 0);
    memset(&svc, 0, sizeof(svc)); memset(wire, 0, sizeof(wire));
    memset(svc.id, 'a', 29u);
    memset(wire, 'a', 29u); wire[29] = '-'; wire[30] = 'x';
    assert(file_name(&svc, wire, out) == 1 && out[30] == 'x' && out[31] == 0);
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r14-dir-') as td:
            folder = Path(td)
            h = folder / 'h.c'
            h.write_text(harness, encoding='ascii')
            _build_and_run(self, folder, 'dirent_ok', [h, ROOT / 'src/services.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c'])

    def test_linux_raw_sh_fail_closed_launch_latch(self) -> None:
        ensure_gcc_ready(self)
        harness = r"""
#include "fenestra_native_linux.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_pool[FX_LINUX_SHARED_BYTES + 65536u] __attribute__((aligned(4096)));
static uint8_t g_ready = 1u;
static uint32_t g_alloc_pos = 0u, g_enqueues = 0u, g_enqueue_fail = 0u, g_pool_size = (uint32_t)sizeof(g_pool);
static uint64_t g_pool_addr = 0u;
static uintptr_t g_queue_mem[4], g_queue_ptr = 0u;
static _Atomic uintptr_t g_callback = 0u;
static FxLinuxBridge g_bridge;
static FxPtp g_ptp;
static FxLinuxBridge *get_bridge(void) { return &g_bridge; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static uint32_t fake_recv(uint32_t op, const uint8_t *p) { (void)op;(void)p; return 0u; }
static uint8_t *fake_alloc(uint32_t n) {
    uint32_t p = (g_alloc_pos + 63u) & ~63u;
    if (p + n > sizeof(g_pool)) return NULL;
    g_alloc_pos = p + n;
    return g_pool + p;
}
static void fake_release(void *p) { (void)p; }
static int32_t fake_offset(const void *p) { return (int32_t)((const uint8_t *)p - g_pool); }
static int32_t fake_lock(void *q) { (void)q; return 0; }
static int32_t fake_unlock(void *q) { (void)q; return 0; }
static int32_t fake_enqueue(uintptr_t q, const void *pkt, uint32_t n) {
    (void)q;(void)pkt;(void)n;
    if (g_enqueue_fail) return -1;
    ++g_enqueues;
    return 0;
}
static int32_t fake_notify(uintptr_t q) { (void)q; return 0; }
void fx_rtos_revoke(void) {}
int fx_native_ram_contains(const void *p, uint32_t n, uint32_t writable) { (void)p;(void)n;(void)writable; return 1; }
const FxNativeLinuxProfile fx_native_linux_profile = {
    get_bridge, get_ptp, &g_ready, &g_pool_addr, &g_pool_size,
    &g_callback, &g_queue_ptr,
    0u, 0u, (uint32_t)sizeof(g_pool), "FXL3",
    fake_recv, fake_alloc, fake_release, fake_offset,
    fake_lock, fake_unlock, fake_enqueue, fake_notify,
    4u, 0u
};
uint64_t g_test_pool_base = 0u, g_test_queue_end = 0u;
static void reset_bridge(uint64_t nonce) {
    g_alloc_pos = FX_LINUX_SHARED_BYTES;
    atomic_store(&g_callback, (uintptr_t)fake_recv);
    memset(&g_bridge, 0, sizeof(g_bridge));
    g_bridge.hooked = 1u; g_bridge.shared = g_pool; g_bridge.allocation = g_pool;
    g_bridge.nonce = nonce;
    memset(g_pool, 0, FX_LINUX_SHARED_BYTES);
    memcpy(g_pool, "FXL3", 4u);
    fx_ptp_put32(g_pool + 4u, FX_LINUX_SHARED_BYTES);
    fx_ptp_put64(g_pool + 8u, nonce);
    fx_ptp_put32(g_pool + 16u, FX_LINUX_REQ_OFF);
    fx_ptp_put32(g_pool + 20u, FX_LINUX_RES_OFF);
    fx_ptp_put32(g_pool + 24u, FX_LINUX_STATUS_OFF);
    fx_ptp_put32(g_pool + 28u, FX_LINUX_SLOT_CAP);
}
int main(void) {
    g_pool_addr = (uint64_t)(uintptr_t)g_pool;
    g_test_pool_base = g_pool_addr;
    g_test_queue_end = g_pool_addr + sizeof(g_pool);
    g_queue_mem[1] = (uintptr_t)g_pool;
    g_queue_ptr = (uintptr_t)g_queue_mem;
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);

    uint8_t in[1024], out[1024];
    uint32_t on = 0u;
    /* 1. op=7 stage=0 must NOT latch launch_possible. */
    reset_bridge(UINT64_C(0x1111));
    fx_ptp_put32(in, 7u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 1u);
    assert(fx_linux_request(in, 12u, out, &on) == FX_PTP_OK);
    assert(atomic_load(&g_bridge.launch_possible) == 0u);
    atomic_store(&g_bridge.command_running, 0u);
    assert(fx_linux_quiesced() == 1);

    /* 1b. send_command() failure on op=2 rolls launch_possible back to previous (0). */
    g_enqueue_fail = 1u;
    fx_ptp_put32(in, 2u); memcpy(in + 4u, "echo fail", 9u);
    assert(fx_linux_request(in, 13u, out, &on) == FX_PTP_BUSY);
    assert(atomic_load(&g_bridge.launch_possible) == 0u);
    assert(atomic_load(&g_bridge.command_running) == 0u);
    g_enqueue_fail = 0u;
    fx_ptp_put32(in, 7u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 1u);
    assert(fx_linux_request(in, 12u, out, &on) == FX_PTP_OK);
    assert(atomic_load(&g_bridge.launch_possible) == 0u);
    atomic_store(&g_bridge.command_running, 0u);

    /* 1c. op=7 stage=3 and stage=4 (with staged buffer) both latch launch_possible=1. */
    for (uint32_t st = 3u; st <= 4u; ++st) {
        reset_bridge(UINT64_C(0x1300) + st);
        if (st == 4u) {
            fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 4u);
            assert(fx_linux_request(in, 12u, out, &on) == FX_PTP_OK);
            fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 1u); fx_ptp_put32(in + 8u, 0u);
            memcpy(in + 12u, "abcd", 4u);
            assert(fx_linux_request(in, 16u, out, &on) == FX_PTP_OK);
        }
        fx_ptp_put32(in, 7u); fx_ptp_put32(in + 4u, st); fx_ptp_put32(in + 8u, 1u);
        assert(fx_linux_request(in, 12u, out, &on) == FX_PTP_OK);
        assert(atomic_load(&g_bridge.launch_possible) == 1u);
        atomic_store(&g_bridge.command_running, 0u);
    }

    /* 2. op=2 raw shell without any blacklist keyword ("echo hi" / "'o''s''c''o''m'")
     *    MUST unconditionally latch launch_possible=1 (fail-closed), block op=7/op=8,
     *    and block recycle until agent==2. */
    const char *cmds[2] = {"echo hi", "'o''s''c''o''m'"};
    for (int k = 0; k < 2; ++k) {
        reset_bridge(UINT64_C(0x2222) + (uint64_t)k);
        fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 256u);
        assert(fx_linux_request(in, 12u, out, &on) == FX_PTP_OK);
        assert(g_bridge.stage_raw != NULL);
        size_t len = strlen(cmds[k]);
        fx_ptp_put32(in, 2u); memcpy(in + 4u, cmds[k], len);
        assert(fx_linux_request(in, 4u + (uint32_t)len, out, &on) == FX_PTP_OK);
        if (atomic_load(&g_bridge.launch_possible) != 1u) return 51;
        atomic_store(&g_bridge.command_running, 0u);
        assert(fx_linux_quiesced() == 0);
        fx_ptp_put32(in, 7u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 1u);
        assert(fx_linux_request(in, 12u, out, &on) == FX_PTP_CLOSED);
        fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 2u);
        assert(fx_linux_request(in, 8u, out, &on) == FX_PTP_BUSY);
        fx_ptp_put32(in, 6u);
        assert(fx_linux_request(in, 4u, out, &on) == FX_PTP_OK);
        assert(g_bridge.stage_raw != NULL);
        fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4u, UINT64_C(0x9999));
        assert(fx_linux_request(in, 12u, out, &on) == FX_PTP_BUSY);
        /* Once agent explicitly reports quiesced (2u), stage reclaims and new nonce succeeds. */
        atomic_store((_Atomic uint32_t *)(g_pool + FX_LINUX_STATUS_OFF + 32u), 2u);
        assert(fx_linux_quiesced() == 0); /* shared+72 && stage_raw still set until op=6 */
        fx_ptp_put32(in, 6u);
        assert(fx_linux_request(in, 4u, out, &on) == FX_PTP_OK);
        assert(g_bridge.stage_raw == NULL && fx_linux_quiesced() == 1);
        fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4u, UINT64_C(0x9999));
        assert(fx_linux_request(in, 12u, out, &on) == FX_PTP_OK);
    }
    return 0;
}
"""
        lin_src = (ROOT / 'src/native_linux.c').read_text(encoding='utf-8')
        lin_src = lin_src.replace('fx_native_linux_profile.pool)', 'g_test_pool_base)')
        lin_src = lin_src.replace('fx_native_linux_profile.queue_block_end', 'g_test_queue_end')
        lin_src = '#include <stdint.h>\nextern uint64_t g_test_pool_base, g_test_queue_end;\n' + lin_src
        mut_lin_src = lin_src.replace(
            'if(may_launch)atomic_store_explicit(&s->launch_possible,1u,memory_order_seq_cst);',
            'if(op==7u && may_launch)atomic_store_explicit(&s->launch_possible,1u,memory_order_seq_cst);',
            1,
        )
        self.assertNotEqual(mut_lin_src, lin_src)
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r14-lin-') as td:
            folder = Path(td)
            h = folder / 'h.c'
            h.write_text(harness, encoding='ascii')
            lc = folder / 'lin.c'
            lc.write_text(lin_src, encoding='utf-8')
            _build_and_run(
                self,
                folder,
                'linux_fc',
                [h, lc, ROOT / 'src/ptp.c', ROOT / 'src/transfers.c', ROOT / 'src/memory.c', ROOT / 'src/sha256.c'],
                cflags=['-DFX_PORT_DDR_MIN=0ULL', '-DFX_PORT_DDR_MAX=0xFFFFFFFFFFFFFFFFULL'],
            )
            ml = folder / 'lin_mut.c'
            ml.write_text(mut_lin_src, encoding='utf-8')
            mr = _build_and_run(
                self,
                folder,
                'linux_mut',
                [h, ml, ROOT / 'src/ptp.c', ROOT / 'src/transfers.c', ROOT / 'src/memory.c', ROOT / 'src/sha256.c'],
                cflags=['-DFX_PORT_DDR_MIN=0ULL', '-DFX_PORT_DDR_MAX=0xFFFFFFFFFFFFFFFFULL'],
                expect_fail=True,
            )
            self.assertEqual(mr.returncode, 51, mr.stderr)

    def test_event_trace_rejects_high_mask_bits(self) -> None:
        ensure_gcc_ready(self)
        harness = r"""
#include "event_trace.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>

static uint64_t fake_clock(void *ctx) { (void)ctx; return 1000u; }
static int fake_read(void *ctx, uint64_t a, uint32_t n, uint8_t *d, uint64_t *p) {
    (void)ctx;(void)a;(void)n;(void)d;(void)p; return 0;
}
int main(void) {
    FxEventTrace *et = calloc(1u, sizeof(*et));
    assert(et);
    fx_event_trace_init(et);
    FxObservationIO io = {0, fake_clock, fake_read, 1000000u, 1u, 1u, 1u, {1}, 0, 0u, 0u, 1008u, 0u, 0};
    uint64_t supported = (UINT64_C(1) << 40) | (UINT64_C(1) << 32) | (uint64_t)UINT32_MAX;
    uint8_t in[44], out[256];
    uint32_t on;

    /* Exact 32-bit overflow boundary (bit 32) -> must fail closed (FX_PTP_ARGUMENT). */
    memset(in, 0, sizeof(in));
    fx_ptp_put32(in, 1u); in[4] = 0x10u;
    fx_ptp_put32(in + 20u, 1000u); fx_ptp_put32(in + 24u, 16u);
    fx_ptp_put64(in + 36u, UINT64_C(1) << 32);
    on = sizeof(out);
    if (fx_event_trace_request(et, &io, supported, in, 44u, out, &on) != FX_PTP_ARGUMENT) {
        free(et);
        return 61;
    }

    /* High bit only -> must fail closed (FX_PTP_ARGUMENT), never truncate to 0. */
    in[4] = 0x11u;
    fx_ptp_put64(in + 36u, UINT64_C(1) << 40);
    on = sizeof(out);
    assert(fx_event_trace_request(et, &io, supported, in, 44u, out, &on) == FX_PTP_ARGUMENT);

    /* Mixed high + low bits -> must fail closed, never drop bit 40. */
    fx_ptp_put64(in + 36u, supported);
    on = sizeof(out);
    assert(fx_event_trace_request(et, &io, supported, in, 44u, out, &on) == FX_PTP_ARGUMENT);

    /* Exact UINT32_MAX mask -> succeeds and round-trips all 32 bits. */
    in[4] = 0x12u;
    fx_ptp_put64(in + 36u, (uint64_t)UINT32_MAX);
    on = sizeof(out);
    assert(fx_event_trace_request(et, &io, supported, in, 44u, out, &on) == FX_PTP_OK);
    assert(on == 192u && fx_ptp_get32(out + 56u) == UINT32_MAX);

    free(et);
    return 0;
}
"""
        et_src = (ROOT / 'src/platform/zr_c110/event_trace.c').read_text(encoding='utf-8')
        mut_et_src = et_src.replace('mask>UINT32_MAX || ', '', 1)
        self.assertNotEqual(mut_et_src, et_src)
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r14-et-') as td:
            folder = Path(td)
            h = folder / 'h.c'
            h.write_text(harness, encoding='ascii')
            _build_and_run(
                self,
                folder,
                'et_mask',
                [h, ROOT / 'src/platform/zr_c110/event_trace.c', ROOT / 'src/ptp.c', ROOT / 'src/memory.c', ROOT / 'src/sha256.c'],
                extra_includes=[ROOT / 'src/platform/zr_c110'],
            )
            me = folder / 'et_mut.c'
            me.write_text(mut_et_src, encoding='utf-8')
            mr = _build_and_run(
                self,
                folder,
                'et_mut',
                [h, me, ROOT / 'src/ptp.c', ROOT / 'src/memory.c', ROOT / 'src/sha256.c'],
                extra_includes=[ROOT / 'src/platform/zr_c110'],
                expect_fail=True,
            )
            self.assertEqual(mr.returncode, 61, mr.stderr)


if __name__ == '__main__':
    unittest.main()
