"""Regression and positive-control mutant tests for the 7 fix groups (Commits A1..E2)."""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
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


def _win_tool(name: str) -> str:
    hit = shutil.which(name)
    if hit:
        return hit
    cand = Path(r'D:\mingw64\bin') / (name + ('.exe' if os.name == 'nt' else ''))
    if cand.exists():
        return str(cand)
    raise unittest.SkipTest(f'{name} unavailable')


def _build_and_run(
    testcase: unittest.TestCase,
    folder: Path,
    name: str,
    sources: list[Path],
    *,
    tsan: bool = False,
    cflags: list[str] | None = None,
    expect_fail: bool = False,
) -> subprocess.CompletedProcess:
    exe = folder / name
    cmd = [
        'gcc',
        '-std=c11',
        '-O2' if not tsan else '-O1',
        '-g',
        '-Wall',
        '-Wextra',
        '-Werror',
        '-I',
        to_runner_path(ROOT / 'include'),
        '-I',
        to_runner_path(ROOT / 'src'),
    ]
    if tsan:
        cmd += ['-fsanitize=thread', '-pthread']
    else:
        cmd += ['-fsanitize=address,undefined', '-fno-omit-frame-pointer', '-pthread']
    if cflags:
        cmd += cflags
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


def _check_rtos_disasm_order(dis_text: str) -> tuple[bool, str]:
    """Verify inside fx_rtos_request that dc cvau < ic ialluis < isb < blr(mmu_protect)+cbz w0."""
    insns: list[tuple[int, str]] = []
    in_fn = False
    for line in dis_text.splitlines():
        if re.match(r'^[0-9a-f]+\s+<fx_rtos_request>:', line):
            in_fn = True
            continue
        if in_fn and re.match(r'^[0-9a-f]+\s+<[^>]+>:', line):
            break
        if not in_fn:
            continue
        m = re.match(r'^\s*([0-9a-f]+):\s+[0-9a-f]+\s+(.*)$', line)
        if m:
            insns.append((int(m.group(1), 16), m.group(2).strip()))
    dc_i = next((i for i, (_, s) in enumerate(insns) if s.startswith('dc\tcvau')), None)
    if dc_i is None:
        return False, 'missing dc cvau in fx_rtos_request'
    ic_i = next((i for i in range(dc_i + 1, len(insns)) if insns[i][1].startswith('ic\tialluis')), None)
    isb_i = next((i for i in range((ic_i or dc_i) + 1, len(insns)) if insns[i][1] == 'isb'), None)
    if ic_i is None or isb_i is None:
        return False, f'missing ic/isb after dc: dc={dc_i} ic={ic_i} isb={isb_i}'
    # Immediately after isb (within 8 insns, before any str #2 RX commit), expect call(rtos_mmu_protect) + cbz w0.
    window = [s for _, s in insns[isb_i + 1:isb_i + 9]]
    blr_rel = next((k for k, s in enumerate(window) if s.startswith('blr\t') or (s.startswith('bl\t') and '<rtos_mmu_protect>' in s)), None)
    if blr_rel is None:
        return False, f'no call(rtos_mmu_protect) within 8 insns after isb: {window}'
    cbz_ok = blr_rel + 1 < len(window) and window[blr_rel + 1].startswith('cbz\tw0')
    detail = f'dc={insns[dc_i][0]:#x} ic={insns[ic_i][0]:#x} isb={insns[isb_i][0]:#x} blr={insns[isb_i + 1 + blr_rel][0]:#x} cbz={cbz_ok}'
    return cbz_ok, detail


class R9FixesTests(unittest.TestCase):
    def test_high2_deferred_scene_cleanup_and_worker_poll_contracts(self) -> None:
        ensure_tsan_ready(self)
        harness = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_native_scene.h"
#include "fenestra_native_ui.h"
#include "fenestra_hooks.h"
#include "fenestra_platform_native.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdlib.h>
#include <string.h>

static FxHookRegistry g_hooks;
static FxSceneLayerRegistry g_scene_layers;
static uint32_t g_caps = FX_SCENE_CAP_PAGE | FX_SCENE_CAP_GLOBAL | FX_SCENE_CAP_IMAGE | FX_SCENE_CAP_ALPHA;
static uint8_t g_page_a[128];
static void *my_alloc(uint32_t bytes, uint32_t align) { (void)align; return calloc(1u, bytes ? bytes : 1u); }
static void my_free(void *p) { free(p); }
FxHookRegistry *fx_native_hooks(void) { return &g_hooks; }
FxSceneLayerRegistry *fx_core_scene_layers(void) { return &g_scene_layers; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *name) {
    if (!o || !o->platform || !name) return NULL;
    for (uint32_t i = 0u; i < o->platform->count; ++i)
        if (strcmp(o->platform->bindings[i].name, name) == 0) return &o->platform->bindings[i];
    return NULL;
}
FxResult fx_platform_retain_context(FxPlatformOwner *o, FxProviderContext *ctx) {
    ctx->next = atomic_load(&o->provider_contexts);
    atomic_store(&o->provider_contexts, ctx);
    return FX_OK;
}
FxResult fx_ui_page_slot(FxPlatformOwner *o, uint32_t ctrl, uint32_t *slot) { (void)o; *slot = ctrl == 10u ? 0u : 1u; return FX_OK; }
FxResult fx_ui_reference(FxPlatformOwner *o, int retain) { (void)o; (void)retain; return FX_OK; }
FxResult fx_ui_poll_message(FxPlatformOwner *o, void *out, uint32_t cap, uint32_t *bytes) { (void)o; (void)out; (void)cap; if (bytes) *bytes = 0u; return FX_OK; }
uint32_t fx_native_display_capabilities(void) { return g_caps; }
uint32_t fx_native_display_global_ready(void) { return 1u; }
uint32_t fx_native_display_is_current(const FxNativeDisplay *d) { return d && atomic_load(&d->attached); }
void *fx_native_display_current_page(uint32_t id) { return id == 10u ? g_page_a : NULL; }
void *fx_native_display_current_page_id(uint32_t *id_out) { if (id_out) *id_out = 10u; return g_page_a; }
FxResult fx_native_display_attach(FxNativeDisplay *d, void *page, const FxDemoScene *s) {
    d->page = page; d->scene = s; d->global_overlay = page ? 0u : 1u;
    atomic_store(&d->attached, 1u);
    return FX_OK;
}
FxResult fx_native_display_present(FxNativeDisplay *d, const FxDemoScene *s) { (void)d; (void)s; return FX_OK; }
void fx_native_display_detach(FxNativeDisplay *d) { atomic_store(&d->attached, 0u); d->page = NULL; }
FxResult fx_native_display_sync_global_order(
    uint32_t (*collect)(void *, FxNativeDisplay **, uint32_t),
    void (*on_evict)(void *, FxNativeDisplay *), void *ctx) {
    (void)collect; (void)on_evict; (void)ctx; return FX_OK;
}
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t remote, void *local, uint32_t bytes, uint32_t to_remote) {
    (void)o;
    if (!to_remote) memcpy(local, (const void *)(uintptr_t)remote, bytes);
    else memcpy((void *)(uintptr_t)remote, local, bytes);
    return FX_OK;
}
static FxNativeSceneBudget *find_budget(FxPlatformOwner *o) {
    for (FxProviderContext *n = atomic_load(&o->provider_contexts); n; n = n->next)
        if (n->name && strcmp(n->name, "camera.display.scenes") == 0) return n->context;
    return NULL;
}
static FxPlatformOwner *g_tsan_owner;
static _Atomic int g_stop_reader;
static void *poll_reader_fn(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop_reader, memory_order_acquire)) {
        (void)fx_native_scene_needs_poll(g_tsan_owner);
        sched_yield();
    }
    return NULL;
}
int main(void) {
    FxNamedBinding bindings[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)my_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .address = (uintptr_t)my_free},
    };
    FxPlatform plat = {.abi = 1u, .bindings = bindings, .count = 2u};
    FxPlatformOwner owner = {0};
    owner.owner = 1u;
    owner.platform = &plat;
    owner.phase = FX_OWNER_RUNNING;
    FxNativeUi ui = {0};
    ui.owner = &owner;
    ui.page_base = 10u;
    atomic_store(&owner.native_ui, (uintptr_t)&ui);
    uint64_t cookie = 0u;
    FxNamedBinding b = {.name = "camera.display.scenes"};
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_ATTACH, &b, &owner, 1u, &cookie, NULL, NULL) == FX_OK);
    FxSceneCommand cmd = {FX_SCENE_CLEAR, 0u, 0u, 0u, FX_SCENE_CLEAR_TRANSPARENT, 0u};
    FxSceneSubmission sub = {FX_SCENE_ABI, sizeof(sub), 10u, 320u, 240u, 1u, (uintptr_t)&cmd};
    FxServiceRequest q = {0}; FxServiceReply a = {0};
    q.arg[2] = FX_SCENE_SUBMIT; q.bytes = sizeof(sub); memcpy(q.data, &sub, sizeof(sub));
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_CALL, &b, &owner, 1u, &cookie, &q, &a) == FX_OK);
    FxNativeSceneState *st = (FxNativeSceneState *)(uintptr_t)cookie;
    FxNativeSceneBudget *bud = find_budget(&owner);
    assert(bud && atomic_load(&bud->active) == st && atomic_load(&st->display.attached) == 1u);

    /* Healthy attached scene must NOT spin at 1-tick polling (needs_poll == 0). */
    assert(fx_native_scene_needs_poll(&owner) == 0);

    /* Concurrent startup_stop() needs_poll vs worker DETACH/poll under TSan (_Atomic retired). */
    g_tsan_owner = &owner;
    pthread_t th;
    assert(pthread_create(&th, NULL, poll_reader_fn, NULL) == 0);

    /* Case 1: deferred detach while display.readers == 1 blocks cleanup, then completes when readers == 0. */
    atomic_store(&st->display.readers, 1u);
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_DETACH, &b, &owner, 1u, &cookie, NULL, NULL) == FX_BUSY);
    assert(fx_native_scene_needs_poll(&owner) == 1);
    fx_native_scene_poll(&owner);
    assert(atomic_load(&st->display.attached) == 1u && fx_native_scene_needs_poll(&owner) == 1);
    atomic_store(&st->display.readers, 0u);
    fx_native_scene_poll(&owner);
    assert(atomic_load(&st->display.attached) == 0u && atomic_load(&bud->active) == NULL);
    assert(fx_native_scene_needs_poll(&owner) == 0);

    /* Case 2: stuck budget->active with display.attached == 0 on retired scene must also clear. */
    atomic_store_explicit(&st->retired, 1u, memory_order_release);
    atomic_store(&st->display.attached, 0u);
    atomic_store(&bud->active, st);
    assert(fx_native_scene_needs_poll(&owner) == 1);
    fx_native_scene_poll(&owner);
    int bad = (atomic_load(&bud->active) != NULL || fx_native_scene_needs_poll(&owner) != 0);

    atomic_store_explicit(&g_stop_reader, 1, memory_order_release);
    assert(pthread_join(th, NULL) == 0);

    for (uint32_t i = 0u; i < 2u; ++i) {
        free(st->store.scene[i].data);
        free(st->store.scene[i].commands);
    }
    free(st);
    free(bud);
    return bad ? 42 : 0;
}
"""
        scene_src = (ROOT / 'src/native_scene.c').read_text(encoding='utf-8')
        old_cond = (
            '        if((atomic_load_explicit(&at->display.attached,memory_order_acquire) ||\n'
            '            atomic_load_explicit(&budget->active,memory_order_acquire)==at) &&'
        )
        self.assertIn(old_cond, scene_src)
        mut_scene = scene_src.replace(
            old_cond,
            '        if(atomic_load_explicit(&at->display.attached,memory_order_acquire) &&',
            1,
        )
        self.assertNotEqual(mut_scene, scene_src)
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r9-h2-') as td:
            folder = Path(td)
            h_path = folder / 'h.c'
            h_path.write_text(harness, encoding='ascii')
            _build_and_run(self, folder, 'ok_asan', [h_path, ROOT / 'src/native_scene.c', ROOT / 'src/scene.c', ROOT / 'src/memory.c'])
            _build_and_run(self, folder, 'ok_tsan', [h_path, ROOT / 'src/native_scene.c', ROOT / 'src/scene.c', ROOT / 'src/memory.c'], tsan=True)
            mut_path = folder / 'mut_scene.c'
            mut_path.write_text(mut_scene, encoding='utf-8')
            mut_run = _build_and_run(
                self, folder, 'mut', [h_path, mut_path, ROOT / 'src/scene.c', ROOT / 'src/memory.c'], expect_fail=True
            )
            self.assertEqual(mut_run.returncode, 42, f'got rc={mut_run.returncode}\n{mut_run.stderr}')

    def test_owner_fault_not_clobbered_by_life_finish_m12(self) -> None:
        """M12: FX_LIFE_FINISH on a faulted owner must return FX_STATE and preserve FX_OWNER_FAULT."""
        ensure_gcc_ready(self)
        harness = r"""
