"""Regression tests for Stage-2 Core additions (5B-Core R96-97 & 5C-Core R15-05)."""
from __future__ import annotations

from pathlib import Path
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
TMP_ROOT = default_tmp_root()


def _build_and_run(td: Path, name: str, srcs: list[Path], harness: str, mode: str) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    flags = (
        ['-fsanitize=thread', '-pthread']
        if mode == 'tsan'
        else ['-fsanitize=address,undefined', '-fno-omit-frame-pointer']
    )
    cmd = [
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
        *flags,
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        to_runner_path(c_path),
        *(to_runner_path(s) for s in srcs),
        '-o', to_runner_path(exe_path),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    prefix = tsan_exec_prefix() if mode == 'tsan' else asan_exec_prefix()
    res = run_cmd([*prefix, to_runner_path(exe_path)], capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class Stage2CoreTests(unittest.TestCase):
    def test_5c_core_priority_sticky_stop_on_full_event_queue(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_services.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static uint32_t g_wakes = 0u;
static void on_wake(void *ctx) { (void)ctx; ++g_wakes; }

static FxResult poll_event(FxServiceOwner *s, uint32_t seq, uint32_t *ev, uint32_t *val) {
    FxServiceRequest q;
    FxServiceReply a;
    memset(&q, 0, sizeof(q));
    memset(&a, 0, sizeof(a));
    q.sequence = seq;
    q.operation = FX_S_EVENT;
    q.generation = 1u;
    FxResult r = fx_service_dispatch(s, &q, &a);
    if (r == FX_OK) {
        *ev = (uint32_t)a.value[0];
        *val = (uint32_t)a.value[1];
    }
    return r;
}

int main(void) {
    FxServiceOwner owner;
    fx_service_init(&owner, 7u, 1u, FX_SDK_QUERY, (FxServiceBackend){0});
    owner.wake_callback = on_wake;

    /* Fill all 8 slots with ACTION events. */
    for (uint32_t i = 0u; i < FX_SERVICE_EVENTS; ++i) {
        assert(fx_service_event(&owner, FX_EVENT_ACTION, 100u + i) == FX_OK);
    }
    /* Non-STOP event on full queue still returns FX_BUSY. */
    assert(fx_service_event(&owner, FX_EVENT_ACTION, 999u) == FX_BUSY);

    /* FX_EVENT_STOP on full queue MUST succeed, wake, and jump to head (R15-05). */
    uint32_t wakes_before = g_wakes;
    assert(fx_service_event(&owner, FX_EVENT_STOP, 42u) == FX_OK);
    assert(g_wakes == wakes_before + 1u);
    assert(owner.events_count == FX_SERVICE_EVENTS);

    /* Duplicate STOP coalesces value without displacing another slot. */
    assert(fx_service_event(&owner, FX_EVENT_STOP, 77u) == FX_OK);
    assert(owner.events_count == FX_SERVICE_EVENTS);

    /* Next FX_S_EVENT immediately receives FX_EVENT_STOP with coalesced value 77. */
    uint32_t seq = 1u, ev = 0u, val = 0u;
    assert(poll_event(&owner, seq++, &ev, &val) == FX_OK);
    assert(ev == FX_EVENT_STOP && val == 77u);

    /* Remaining 7 earlier ACTION events preserved in FIFO order (100..106; 107 displaced). */
    for (uint32_t i = 0u; i < FX_SERVICE_EVENTS - 1u; ++i) {
        assert(poll_event(&owner, seq++, &ev, &val) == FX_OK);
        assert(ev == FX_EVENT_ACTION && val == 100u + i);
    }
    assert(poll_event(&owner, seq++, &ev, &val) == FX_EMPTY);
    assert(owner.events_count == 0u);

    /* STOP on empty queue works cleanly too. */
    assert(fx_service_event(&owner, FX_EVENT_STOP, 5u) == FX_OK);
    assert(poll_event(&owner, seq++, &ev, &val) == FX_OK);
    assert(ev == FX_EVENT_STOP && val == 5u);
    assert(poll_event(&owner, seq++, &ev, &val) == FX_EMPTY);

    /* Inactive owner still rejects STOP with FX_STATE. */
    assert(fx_service_stop(&owner) == FX_OK);
    assert(fx_service_event(&owner, FX_EVENT_STOP, 1u) == FX_STATE);
    puts("STAGE2_5C_PASS");
    return 0;
}
'''
        srcs = [ROOT / 'src/services.c', ROOT / 'src/module.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c']
        with tempfile.TemporaryDirectory(prefix='fx-s2-5c-', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 's2_5c', srcs, harness, 'asan')
            self.assertIn('STAGE2_5C_PASS', out)

    def test_5b_core_module_manager_resume_and_tsan(self) -> None:
        ensure_tsan_ready(self)
        harness = r'''
#include "fenestra_module_manager.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void *h_alloc(void *ctx, uint32_t bytes) { (void)ctx; return calloc(1u, bytes ? bytes : 1u); }
static void h_free(void *ctx, void *p) { (void)ctx; free(p); }
static FxResult dir_open(void *ctx) { (void)ctx; return FX_EMPTY; }
static FxResult dir_next(void *ctx, FxModuleDirectoryEntry *e) { (void)ctx; (void)e; return FX_EMPTY; }
static FxResult dir_close(void *ctx) { (void)ctx; return FX_OK; }
static FxResult dir_read(void *ctx, const char *n, uint8_t *b, uint32_t c, uint32_t *g) {
    (void)ctx; (void)n; (void)b; (void)c; if (g) *g = 0u; return FX_EMPTY;
}
static FxResult dir_rename(void *ctx, const char *a, const char *b) { (void)ctx; (void)a; (void)b; return FX_OK; }
FxResult fx_extensions_stop(FxPlatformOwner *o, uint32_t p) { (void)o; (void)p; return FX_OK; }

static FxModuleManager g_mgr;
static _Atomic uint32_t g_stop_thr = 0u;

static void *tick_worker(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop_thr, memory_order_acquire)) {
        fx_module_manager_tick(&g_mgr);
    }
    return NULL;
}

int main(void) {
    static const FxNamedBinding k_bind = {
        .name = "test.binding", .kind = 1u, .abi = 1u, .version = 1u, .bytes = 4u, .address = 0x40000000u,
    };
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI;
    plat.bindings = &k_bind;
    plat.count = 1u;
    FxModuleManagerIO io;
    memset(&io, 0, sizeof(io));
    io.directory.open = dir_open;
    io.directory.next = dir_next;
    io.directory.close = dir_close;
    io.directory.read = dir_read;
    io.rename = dir_rename;
    io.memory.allocate = h_alloc;
    io.memory.release = h_free;
    io.index_budget = 65536u;

    assert(fx_module_manager_init(&g_mgr, &plat, &io, 0) == FX_OK);
    assert(fx_module_manager_scan(&g_mgr) == FX_OK);

    /* Shutdown blocks subsequent scan/filter/page. */
    fx_module_manager_shutdown(&g_mgr);
    assert(fx_module_manager_scan(&g_mgr) == FX_STATE);
    assert(fx_module_manager_filter(&g_mgr, "a", 2u) == FX_STATE);
    assert(fx_module_manager_page(&g_mgr, 0u) == FX_STATE);

    /* Resume clears shutdown gate so scan/filter/page succeed again (R96-97). */
    fx_module_manager_resume(&g_mgr);
    assert(fx_module_manager_scan(&g_mgr) == FX_OK);
    assert(fx_module_manager_filter(&g_mgr, "abc", 4u) == FX_OK);
    assert(fx_module_manager_page(&g_mgr, 0u) == FX_OK);

    /* TSan race check: concurrent tick vs shutdown/resume cycles. */
    pthread_t th;
    assert(pthread_create(&th, NULL, tick_worker, NULL) == 0);
    for (int i = 0; i < 200; ++i) {
        fx_module_manager_shutdown(&g_mgr);
        fx_module_manager_resume(&g_mgr);
    }
    atomic_store_explicit(&g_stop_thr, 1u, memory_order_release);
    assert(pthread_join(th, NULL) == 0);
    assert(fx_module_manager_scan(&g_mgr) == FX_OK);
    fx_module_index_destroy(&g_mgr.index);
    puts("STAGE2_5B_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/module_manager.c', ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_events.c', ROOT / 'src/platform_ui_snapshot.c', ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/services.c', ROOT / 'src/accounting.c', ROOT / 'src/capacity.c',
            ROOT / 'src/native_call.c', ROOT / 'src/slot_pool.c', ROOT / 'src/module.c',
            ROOT / 'src/sha256.c', ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx-s2-5b-', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 's2_5b', srcs, harness, 'tsan')
            self.assertIn('STAGE2_5B_PASS', out)


if __name__ == '__main__':
    unittest.main()