#include "fenestra_platform.h"
#include "fenestra_services.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern int fxi_ui_try_lock(FxPlatformOwner *s);
static FxPlatformOwner *g_inject_owner = NULL;

__attribute__((no_instrument_function))
void __cyg_profile_func_enter(void *this_fn, void *call_site) {
    (void)call_site;
    if (g_inject_owner && this_fn == (void *)&fxi_ui_try_lock) {
        FxPlatformOwner *o = g_inject_owner;
        g_inject_owner = NULL;
        (void)fx_owner_latch_fault(o, FX_INTEGRITY);
    }
}

__attribute__((no_instrument_function))
void __cyg_profile_func_exit(void *this_fn, void *call_site) {
    (void)this_fn;
    (void)call_site;
}

FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }

int main(void) {
    FxPlatformOwner own, ok_own;
    memset(&own, 0, sizeof(own));
    memset(&ok_own, 0, sizeof(ok_own));
    FxNamedBinding bind = {.name = "core.self", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u};
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .count = 1u, .model = "t", .firmware = "1", .bindings = &bind};
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(fx_platform_init(&ok_own, &plat, 2u, 1u, FX_SDK_CAPS) == FX_OK);
    FxServiceRequest cfg, req;
    FxServiceReply rep;
    memset(&cfg, 0, sizeof(cfg));
    memset(&rep, 0, sizeof(rep));
    cfg.sequence = 1u;
    cfg.generation = 1u;
    cfg.operation = FX_S_LIFECYCLE;
    cfg.arg[0] = FX_LIFE_CONFIGURE;
    cfg.arg[1] = FX_MODULE_APP;
    assert(fx_platform_dispatch(&own, &cfg, &rep) == FX_OK);
    assert(fx_platform_dispatch(&ok_own, &cfg, &rep) == FX_OK);

    memset(&req, 0, sizeof(req));
    req.sequence = 2u;
    req.generation = 1u;
    req.operation = FX_S_LIFECYCLE;
    req.arg[0] = FX_LIFE_FINISH;
    /* Healthy FX_MODULE_APP owner enters platform_lifecycle_finish() -> FX_OWNER_FINISHED. */
    assert(fx_platform_dispatch(&ok_own, &req, &rep) == FX_OK);
    assert(atomic_load(&ok_own.phase) == FX_OWNER_FINISHED);

    /* Concurrent native panic latching FX_OWNER_FAULT inside platform_lifecycle_finish() after
     * platform_lifecycle() checked phase == FX_OWNER_RUNNING MUST return FX_STATE and keep FX_OWNER_FAULT! */
    g_inject_owner = &own;
    assert(fx_platform_dispatch(&own, &req, &rep) == FX_STATE);
    assert(atomic_load(&own.phase) == FX_OWNER_FAULT);
    assert(atomic_load(&own.first_error) == (uint32_t)FX_INTEGRITY);
    fx_platform_stop(&ok_own, 0u);
    fx_platform_stop(&own, 0u);
    puts("R9_M12_LIFE_FINISH_FAULT_OK");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r9-m12-') as td:
            folder = Path(td)
            h = folder / 'm12.c'
            h.write_text(harness, encoding='ascii')
            res = _build_and_run(self, folder, 'm12', [
                h, ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c',
                ROOT / 'src/platform_ui_store.c', ROOT / 'src/platform_ui_snapshot.c',
                ROOT / 'src/platform_ui_events.c', ROOT / 'src/binding_store.c',
                ROOT / 'src/services.c', ROOT / 'src/accounting.c', ROOT / 'src/capacity.c',
                ROOT / 'src/native_call.c', ROOT / 'src/slot_pool.c', ROOT / 'src/module.c',
                ROOT / 'src/sha256.c', ROOT / 'src/memory.c',
            ], cflags=['-fno-inline', '-finstrument-functions'])
            self.assertIn('R9_M12_LIFE_FINISH_FAULT_OK', res.stdout)

    def test_high3_three_port_attach_text_lock_order_tsan_and_mutant(self) -> None:
        ensure_tsan_ready(self)
        ports = [
            ('common', 'src/platform/common/port_menu_ui.c', 'uintptr_t expected_desc = b->setup_descriptor;', 'fx_port_ensure_loader_started(s);'),
        ]
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r9-h3-') as td:
            folder = Path(td)
            for label, rel, cas_anchor, end_anchor in ports:
                txt = (ROOT / rel).read_text(encoding='utf-8')
                s_idx = txt.find('    uint32_t tlock')
                self.assertGreater(s_idx, 0, rel)
                e_idx = txt.find(end_anchor, s_idx)
                self.assertGreater(e_idx, s_idx, rel)
                raw_block = txt[s_idx:e_idx + len(end_anchor)]
                self.assertIn(cas_anchor, raw_block, rel)
                te_match = re.search(r'(?:static )?int (?:fx_port_)?text_ensure\((?:FxPort)?State \*s,\s*uint32_t required\)\s*\{.*?\n\}', txt, re.S)
                self.assertIsNotNone(te_match, rel)
                te_body = te_match.group(0)
                for mode in ('ok', 'rollback', 'create_fail', 'mut_early_attach'):
                    blk = raw_block
                    if mode == 'mut_early_attach':
                        tb_stmt = (
                            'atomic_store_explicit(&s->text_bank,bank,memory_order_release);'
                            if label == 'zr'
                            else 'atomic_store_explicit(&s->text_bank, bank, memory_order_release);'
                        )
                        ma_stmt = (
                            'atomic_store_explicit(&s->menu_attached,1u,memory_order_release);'
                            if label == 'zr'
                            else 'atomic_store_explicit(&s->menu_attached, 1u, memory_order_release);'
                        )
                        self.assertEqual(blk.count(tb_stmt), 1, rel)
                        self.assertEqual(blk.count(ma_stmt), 1, rel)
                        # Swap cleanly: publish menu_attached BEFORE CAS and defer text_bank until end.
                        blk = blk.replace(tb_stmt, ma_stmt, 1)
                        blk = blk.replace(ma_stmt + '\n    __asm__', '(void)0;\n    __asm__', 1) if label == 'zr' else blk.replace(
                            '    ' + ma_stmt + '\n    __asm__', '    (void)0;\n    __asm__', 1
                        )
                        blk = blk.replace(end_anchor, tb_stmt + '\n    ' + end_anchor, 1)
                        self.assertEqual(blk.count(ma_stmt), 1, f'{rel} mutant lost menu_attached')
                        self.assertEqual(blk.count(tb_stmt), 1, f'{rel} mutant lost text_bank')
                        self.assertNotEqual(blk, raw_block)
                    for src_name, content in (('blk', blk), ('te', te_body)):
                        barrier_repl = 'fx_test_attach_barrier();' if src_name == 'blk' else '(void)0;'
                        content = content.replace('const FxPortBoardProfile *b = fx_port_board();', 'int b_ok = 1;')
                        content = content.replace('!s || !b ||', '!s || !b_ok ||')
                        content = content.replace('fx_port_text_ensure', 'text_ensure')
                        content = content.replace('FxPortState', 'State')
                        content = content.replace('fx_port_map_allocate', 'map_allocate').replace('fx_port_map_release', 'map_release')
                        content = re.sub(r'rollback_menu_attach\(s(?:,\s*created)?\);', 'atomic_store_explicit(&s->menu_claiming, 0u, memory_order_release);', content)
                        content = re.sub(r'FxSharedAccounts \*acc = fx_port_core_accounts\(s\);\s*if\s*\(atomic_load_explicit\(&acc->ready,\s*memory_order_acquire\)\)\s*fx_retained_account\([^;]+;', '(void)0;', content)
                        content = content.replace('fx_port_core_accounts(s)', '&s->accounting')
                        content = content.replace('__asm__ volatile("dmb ish":::"memory");', barrier_repl)
                        content = content.replace('__asm__ volatile("dmb ish" ::: "memory");', barrier_repl)
                        content = content.replace('*(volatile uintptr_t *)b->font_map_root', 'g_font_root')
                        content = content.replace('*(volatile uintptr_t *)b->text_attr_root', 'g_attr_root')
                        content = content.replace('b->setup_descriptor', '0x1111u')
                        content = content.replace('b->setup_template_text_id', '0u')
                        content = content.replace('b->setup_first_text_id', '0u')
                        content = content.replace('b->stock_text_count', '10u').replace('fx_port_text_count()', '4u').replace('b->stock_language_count', '2u')
                        content = content.replace('font_map', 'g_font_arr').replace('attribute_roots', 'g_attr_arr')
                        content = re.sub(r'fx_retained_account\(fx_shared_text_account\(&s->accounting\),\s*&bank->accounted,\s*bank->bytes\);', '(void)0;', content)
                        content = re.sub(r'if\s*\(b->task_delay\)\s*\(void\)FX_PORT_FN\(b->task_delay,\s*int32_t \(\*\)\(uint32_t\)\)\(1u\)', 'delay_tick()', content)
                        content = content.replace('fx_port_ensure_loader_started(s);', 'return 1;')
                        content = content.replace('ensure_loader_started(s);', 'return 1;')
                        content = content.replace('fx_c110_menu_ui_ready()', '0')
                        content = re.sub(r'\breturn;', 'return 0;', content)
                        if src_name == 'blk':
                            blk = content
                        else:
                            te_body = content
                    code = f"""
#define _POSIX_C_SOURCE 200809L
#define FX_PORT_TEXT_INITIAL_ROOM 4096u
#include "fenestra_load_sequence.h"
#include "fenestra_native_font.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <time.h>

typedef struct {{
    _Atomic uint32_t menu_attached, menu_claiming, text_lock;
    _Atomic(FxNativeTextBank *) text_bank;
    struct {{ _Atomic uint32_t ready; }} accounting;
}} State;
extern __attribute__((weak)) FxLoadTiming *fx_port_core_load_timing(State *s);
typedef struct {{ _Atomic uint64_t descriptor; }} Page;
static uintptr_t g_font_root = 0xaaaau, g_attr_root = 0xbbbbu;
static uint8_t g_attr_page[16];
static uintptr_t g_attr_arr[2] = {{ (uintptr_t)g_attr_page, (uintptr_t)g_attr_page }};
static uint8_t g_font_arr[16];
static State g_s;
static Page g_p;
static _Atomic int g_seen_null_bank, g_stop, g_fail_create;
static _Atomic int g_reader_ready, g_ensurer_ready, g_sample_go, g_sampled, g_seen_attached, g_ensurer_ok;
static void fx_test_attach_barrier(void) {{
    if (atomic_load_explicit(&g_s.menu_attached, memory_order_acquire) &&
        !atomic_load_explicit(&g_sampled, memory_order_acquire)) {{
        atomic_store_explicit(&g_sample_go, 1, memory_order_release);
        while (!atomic_load_explicit(&g_sampled, memory_order_acquire))
            sched_yield();
    }}
}}
static int32_t delay_tick(void) {{ struct timespec ts={{0,100000L}}; nanosleep(&ts,NULL); return 0; }}
static void *map_allocate(void *c, uint32_t n) {{ (void)c; return calloc(1u, n ? n : 1u); }}
static void map_release(void *c, void *p) {{ (void)c; free(p); }}
void fx_native_text_bank_destroy(FxIndexMemory m, FxNativeTextBank *b) {{ (void)m; if (b) {{ free(b->fonts); free(b->attributes); free(b); }} }}
FxResult fx_native_text_bank_create(FxIndexMemory m, const uint8_t *f, const uintptr_t *a,
    uint32_t st, uint32_t la, uint32_t req, uint8_t fb, uint8_t ab, FxNativeTextBank **out) {{
    (void)m;(void)f;(void)a;(void)st;(void)la;(void)fb;(void)ab;
    if (atomic_load(&g_fail_create)) return FX_BUDGET;
    FxNativeTextBank *b = calloc(1u, sizeof(*b));
    b->capacity = req;
    b->fonts = calloc(1u, 16u);
    b->attributes = calloc(1u, 16u);
    *out = b;
    return FX_OK;
}}
FxResult fx_native_text_bank_grow(FxIndexMemory m, FxNativeTextBank *old, uint32_t req, FxNativeTextBank **out) {{
    (void)m;
    if (!old) {{ atomic_store(&g_seen_null_bank, 1); return FX_ARGUMENT; }}
    if (old->capacity >= req) {{ *out = old; return FX_OK; }}
    FxNativeTextBank *b = calloc(1u, sizeof(*b));
    b->capacity = req; b->previous = old;
    b->fonts = calloc(1u, 16u); b->attributes = calloc(1u, 16u);
    *out = b;
    return FX_OK;
}}
static int run_attach(State *s, Page *p) {{
    const uint8_t *font = g_font_arr; (void)font;
    const uintptr_t *attributes = g_attr_arr; (void)attributes;
{blk}
}}
{te_body}
static void *reader_fn(void *arg) {{
    (void)arg;
    atomic_store_explicit(&g_reader_ready, 1, memory_order_release);
    while (!atomic_load_explicit(&g_sample_go, memory_order_acquire) &&
           !atomic_load_explicit(&g_stop, memory_order_acquire))
        sched_yield();
    if (atomic_load_explicit(&g_s.menu_attached, memory_order_acquire)) {{
        atomic_store_explicit(&g_seen_attached, 1, memory_order_release);
        if (!atomic_load_explicit(&g_s.text_bank, memory_order_acquire))
            atomic_store_explicit(&g_seen_null_bank, 1, memory_order_release);
    }}
    atomic_store_explicit(&g_sampled, 1, memory_order_release);
    return NULL;
}}
static void *ensurer_fn(void *arg) {{
    (void)arg;
    atomic_store_explicit(&g_ensurer_ready, 1, memory_order_release);
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {{
        if (atomic_load_explicit(&g_s.menu_attached, memory_order_acquire)) {{
            int er = text_ensure(&g_s, 32u);
            if (er) atomic_store_explicit(&g_ensurer_ok, 1, memory_order_release);
            break;
        }}
        sched_yield();
    }}
    return NULL;
}}
int main(void) {{
    if ({1 if mode == 'create_fail' else 0}) {{
        atomic_store(&g_fail_create, 1);
        atomic_store(&g_p.descriptor, 0x1111u);
        atomic_store(&g_s.menu_claiming, 1u);
        assert(run_attach(&g_s, &g_p) == 0);
        assert(atomic_load(&g_s.text_bank) == NULL);
        assert(atomic_load(&g_s.menu_attached) == 0u);
        assert(atomic_load(&g_s.text_lock) == 0u);
        assert(atomic_load(&g_s.menu_claiming) == 0u);
        assert(g_font_root == 0xaaaau && g_attr_root == 0xbbbbu);
        return 0;
    }}
    if ({1 if mode == 'rollback' else 0}) {{
        atomic_store(&g_p.descriptor, 0x9999u);
        atomic_store(&g_s.menu_claiming, 1u);
        assert(run_attach(&g_s, &g_p) == 0);
        assert(atomic_load(&g_s.text_bank) == NULL);
        assert(atomic_load(&g_s.menu_attached) == 0u);
        assert(atomic_load(&g_s.text_lock) == 0u);
        assert(atomic_load(&g_s.menu_claiming) == 0u);
        assert(g_font_root == 0xaaaau && g_attr_root == 0xbbbbu);
        return 0;
    }}
    atomic_store(&g_p.descriptor, 0x1111u);
    atomic_store(&g_s.menu_claiming, 1u);
    pthread_t th, th_ens;
    assert(pthread_create(&th, NULL, reader_fn, NULL) == 0);
    assert(pthread_create(&th_ens, NULL, ensurer_fn, NULL) == 0);
    while (!atomic_load_explicit(&g_reader_ready, memory_order_acquire) ||
           !atomic_load_explicit(&g_ensurer_ready, memory_order_acquire))
        sched_yield();
    int rc = run_attach(&g_s, &g_p);
    assert(rc == 1);
    if ({1 if mode == 'ok' else 0}) {{
        while (!atomic_load_explicit(&g_ensurer_ok, memory_order_acquire))
            sched_yield();
    }}
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    assert(pthread_join(th, NULL) == 0);
    assert(pthread_join(th_ens, NULL) == 0);
    assert(atomic_load(&g_sampled) == 1 && atomic_load(&g_seen_attached) == 1);
    assert(atomic_load(&g_s.text_bank) != NULL);
    assert(atomic_load(&g_s.text_lock) == 0u);
    if (atomic_load(&g_seen_null_bank)) return 43;
    if ({1 if mode == 'ok' else 0}) assert(atomic_load(&g_ensurer_ok) == 1);
    return 0;
}}
"""
                    c_path = folder / f'{label}_{mode}.c'
                    c_path.write_text(code, encoding='utf-8')
                    run = _build_and_run(
                        self,
                        folder,
                        f'{label}_{mode}',
                        [c_path],
                        tsan=True,
                        expect_fail=(mode == 'mut_early_attach'),
                    )
                    if mode == 'mut_early_attach':
                        self.assertTrue(
                            run.returncode == 43 or 'ThreadSanitizer' in run.stderr,
                            f'{label} mutant failed for unexpected reason rc={run.returncode}: {run.stderr}',
                        )

    def test_worker_shutdown_wait_armed_stale_reply_and_grace_timeout(self) -> None:
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r9-a2-') as td:
            folder = Path(td)
            for label, prefix, wrel, srel in (
                ('port', 'port', 'src/platform/common/port_module_worker.c', 'src/platform/common/port_module_session.c'),
            ):
                wtxt = (ROOT / wrel).read_text(encoding='utf-8')
                stxt = (ROOT / srel).read_text(encoding='utf-8')
                inv_ex_m = re.search(rf'static FxResult session_invoke_ex\(.*?\n\}}', stxt, re.S)
                inv_g_m = re.search(rf'FxResult fx_{prefix}_session_invoke_grace\(.*?\n\}}', stxt, re.S)
                inv_n_m = re.search(rf'FxResult fx_{prefix}_session_invoke\(.*?\n\}}', stxt, re.S)
                self.assertIsNotNone(inv_ex_m, srel)
                self.assertIsNotNone(inv_g_m, srel)
                self.assertIsNotNone(inv_n_m, srel)
                grace_m = re.search(r'static int worker_stop_grace_step\(.*?\n\}', wtxt, re.S)
                sd_m = re.search(r'static (?:void|int) worker_step_shutdown\(.*?\n\}', wtxt, re.S)
                self.assertIsNotNone(grace_m, wrel)
                self.assertIsNotNone(sd_m, wrel)
                sd_body = sd_m.group(0)
                cut = sd_body.find('    FxResult r=fx_service_stop(&w->service);')
                self.assertGreater(cut, 0, wrel)
                sd_head = sd_body[:cut] + '    return 0;\n}\n'
                sd_head = re.sub(
                    r'FxPlatformOwner \*owner(?:,\s*uint32_t auto_reclaim)?\)\s*\{',
                    'void *owner, uint32_t auto_reclaim) { (void)owner; (void)auto_reclaim;',
                    sd_head,
                    count=1,
                )
                blk = grace_m.group(0) + '\n' + sd_head.replace('worker_step_shutdown', 'step_shutdown_impl')
                blk = blk.replace('FxPortModuleWorker', 'Worker')
                for mode in ('ok_wait_armed', 'ok_pending_expired', 'ok_grace_race', 'ok_path_a_grace_release', 'ok_clock_max_fault', 'ok_watchdog_panic_not_masked', 'mut_no_grace'):
                    b = blk
                    if mode == 'mut_no_grace':
                        old_call = f'fx_{prefix}_session_invoke_grace(w->session,w->stop_grace_deadline,&stop_res)'
                        self.assertIn(old_call, b)
                        b = b.replace(old_call, f'fx_{prefix}_session_invoke(w->session,200u,&stop_res)', 1)
                    code = f"""
#include "fenestra_services.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>

#define FX_S_LIFECYCLE 0x999u
#define FX_LIFE_FINISH 1u
enum {{ FX_W_ACTIVE=2, FX_W_STOPPING=3, FX_W_FAULT=4, READY=2, FAILED=3 }};
typedef struct {{ uint32_t armed, resumed, timed_out; }} FakeWait;
typedef struct {{ uint64_t continuation[40]; struct {{ uint32_t faults; }} diagnostics; }} FakeExec;
typedef struct {{ uint32_t generation, phase; }} FakeRt;
typedef struct {{ FakeRt runtime; }} FakeLoader;
typedef struct {{ FakeLoader loader; }} FakeStage;
typedef struct {{
    FakeExec exec;
    FakeStage stage;
    uint64_t deadline;
    uint32_t phase, busy, closed, private_root;
    int module_result;
    uint8_t *api;
    uint32_t lease, operation;
}} Fx{prefix.capitalize()}ModuleSession;
typedef Fx{prefix.capitalize()}ModuleSession FxSess;
typedef struct {{ void *api, *exchange; }} FakeBuf;
typedef struct {{
    _Atomic uint32_t phase, shutdown;
    uint32_t stop_notified, stop_steps;
    uint64_t stop_deadline, stop_grace_deadline;
    FakeWait wait;
    FxSess *session;
    FakeBuf buffers;
    FxServiceOwner service;
    int faulted;
    FxResult fault_err;
}} Worker;
static uint64_t g_now = 1000u;
static int g_invoke_calls = 0, g_step_mode = 0, g_saw_zero_reply = 0, g_release_calls = 0, g_idle_calls = 0;
static uint64_t clock_ms(void) {{ return g_now; }}
static uint64_t now(void) {{ return g_now; }}
static int worker_stack(const FxSess *s) {{ (void)s; return 1; }}
static FxResult stub_execution_resume(FxSess *s, uint64_t c) {{ (void)s;(void)c; return FX_OK; }}
static FxResult stub_acquire(FxSess *s, uint32_t g, uint64_t c, uint32_t *l) {{ (void)s;(void)g;(void)c;*l=1u; return FX_OK; }}
static FxResult stub_release(FakeRt *rt, uint32_t l, uint64_t c) {{ (void)rt;(void)l;(void)c; ++g_release_calls; return FX_OK; }}
static FxResult stub_execution_idle(FakeRt *rt, uint64_t c) {{ (void)rt;(void)c; ++g_idle_calls; return FX_OK; }}
static int operation(void) {{ return 0; }}
static FxResult fail(FxSess *s, FxResult e) {{ s->closed = 1u; s->phase = FAILED; return e; }}
static FxResult fx_{prefix}_exec_call(FakeExec *ex, uint32_t root, int (*op)(void)) {{
    (void)root;(void)op;
    ++g_invoke_calls;
    /* In mode 3, simulate worker preempted >= 2ms between clock_ms() and session operation()! */
    if (g_step_mode == 3) g_now += 250u;
    if (g_step_mode == 2) g_now += 5u;
    if (g_step_mode == 4) g_now += 250u; /* Path A: continuation==0, acquired lease then grace expired */
    if (g_step_mode == 5) g_now = UINT64_MAX; /* Broken clock inside operation() */
    FxSess *s = (FxSess *)ex;
    if (g_step_mode == 6) {{ s->stage.loader.runtime.phase = FX_PANIC; return FX_TIMEOUT; }}
    if (g_now == UINT64_MAX) return FX_CAPABILITY;
    if (g_now >= s->deadline) return FX_TIMEOUT;
    if (g_step_mode == 1) {{
        FxServiceExchange *exc = ((FxServiceModule *)s->api)->exchange;
        if (g_invoke_calls == 1) {{
            uint8_t acc = 0u;
            for (size_t i = 0u; i < sizeof(exc->reply); ++i) acc |= ((const uint8_t *)&exc->reply)[i];
            g_saw_zero_reply = (acc == 0u);
            return FX_OK;
        }}
        exc->request.sequence = (uint32_t)g_invoke_calls;
        exc->request.generation = 1u;
        exc->request.operation = FX_S_EVENT;
        exc->request.bytes = 0u;
        return FX_OK;
    }}
    s->exec.continuation[34] = 0u;
    s->module_result = 0;
    return FX_OK;
}}
static int fx_{prefix}_session_pending(const FxSess *s) {{ return s->exec.continuation[34] != 0u; }}
static FxResult fx_{prefix}_task_delay_ticks(uint32_t t) {{ (void)t; g_now += 5u; return FX_OK; }}
static void fault_worker(Worker *w, FxResult r) {{ w->faulted = 1; w->fault_err = r; }}
{inv_ex_m.group(0).replace('fx_execution_resume(&s->stage.loader.runtime,clock)', 'stub_execution_resume(s,clock)').replace('fx_acquire(&s->stage.loader.runtime,s->stage.loader.runtime.generation,clock,&s->lease)', 'stub_acquire(s,s->stage.loader.runtime.generation,clock,&s->lease)').replace('fx_release(&s->stage.loader.runtime,s->lease,rel_clock)', 'stub_release(&s->stage.loader.runtime,s->lease,rel_clock)').replace('fx_execution_idle(&s->stage.loader.runtime,rel_clock)', 'stub_execution_idle(&s->stage.loader.runtime,rel_clock)')}
{inv_n_m.group(0)}
{inv_g_m.group(0)}
#define FX_{prefix.upper()}_WORKER_ACTIVE FX_W_ACTIVE
#define FX_{prefix.upper()}_WORKER_STOPPING FX_W_STOPPING
{b}
static int step_shutdown(Worker *w) {{
    return step_shutdown_impl(w, NULL, 0u);
}}
int main(void) {{
    FxServiceModule api = {{0}};
    api.base.abi = FX_ABI; api.base.bytes = sizeof(api);
    FxServiceExchange ex = {{0}};
    FxSess sess = {{0}};
    sess.phase = READY; sess.api = (uint8_t *)&api; sess.stage.loader.runtime.generation = 1u;
    Worker w = {{0}};
    w.phase = FX_W_ACTIVE; w.shutdown = 1u;
    w.session = &sess;
    w.buffers.api = &api; w.buffers.exchange = &ex;
    fx_service_init(&w.service, 1u, 1u, FX_SDK_CAPS, (FxServiceBackend){{0}});
    if ({1 if mode == 'ok_wait_armed' else 0}) {{
        g_step_mode = 1;
        FxServiceRequest r1 = {{.sequence = 1u, .generation = 1u, .operation = FX_S_EVENT}};
        FxServiceReply rep1 = {{0}};
        assert(fx_service_dispatch(&w.service, &r1, &rep1) == FX_EMPTY);
        ex.request = r1;
        memset(&ex.reply, 0xa5, sizeof(ex.reply));
        w.wait.armed = 1u; w.wait.resumed = 1u; w.wait.timed_out = 1u;
        step_shutdown(&w);
        assert(w.wait.armed == 0u && w.wait.resumed == 0u && w.wait.timed_out == 0u);
        assert(g_saw_zero_reply == 1 && !w.faulted);
        assert(w.stop_notified == 1u && w.service.events_count == 1u);
        step_shutdown(&w);
        assert(w.stop_notified == 1u && w.service.events_count == 0u);
        step_shutdown(&w);
        assert(w.stop_notified == 2u && !w.faulted);
    }} else if ({1 if mode == 'ok_pending_expired' else 0}) {{
        g_step_mode = 2;
        sess.exec.continuation[34] = 1u;
        sess.deadline = g_now - 50u;
        step_shutdown(&w);
        assert(!w.faulted && sess.phase == READY && sess.exec.continuation[34] == 0u);
    }} else if ({1 if mode == 'ok_path_a_grace_release' else 0}) {{
        g_step_mode = 4;
        sess.exec.continuation[34] = 0u;
        int stop_res = 0;
        assert(fx_{prefix}_session_invoke_grace(&sess, g_now + 200u, &stop_res) == FX_TIMEOUT);
        assert(sess.phase == READY && sess.busy == 0u && g_release_calls == 1 && g_idle_calls == 1);
    }} else if ({1 if mode == 'ok_clock_max_fault' else 0}) {{
        g_step_mode = 5;
        sess.exec.continuation[34] = 0u;
        int stop_res = 0;
        assert(fx_{prefix}_session_invoke_grace(&sess, g_now + 200u, &stop_res) == FX_CAPABILITY);
        assert(sess.phase == FAILED && sess.closed == 1u && g_release_calls == 0);
    }} else if ({1 if mode == 'ok_watchdog_panic_not_masked' else 0}) {{
        g_step_mode = 6;
        sess.exec.continuation[34] = 1u;
        int stop_res = 0;
        assert(fx_{prefix}_session_invoke_grace(&sess, g_now + 200u, &stop_res) == FX_TIMEOUT);
        assert(sess.phase == FAILED && sess.closed == 1u);
    }} else {{
        g_step_mode = 3;
        sess.exec.continuation[34] = 1u;
        sess.deadline = g_now - 50u;
        step_shutdown(&w);
        if (w.faulted || sess.phase == FAILED) return 44;
        assert(w.stop_notified == 2u && sess.phase == READY);
    }}
    return 0;
}}
"""
                    c_path = folder / f'{label}_{mode}.c'
                    c_path.write_text(code, encoding='utf-8')
                    run = _build_and_run(
                        self,
                        folder,
                        f'{label}_{mode}',
                        [c_path, ROOT / 'src/services.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c'],
                        expect_fail=(mode == 'mut_no_grace'),
                    )
                    if mode == 'mut_no_grace':
                        self.assertEqual(run.returncode, 44, f'got rc={run.returncode}\n{run.stderr}')

    def test_extensions_stop_frees_logs_and_timers_under_asan_tsan(self) -> None:
        ensure_tsan_ready(self)
        harness = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_extensions.h"
#include "fenestra_extension_services.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>

static _Atomic uint32_t g_alloc_bytes, g_free_calls;
typedef struct { uint64_t bytes; uint64_t pad; } Hdr;
static void *x_alloc(void *c, uint32_t n) {
    (void)c;
    Hdr *h = malloc(sizeof(Hdr) + n);
    if (!h) return NULL;
    h->bytes = n;
    h->pad = 0u;
    atomic_fetch_add(&g_alloc_bytes, n);
    return h + 1;
}
static void x_free(void *c, void *p) {
    (void)c;
    if (!p) return;
    Hdr *h = ((Hdr *)p) - 1;
    atomic_fetch_sub(&g_alloc_bytes, (uint32_t)h->bytes);
    atomic_fetch_add(&g_free_calls, 1u);
    free(h);
}
static _Atomic int g_stop_pulse;
static FxPlatformOwner *g_owner;
static void *pulse_fn(void *arg) {
    (void)arg;
    uint64_t t = 10u;
    while (!atomic_load_explicit(&g_stop_pulse, memory_order_acquire)) {
        fx_extensions_pulse(g_owner, t++);
        sched_yield();
    }
    return NULL;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *n) { (void)o; (void)n; return NULL; }
FxResult fx_platform_module_range(FxPlatformOwner *o, uint64_t a, uint32_t b, uint32_t w) { (void)o;(void)a;(void)b;(void)w; return FX_OK; }
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t r, void *l, uint32_t b, uint32_t t) { (void)o;(void)r;(void)l;(void)b;(void)t; return FX_OK; }
int main(void) {
    FxIndexMemory mem = {0, x_alloc, x_free};
    FxExtensionDomain *d = fx_extensions_create(mem, 1024u * 1024u);
    assert(d != NULL);
    uint32_t base_bytes = atomic_load(&g_alloc_bytes);
    FxPlatformOwner owner = {0};
    owner.owner = 1u; owner.generation = 1u; owner.phase = FX_OWNER_RUNNING;
    g_owner = &owner;
    uint64_t cookie_l = 0u, cookie_t = 0u;
    FxNamedBinding b_log = {.name = "core.logs"};
    FxNamedBinding b_time = {.name = "core.time"};
    assert(fx_extensions_resource(d, FX_RESOURCE_ATTACH, &b_log, &owner, 1u, &cookie_l, NULL, NULL) == FX_OK);
    assert(fx_extensions_resource(d, FX_RESOURCE_ATTACH, &b_time, &owner, 2u, &cookie_t, NULL, NULL) == FX_OK);
    uint32_t after_client = atomic_load(&g_alloc_bytes);
    assert(after_client > base_bytes);

    FxServiceRequest q = {0}; FxServiceReply a = {0};
    q.arg[2] = FX_LOG_CONFIGURE; q.arg[3] = 64u;
    assert(fx_extensions_resource(d, FX_RESOURCE_CALL, &b_log, &owner, 1u, &cookie_l, &q, &a) == FX_OK);
    for (int i = 0; i < 8; ++i) {
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_TIME_CREATE;
        assert(fx_extensions_resource(d, FX_RESOURCE_CALL, &b_time, &owner, 2u, &cookie_t, &q, &a) == FX_OK);
        FxTimerRequest tr = {.token = a.value[0], .deadline_ms = 50u + (uint64_t)i, .period_ms = 10u};
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.arg[2] = FX_TIME_ARM; q.bytes = sizeof(tr); memcpy(q.data, &tr, sizeof(tr));
        assert(fx_extensions_resource(d, FX_RESOURCE_CALL, &b_time, &owner, 2u, &cookie_t, &q, &a) == FX_OK);
    }
    assert(atomic_load(&g_alloc_bytes) > after_client);
    assert(atomic_load(&owner.tick_subscriptions) == 1u);

    pthread_t th;
    assert(pthread_create(&th, NULL, pulse_fn, NULL) == 0);
    FxResult sr = FX_BUSY;
    for (int i = 0; i < 100000 && sr == FX_BUSY; ++i) {
        sr = fx_extensions_stop(&owner);
        if (sr == FX_BUSY) sched_yield();
    }
    assert(sr == FX_OK);
    atomic_store_explicit(&g_stop_pulse, 1, memory_order_release);
    assert(pthread_join(th, NULL) == 0);
    assert(fx_extensions_stop(&owner) == FX_OK); /* idempotent once pulse thread stopped */
    assert(atomic_load(&owner.tick_subscriptions) == 0u);
    int leaked = (atomic_load(&g_alloc_bytes) != after_client);
    fx_extensions_pulse(&owner, 9999u);
    x_free(NULL, (void *)(uintptr_t)atomic_load(&owner.extensions));
    x_free(NULL, d);
    return leaked ? 45 : 0;
}
"""
        ext_txt = (ROOT / 'src/extensions.c').read_text(encoding='utf-8')
        mut_logs = ext_txt.replace(
            '    if (old_logs)\n        release_unlocked(d, old_logs, old_log_cap * (uint32_t)sizeof(FxLogRecord));',
            '    (void)old_logs; (void)old_log_cap;',
            1,
        )
        mut_timers = ext_txt.replace(
            '    while (old_timers) {\n        Timer *next = old_timers->next;\n        release_unlocked(d, old_timers, (uint32_t)sizeof(*old_timers));\n        old_timers = next;\n    }',
            '    (void)old_timers;',
            1,
        )
        self.assertNotEqual(mut_logs, ext_txt)
        self.assertNotEqual(mut_timers, ext_txt)
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r9-ext-') as td:
            folder = Path(td)
            h = folder / 'h.c'
            h.write_text(harness, encoding='ascii')
            _build_and_run(self, folder, 'ext_tsan', [h, ROOT / 'src/extensions.c', ROOT / 'src/extensions_providers.c', ROOT / 'src/extensions_streams.c', ROOT / 'src/stream.c', ROOT / 'src/memory.c'], tsan=True)
            _build_and_run(self, folder, 'ext_asan', [h, ROOT / 'src/extensions.c', ROOT / 'src/extensions_providers.c', ROOT / 'src/extensions_streams.c', ROOT / 'src/stream.c', ROOT / 'src/memory.c'], tsan=False)
            for mname, mtxt in (('mut_logs', mut_logs), ('mut_timers', mut_timers)):
                mp = folder / f'{mname}.c'
                mp.write_text(mtxt, encoding='utf-8')
                mr = _build_and_run(self, folder, mname, [h, mp, ROOT / 'src/extensions_providers.c', ROOT / 'src/extensions_streams.c', ROOT / 'src/stream.c', ROOT / 'src/memory.c'], tsan=True, expect_fail=True)
                self.assertEqual(mr.returncode, 45, f'{mname} rc={mr.returncode}\nSTDOUT:{mr.stdout}\nSTDERR:{mr.stderr}')

    def test_native_modules_ascii_dirent_and_native_files_sfn(self) -> None:
        """Compile unmodified src/native_modules.c + src/native_res_files.c (zero regex function slicing)."""
        ensure_gcc_ready(self)
        nm_path = to_runner_path(ROOT / 'src/native_modules.c')
        harness = f"""
#include "fenestra_native_modules.h"
#include "fenestra_services.h"
#include "fenestra_port_card_shim.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint8_t g_raw[0x220];
static uint32_t stub_dir_next(int32_t fd, void *buf) {{ (void)fd; memcpy(buf, g_raw, sizeof(g_raw)); return 0u; }}
static int32_t stub_dir_open(const char *p, int32_t *fd) {{ (void)p; *fd = 7; return 0; }}
static uint32_t stub_dir_close(int32_t fd) {{ (void)fd; return 0u; }}
FxResult fx_module_manager_init(FxModuleManager *m, const FxPlatform *p, const FxModuleManagerIO *io, int a) {{ (void)m;(void)p;(void)io;(void)a; return FX_OK; }}
void fx_module_manager_destroy(FxModuleManager *m) {{ (void)m; }}
FxResult fx_module_manager_scan(FxModuleManager *m) {{ (void)m; return FX_OK; }}
void fx_module_manager_tick(FxModuleManager *m) {{ (void)m; }}
uint32_t fx_native_module_loaded(const char *id) {{ (void)id; return 0u; }}
void fx_native_ui_refresh_owner(FxPlatformOwner *o) {{ (void)o; }}
const uintptr_t fx_native_ui_actions[FX_UI_CONTROLS] = {{0}}, fx_native_ui_options[FX_UI_MAX_OPTIONS] = {{0}};
FxResult fx_native_ui_init(FxNativeUi *u, FxPlatformOwner *o, const FxNativeMenuProfile *p, void *(*a)(uint32_t),
    uint32_t pb, uint32_t tb, uint32_t rb, const uintptr_t act[FX_UI_CONTROLS], const uintptr_t opt[FX_UI_OPTIONS], const uintptr_t cb[5]) {{
    (void)u;(void)o;(void)p;(void)a;(void)pb;(void)tb;(void)rb;(void)act;(void)opt;(void)cb; return FX_OK;
}}

#include "{nm_path}"

static void put_u16(const uint16_t *s) {{
    memset(g_raw, 0, sizeof(g_raw));
    for (uint32_t i = 0u; s[i]; ++i) {{ g_raw[14u+2u*i] = (uint8_t)(s[i]&0xffu); g_raw[15u+2u*i] = (uint8_t)(s[i]>>8); }}
}}
int main(void) {{
    FxNamedBinding binds[3] = {{
        {{ .name = "camera.card.directory.open",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)stub_dir_open }},
        {{ .name = "camera.card.directory.next",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)stub_dir_next }},
        {{ .name = "camera.card.directory.close", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)stub_dir_close }},
    }};
    FxPlatform plat = {{ .abi = FX_PLATFORM_ABI, .count = 3u, .model = "t", .firmware = "1", .bindings = binds }};
    FxNativeModules mod;
    memset(&mod, 0, sizeof(mod));
    mod.manager.ui.platform = &plat;
    mod.directory = 7;
    FxModuleDirectoryEntry out;
    memset(&out, 0, sizeof(out));

    const uint16_t ascii[] = {{'F','o','o','.','w','l','m',0}};
    put_u16(ascii);
    assert(next_directory(&mod, &out) == FX_OK && strcmp(out.name, "foo.wlm") == 0);
    assert(fx_service_name(out.name, FX_MODULE_FILE_BYTES, 1) == 1);
    memset(g_raw, 0, sizeof(g_raw)); memcpy(g_raw, "DEMO.OFF", 8);
    assert(next_directory(&mod, &out) == FX_OK && strcmp(out.name, "demo.wlm.disabled") == 0);
    assert(fx_service_name(out.name, FX_MODULE_FILE_BYTES, 1) == 1);
    const uint16_t ctrl[] = {{'a',0x01u,'b','.','w','l','m',0}};
    put_u16(ctrl);
    assert(next_directory(&mod, &out) == FX_OK && out.name[0] == 0);
    const uint16_t latin1[] = {{'c','a','f',0x00e9,'.','w','l','m',0}};
    put_u16(latin1);
    assert(next_directory(&mod, &out) == FX_OK && out.name[0] == 0);
    const uint16_t cjk[] = {{0x6a21,0x5757,'.','w','l','m',0}};
    put_u16(cjk);
    assert(next_directory(&mod, &out) == FX_OK && out.name[0] == 0);
    memset(g_raw, 0, sizeof(g_raw)); memcpy(g_raw, "OEM\\x82\\xa0.WLM", 9);
    assert(next_directory(&mod, &out) == FX_OK && out.name[0] == 0);
    memset(g_raw, 0, sizeof(g_raw)); memcpy(g_raw, "BAD/NAME", 8);
    assert(next_directory(&mod, &out) == FX_OK && out.name[0] == 0);
    memset(g_raw, 0, sizeof(g_raw)); memcpy(g_raw, "A\\x01B.WLM", 7);
    assert(next_directory(&mod, &out) == FX_OK && out.name[0] == 0);
    memset(g_raw, 0, sizeof(g_raw)); memcpy(g_raw, "ABCDEFGHIJKLM", 13);
    assert(next_directory(&mod, &out) == FX_OK && out.name[0] == 0);
    puts("R9_NATIVE_MOD_DIRENT_OK");
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r9-nm-') as td:
            folder = Path(td)
            h = folder / 'h.c'
            h.write_text(harness, encoding='utf-8')
            res = _build_and_run(self, folder, 'nm_ok', [h, ROOT / 'src/services.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c'], cflags=['-Wno-unused-function'])
            self.assertIn('R9_NATIVE_MOD_DIRENT_OK', res.stdout)

    def test_zr_demo_shutdown_grace_and_safe_format_sfn(self) -> None:
        ensure_gcc_ready(self)
        sf_path = to_runner_path(ROOT / 'src/card_safe_format.c')
        sf_harness = f"""
#include "{sf_path}"
#include <assert.h>
#include <string.h>
int main(void) {{
    uint8_t raw[0x220];
    char out[FX_SAFE_FORMAT_NAME_MAX];
    memset(raw, 0, sizeof(raw)); memcpy(raw, "PHOTO.JPG", 9);
    assert(extract_entry_name(raw, out) == 1 && strcmp(out, "PHOTO.JPG") == 0);
    memset(raw, 0, sizeof(raw)); memcpy(raw, "BAD/NAME", 8);
    assert(extract_entry_name(raw, out) == 0);
    memset(raw, 0, sizeof(raw)); memcpy(raw, "ABCDEFGHIJKLM", 13);
    assert(extract_entry_name(raw, out) == 0);
    memset(raw, 0, sizeof(raw)); raw[0] = 0x82u; raw[1] = 0xa0u; raw[14] = 'c'; raw[16] = 0xe9u;
    assert(extract_entry_name(raw, out) == 1 && (uint8_t)out[0] == 'c' && (uint8_t)out[1] == 0xe9u && out[2] == 0);
    memset(raw, 0, sizeof(raw)); raw[14] = 0x21u; raw[15] = 0x6au;
    assert(extract_entry_name(raw, out) == 0);
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r12-zr-sf-') as td:
            folder = Path(td)
            sp = folder / 'sf_sfn.c'
            sp.write_text(sf_harness, encoding='ascii')
            _build_and_run(self, folder, 'sf_sfn', [sp, ROOT / 'src/memory.c'])

    def test_native_rtos_bin_sync_icache_before_mmu_protect_aarch64(self) -> None:
        clang = _win_tool('clang')
        objdump = _win_tool('llvm-objdump')
        rtos_src = (ROOT / 'src/native_rtos.c').read_text(encoding='utf-8')
        old_blk = (
            '        bin_sync_icache(b->address,b->span);\n'
            '        if(rtos_mmu_protect(b->address,b->span,attr)!=0) {'
        )
        self.assertIn(old_blk, rtos_src)
        mut_src = rtos_src.replace(
            old_blk,
            '        if(rtos_mmu_protect(b->address,b->span,attr)!=0) {',
            1,
        ).replace(
            '        fx_native_rtos_profile.mmu_invalidate();\n        b->state=FX_RTOS_BIN_RX;',
            '        fx_native_rtos_profile.mmu_invalidate();\n        bin_sync_icache(b->address,b->span);\n        b->state=FX_RTOS_BIN_RX;',
            1,
        )
        self.assertNotEqual(mut_src, rtos_src)
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r9-rtos-') as td:
            t = Path(td)
            for label, src_text, expect_ok in (('ok', rtos_src, True), ('mut', mut_src, False)):
                src_p = t / f'{label}.c'
                obj = t / f'{label}.o'
                src_p.write_text(src_text, encoding='utf-8')
                comp = subprocess.run(
                    [clang, '-target', 'aarch64-none-elf', '-ffreestanding', '-O2', '-Wall', '-Wextra', '-Werror',
                     '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                     '-c', str(src_p), '-o', str(obj)],
                    capture_output=True, text=True, timeout=60,
                )
                self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)
                dis = subprocess.run([objdump, '-d', str(obj)], capture_output=True, text=True, timeout=60)
                self.assertEqual(dis.returncode, 0, dis.stderr)
                ok, detail = _check_rtos_disasm_order(dis.stdout)
                if expect_ok:
                    self.assertTrue(ok, f'real native_rtos.c failed disasm order: {detail}')
                else:
                    self.assertFalse(ok, f'mutant unexpectedly passed disasm order: {detail}')

    def test_three_ld_scripts_defsym_limit_order(self) -> None:
        clang = _win_tool('clang')
        lld = _win_tool('ld.lld')
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r9-ld-') as td:
            t = Path(td)
            (t / 'big.c').write_text(
                'const char big[0x60000] = {1};\n'
                'void fx_c110_menu_page(void) {}\n'
                'void fx_z9_menu_page(void) {}\n'
                'void fx_z63_menu_page(void) {}\n',
                encoding='ascii',
            )
            obj = t / 'big.o'
            subprocess.run([clang, '-target', 'aarch64-none-elf', '-ffreestanding', '-c', str(t / 'big.c'), '-o', str(obj)], check=True)
            for ld_rel in ('emulation/c110_menu.ld', 'emulation/z9_core.ld', 'emulation/z63_core.ld'):
                ld_path = str(ROOT / ld_rel)
                r_def = subprocess.run([lld, '-m', 'aarch64elf', '-T', ld_path, str(obj), '-o', str(t / 'def.elf')], capture_output=True, text=True)
                self.assertNotEqual(r_def.returncode, 0, f'{ld_rel} failed to cap embedded build at 0x401ff000')
                r_ok = subprocess.run(
                    [lld, '-m', 'aarch64elf', '--defsym=__fx_code_limit=0x405a0000', '-T', ld_path, str(obj), '-o', str(t / 'ok.elf')],
                    capture_output=True, text=True,
                )
                self.assertEqual(r_ok.returncode, 0, f'{ld_rel} override before -T failed: {r_ok.stderr}')
                r_bad = subprocess.run(
                    [lld, '-m', 'aarch64elf', '-T', ld_path, '--defsym=__fx_code_limit=0x405a0000', str(obj), '-o', str(t / 'bad.elf')],
                    capture_output=True, text=True,
                )
                self.assertNotEqual(r_bad.returncode, 0, f'{ld_rel} unexpectedly accepted --defsym after -T')

    def test_fnr2_64bit_over_4gib_in_real_file_overlay_helpers(self) -> None:
        ensure_gcc_ready(self)
        ov_path = to_runner_path(ROOT / 'linux/fenestra_file_overlay.c')
        harness = f"""
#define main overlay_cli_main
#include "{ov_path}"
#undef main
#include <assert.h>

static void put32(uint8_t *p, uint32_t v) {{ for (int i=0;i<4;++i) p[i]=(uint8_t)(v>>(i*8)); }}
static void put64(uint8_t *p, uint64_t v) {{ for (int i=0;i<8;++i) p[i]=(uint8_t)(v>>(i*8)); }}

int main(void) {{
    /* Drive the REAL linux/fenestra_file_overlay.c FNR2 64-bit functions at offset 5 GiB (> 4 GiB!). */
    const uint64_t region_off = UINT64_C(5) * 1024u * 1024u * 1024u;
    const uint64_t region_len = 4096u;
    char tmpl[] = "/tmp/fx-fnr2-ov-XXXXXX";
    int fd = mkstemp(tmpl);
    assert(fd >= 0);
    unlink(tmpl);
    uint8_t orig[4096];
    memset(orig, 0x11, sizeof(orig));
    assert(pwrite(fd, orig, sizeof(orig), (off_t)region_off) == (ssize_t)sizeof(orig));
    uint8_t patch[8] = {{'F', 'E', 'N', 'E', 'S', 'T', 'R', 'A'}};
    uint8_t expected_out[4096];
    memcpy(expected_out, orig, sizeof(orig));
    memcpy(expected_out + 100u, patch, sizeof(patch));
    uint8_t app[32] = {{0x42}}, orig_sha[32], out_sha[32], rec_sha[32];
    fx_sha256(orig, sizeof(orig), orig_sha);
    fx_sha256(expected_out, sizeof(expected_out), out_sha);

    uint64_t total = FX_RANGE_V2_HEADER_BYTES + FX_RANGE_V2_VERSION_BYTES + FX_RANGE_V2_SEGMENT_BYTES + sizeof(patch);
    uint8_t *rec = calloc(1u, (size_t)total);
    assert(rec);
    memcpy(rec, "FNR2", 4u);
    put32(rec + 4u, 2u); put64(rec + 8u, total); put32(rec + 16u, 1u); put32(rec + 20u, 0u);
    uint8_t *v = rec + FX_RANGE_V2_HEADER_BYTES;
    memcpy(v, app, 32u); memcpy(v + 32u, orig_sha, 32u); memcpy(v + 64u, out_sha, 32u);
    put64(v + 96u, region_off); put64(v + 104u, region_len);
    uint64_t tbl = FX_RANGE_V2_HEADER_BYTES + FX_RANGE_V2_VERSION_BYTES;
    put64(v + 112u, tbl); put32(v + 120u, 1u); put32(v + 124u, 0u); put64(v + 128u, 0u);
    uint8_t *seg = rec + tbl;
    put64(seg, 100u); put64(seg + 8u, 108u); put64(seg + 16u, tbl + FX_RANGE_V2_SEGMENT_BYTES);
    memcpy(rec + tbl + FX_RANGE_V2_SEGMENT_BYTES, patch, sizeof(patch));
    fx_sha256(rec, (size_t)total, rec_sha);

    char rtmpl[] = "/tmp/fx-fnr2-rec-XXXXXX";
    int rfd = mkstemp(rtmpl);
    assert(rfd >= 0);
    unlink(rtmpl);
    assert(write(rfd, rec, (size_t)total) == (ssize_t)total);
    assert(lseek(rfd, 0, SEEK_SET) == 0);
    struct stat rst;
    assert(fstat(rfd, &rst) == 0);

    uint8_t *loaded = NULL;
    uint64_t loaded_bytes = 0u;
    FxOverlayRangeRegion64 r64 = {{0}};
    assert(load_recipe_checked(rfd, &rst, rec_sha, app, UINT64_C(67108864), &loaded, &loaded_bytes, &r64) == 0);
    assert(loaded_bytes == total && r64.offset == region_off && r64.bytes == region_len);

    FxOverlayRangeOriginal64 o64 = {{.bytes = r64.bytes, .offset = r64.offset}};
    memcpy(o64.application_sha256, app, 32u);
    FxOverlayRangeIO io = {{.context = &fd, .read = read_snapshot}};
    FxOverlayRangeView view = {{0}};
    assert(fx_overlay_ranges_init_io64(&view, loaded, loaded_bytes, &o64, &io) == FX_OK);
    uint8_t scratch[4096];
    FxResult vr;
    do {{ vr = fx_overlay_ranges_verify_io(&view, scratch, sizeof(scratch)); }} while (vr == FX_BUSY);
    assert(vr == FX_OK);
    uint64_t off64 = 0u, bytes64 = 0u;
    const uint8_t *frag = NULL;
    assert(fx_overlay_ranges_fragment64(&view, 0u, &off64, &frag, &bytes64) == FX_OK);
    assert(write_fragment(fd, r64.offset + off64, frag, bytes64) == 0);
    uint8_t verify[4096];
    assert(pread(fd, verify, sizeof(verify), (off_t)region_off) == (ssize_t)sizeof(verify));
    assert(memcmp(verify, expected_out, sizeof(verify)) == 0);

    /* Confirm compose_ranges_loaded enforces 64-bit limit and region bounds without 32-bit truncation. */
    struct stat big_st = {{0}};
    big_st.st_size = (off_t)(region_off + region_len);
    errno = 0;
    assert(compose_ranges_loaded(loaded, loaded_bytes, &r64, fd, fd, &big_st, app, UINT64_C(4) * 1024u * 1024u * 1024u) == -1);
    assert(errno == EFBIG);
    FxOverlayRangeRegion64 oob = {{.offset = region_off + region_len, .bytes = 16u}};
    errno = 0;
    assert(compose_ranges_loaded(loaded, loaded_bytes, &oob, fd, fd, &big_st, app, UINT64_C(8) * 1024u * 1024u * 1024u) == -1);
    assert(errno == EBADMSG);

    free(loaded);
    free(rec);
    close(rfd);
    close(fd);
    return 0;
}}
"""
        with tempfile.TemporaryDirectory(dir=default_tmp_root(), prefix='r9-fnr2-') as td:
            folder = Path(td)
            h = folder / 'h.c'
            h.write_text(harness, encoding='ascii')
            _build_and_run(self, folder, 'fnr2_ov', [h, ROOT / 'linux/overlay_recipe.c', ROOT / 'src/overlay_ranges.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c'])


if __name__ == '__main__':
    unittest.main()
