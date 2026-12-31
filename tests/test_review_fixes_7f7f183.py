"""Real-code regression tests for the post-7f7f183 review fixes."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tsan_exec_prefix,
)

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = default_tmp_root()


def _to_wsl(p: Path) -> str:
    return to_runner_path(p)


def _compile_run_wsl(d: Path, name: str, sources: list[Path], code: str, mode: str) -> subprocess.CompletedProcess[str]:
    src = d / f'{name}.c'
    exe = d / name
    src.write_text(code, encoding='utf-8', newline='\n')
    flags = ['-fsanitize=thread'] if mode == 'tsan' else ['-fsanitize=address,undefined', '-fno-omit-frame-pointer']
    cmd = [
        'gcc', '-std=c11', '-O1', '-g',
        '-Wall', '-Wextra', '-Werror', '-pthread', *flags,
        '-I', _to_wsl(ROOT / 'include'),
        _to_wsl(src), *(_to_wsl(s) for s in sources), '-o', _to_wsl(exe),
    ]
    run_cmd(cmd, check=True, timeout=120)
    run_prefix = tsan_exec_prefix() if mode == 'tsan' else asan_exec_prefix()
    run = run_cmd([*run_prefix, _to_wsl(exe)], capture_output=True, text=True, timeout=60)
    if run.returncode != 0:
        raise AssertionError(f'{name} failed ({run.returncode}):\nSTDOUT:\n{run.stdout}\nSTDERR:\n{run.stderr}')
    return run


class ReviewFixes7f7f183Tests(unittest.TestCase):
    def test_real_resident_wake_isolation_owner_fault_and_busy_retry(self) -> None:
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_memory.h"
#include "fenestra_native_sdk.h"
#include "fenestra_worker_wait.h"
#include "fenestra_resident.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxExtensionDomain *g_domain;
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return g_domain; }
struct FxHookRegistry;
uint32_t fx_hooks_owner_count(const struct FxHookRegistry *h, const FxPlatformOwner *o) { (void)h; (void)o; return 0u; }

static FxWorkerWait g_ctrl_wait;
static FxPlatformOwner *g_entered_owner = NULL;
static void resident_wake(void *context) { fx_worker_wait_signal(context); }
static FxResult resident_owner_ready(void *context, FxPlatformOwner *owner) {
    FxWorkerWait *wait = context;
    g_entered_owner = owner;
    if (wait && wait->initialized) {
        owner->wake_context = wait;
        atomic_store_explicit(&owner->wake_callback, (uintptr_t)resident_wake, memory_order_release);
    }
    return FX_OK;
}

static uint8_t g_pkg[188];
static void put32(uint8_t *b, uint32_t at, uint32_t v) {
    b[at] = (uint8_t)v; b[at + 1u] = (uint8_t)(v >> 8);
    b[at + 2u] = (uint8_t)(v >> 16); b[at + 3u] = (uint8_t)(v >> 24);
}
static void make_pkg(uint8_t id, FxDiscoveredModule *d) {
    memset(g_pkg, 0, sizeof(g_pkg));
    memcpy(g_pkg, "FENESTRA", 8u);
    put32(g_pkg, 8u, 4u); put32(g_pkg, 12u, 128u); put32(g_pkg, 16u, 1u); put32(g_pkg, 20u, 1u);
    g_pkg[24] = id;
    put32(g_pkg, 88u, sizeof(g_pkg)); put32(g_pkg, 92u, 8192u); put32(g_pkg, 100u, 2u);
    put32(g_pkg, 116u, FX_MODULE_ENTRY_NATIVE);
    put32(g_pkg, 128u, 0u); put32(g_pkg, 132u, 176u); put32(g_pkg, 136u, 4u); put32(g_pkg, 140u, 4u);
    put32(g_pkg, 144u, FX_READ | FX_EXECUTE); put32(g_pkg, 148u, 4096u); put32(g_pkg, 152u, 4096u);
    put32(g_pkg, 156u, 180u); put32(g_pkg, 160u, 8u); put32(g_pkg, 164u, 4096u);
    put32(g_pkg, 168u, FX_READ | FX_WRITE); put32(g_pkg, 172u, 4096u);
    put32(g_pkg, 176u, UINT32_C(0xd65f03c0));
    fx_sha256(g_pkg + 128u, sizeof(g_pkg) - 128u, g_pkg + 56u);
    memset(d, 0, sizeof(*d));
    strcpy(d->id, "res_test");
    strcpy(d->file, "res_test.wlm");
    d->enabled = 1u;
    d->entry_abi = FX_MODULE_ENTRY_NATIVE;
    d->bytes = sizeof(g_pkg);
    d->image_bytes = 8192u;
    fx_sha256(g_pkg, sizeof(g_pkg), d->digest);
}

static void *alloc_cb(void *ctx, uint32_t n) { (void)ctx; return malloc(n ? n : 1u); }
static void free_cb(void *ctx, void *p) { (void)ctx; free(p); }
static void *rtos_alloc_cb(uint32_t n, uint32_t align) { (void)align; return malloc(n ? n : 1u); }
static void rtos_free_cb(void *p) { free(p); }
static FxResult protect_cb(void *ctx, FxPlatformOwner *o, uint8_t *p, uint32_t n, uint32_t f) {
    (void)ctx; (void)o; (void)p; (void)n; (void)f; return FX_OK;
}
static FxResult read_cb(void *ctx, const char *name, uint8_t *out, uint32_t cap, uint32_t *bytes) {
    (void)ctx; (void)name; assert(cap > sizeof(g_pkg));
    memcpy(out, g_pkg, sizeof(g_pkg)); *bytes = sizeof(g_pkg); return FX_OK;
}

static int g_mode = 0;
static uint32_t g_notify_calls = 0u;
static FxResult g_notify_rc = FX_OK;
static const FxNativeBootstrap *g_saved_api = NULL;
static FxResult notify_cb(void *ctx, uint32_t ev) {
    (void)ctx; (void)ev; ++g_notify_calls; return g_notify_rc;
}
static FxResult g_stop_hook_rc = FX_OK;
static uint32_t g_stop_hook_calls = 0u;
static FxResult test_stop_res(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                              uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)b; (void)o; (void)tok; (void)q; (void)a;
    if (op == FX_RESOURCE_ATTACH) { *cookie = 1u; return FX_OK; }
    if (op == FX_RESOURCE_PANIC || op == FX_RESOURCE_DETACH) {
        ++g_stop_hook_calls;
        if (g_stop_hook_rc == FX_BUSY) return FX_BUSY;
        *cookie = 0u;
        return g_stop_hook_rc;
    }
    return FX_ARGUMENT;
}

static int entry_cb(void *ctx, uintptr_t addr, const FxNativeBootstrap *api, FxNativeExports *out) {
    (void)ctx; (void)addr;
    g_saved_api = api;
    out->purpose = FX_MODULE_SERVICE;
    out->notify = notify_cb;
    if (g_mode == 1) {
        /* External fx_owner_latch_fault() during entry() without calling bootstrap->fault(). */
        assert(g_entered_owner != NULL);
        assert(fx_owner_latch_fault(g_entered_owner, FX_BOUNDS) == 1);
        return 0;
    }
    if (g_mode == 2) {
        /* Direct bootstrap->fault() must wake controller wait via resident_wake. */
        assert(api->fault(api->context, FX_IO, 77u) == FX_IO);
        return 0;
    }
    if (g_mode == 3) {
        /* Open a FX_BIND_DEVICE lease via real service dispatch so panic teardown invokes test_stop_res. */
        FxServiceRequest q = {0};
        FxServiceReply a = {0};
        q.sequence = 1u;
        q.operation = FX_S_PLATFORM;
        q.arg[0] = FX_BIND_OPEN;
        q.bytes = 64u;
        memcpy(q.data, "test.dev", 8u);
        FxResult or = api->request(api->context, &q, &a);
        if (or != FX_OK) { fprintf(stderr, "OPEN_RC=%d\n", (int)or); abort(); }
        return 0;
    }
    return 0;
}

int main(void) {
    FxResidentHost host = {
        .memory = {0, alloc_cb, free_cb},
        .source_memory = {0, alloc_cb, free_cb},
        .context = &g_ctrl_wait,
        .prepare_owner = resident_owner_ready,
        .protect = protect_cb,
        .enter = entry_cb,
    };
    FxModuleDirectory io = {.read = read_cb};
    FxNamedBinding bindings[3] = {
        {.name = "test.dev", .kind = FX_BIND_DEVICE, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)test_stop_res},
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rtos_alloc_cb},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rtos_free_cb},
    };
    FxPlatform platform = {
        .abi = 1u, .count = 3u, .model = "ZR test", .firmware = "test", .bindings = bindings,
        .io = {.resource = test_stop_res},
    };

    /* Case 1: Positive control on fx_schedule_resource authentication. */
    FxPlatformOwner direct = {0};
    assert(fx_worker_wait_init(&g_ctrl_wait, NULL, 33u) == FX_CAPABILITY);
    assert(fx_worker_wait_bind(&direct, &g_ctrl_wait) == FX_OK);
    uint64_t sched_cookie = 0u;
    assert(fx_schedule_resource(FX_RESOURCE_ATTACH, &direct, &sched_cookie, NULL, NULL) == FX_OK);

    /* Case 2: bootstrap->fault() wakes controller wait via resident_wake AND blocks fx_schedule_resource. */
    FxDiscoveredModule dm;
    make_pkg(1u, &dm);
    platform.module_identity[0] = 1u;
    g_domain = fx_extensions_create((FxIndexMemory){0, alloc_cb, free_cb}, 256u * 1024u);
    assert(g_domain);
    g_mode = 2;
    g_notify_calls = 0u;
    g_notify_rc = FX_OK;
    uint64_t before_epoch = fx_worker_wait_ticket(&g_ctrl_wait);
    uint32_t before_sig = atomic_load(&g_ctrl_wait.signals);
    FxResident *r2 = NULL;
    assert(fx_resident_start(&r2, &platform, &dm, 1u, 1u, &io, host) == FX_IO);
    assert(r2 != NULL && fx_resident_phase(r2) == FX_RESIDENT_FAULT);
    assert(fx_resident_error(r2) == FX_IO && fx_resident_detail(r2) == 77u);
    assert(fx_worker_wait_ticket(&g_ctrl_wait) > before_epoch);
    assert(atomic_load(&g_ctrl_wait.signals) == before_sig + 1u);
    uint64_t res_sched_cookie = 0u;
    assert(fx_schedule_resource(FX_RESOURCE_ATTACH, fx_resident_owner(r2), &res_sched_cookie, NULL, NULL) == FX_CAPABILITY);
    /* notify() returning FX_BUSY MUST keep fx_resident_poll() returning FX_BUSY (never swallowed by first_error). */
    g_notify_rc = FX_BUSY;
    assert(fx_resident_poll(r2) == FX_BUSY);
    g_notify_rc = FX_OK;
    assert(fx_resident_poll(r2) == FX_IO);
    assert(g_notify_calls == 2u);

    /* Case 3: External fx_owner_latch_fault() during entry() transitions LOADING -> FAULT, preserves first_error, and wakes! */
    make_pkg(2u, &dm);
    platform.module_identity[0] = 2u;
    g_mode = 1;
    g_notify_calls = 0u;
    g_notify_rc = FX_OK;
    before_sig = atomic_load(&g_ctrl_wait.signals);
    FxResident *r1 = NULL;
    assert(fx_resident_start(&r1, &platform, &dm, 2u, 1u, &io, host) == FX_BOUNDS);
    assert(r1 != NULL && fx_resident_phase(r1) == FX_RESIDENT_FAULT);
    assert(fx_resident_error(r1) == FX_BOUNDS);
    assert(atomic_load(&g_ctrl_wait.signals) == before_sig + 1u);
    assert(fx_resident_poll(r1) == FX_BOUNDS && g_notify_calls == 1u);

    /* Case 4: Exact 3-port fx_native_module_fault() sequence: latch + request_stop(1u) BEFORE poll!
     * notify(PANIC) succeeds (notified=2) while fx_platform_stop(1u) returns FX_BUSY:
     * fx_resident_poll() MUST record FX_TIMEOUT (never FX_OK!), return FX_BUSY, and retry teardown WITHOUT re-notifying! */
    make_pkg(3u, &dm);
    platform.module_identity[0] = 3u;
    g_mode = 3;
    g_notify_calls = 0u;
    g_notify_rc = FX_OK;
    g_stop_hook_calls = 0u;
    g_stop_hook_rc = FX_BUSY;
    FxResident *r3 = NULL;
    assert(fx_resident_start(&r3, &platform, &dm, 3u, 1u, &io, host) == FX_OK);
    assert(fx_owner_latch_fault(fx_resident_owner(r3), FX_TIMEOUT) == 1);
    fx_resident_request_stop(r3, 1u);
    assert(fx_resident_poll(r3) == FX_BUSY);
    assert(fx_resident_phase(r3) == FX_RESIDENT_FAULT && fx_resident_error(r3) == FX_TIMEOUT);
    assert(g_notify_calls == 1u && g_stop_hook_calls == 1u);
    /* Still BUSY on subsequent poll — must NOT short-circuit via notified >= stop! */
    assert(fx_resident_poll(r3) == FX_BUSY);
    assert(g_notify_calls == 1u && g_stop_hook_calls == 2u);
    g_stop_hook_rc = FX_OK;
    assert(fx_resident_poll(r3) == FX_TIMEOUT);
    assert(g_notify_calls == 1u && g_stop_hook_calls == 3u);
    /* Once torn down, fast path returns FX_TIMEOUT without re-invoking notify or stop. */
    assert(fx_resident_poll(r3) == FX_TIMEOUT);
    assert(g_notify_calls == 1u && g_stop_hook_calls == 3u);

    /* Case 5: Cleanly stopped resident (owner.phase == FX_OWNER_QUIESCED) receiving late bootstrap->fault()
     * MUST NOT overwrite FX_RESIDENT_STOPPED -> FX_RESIDENT_FAULT or wake/panic. */
    make_pkg(4u, &dm);
    platform.module_identity[0] = 4u;
    g_mode = 0;
    g_notify_calls = 0u;
    g_notify_rc = FX_OK;
    FxResident *r4 = NULL;
    assert(fx_resident_start(&r4, &platform, &dm, 4u, 1u, &io, host) == FX_OK);
    const FxNativeBootstrap *api4 = g_saved_api;
    assert(fx_platform_stop(fx_resident_owner(r4), 0u) == FX_OK);
    assert(atomic_load(&fx_resident_owner(r4)->phase) == FX_OWNER_QUIESCED);
    fx_resident_request_stop(r4, 0u);
    assert(fx_resident_poll(r4) == FX_OK && fx_resident_phase(r4) == FX_RESIDENT_STOPPED);
    before_sig = atomic_load(&g_ctrl_wait.signals);
    assert(api4->fault(api4->context, FX_IO, 99u) == FX_STATE);
    assert(api4->fault(api4->context, FX_IO, 99u) == FX_STATE);
    assert(fx_resident_phase(r4) == FX_RESIDENT_STOPPED && fx_resident_error(r4) == FX_OK);
    assert(atomic_load(&g_ctrl_wait.signals) == before_sig);
    assert(fx_resident_poll(r4) == FX_OK && g_notify_calls == 1u);

    /* Case 6: Normal stop where notify(SHUTDOWN) returns non-BUSY error (FX_IO) escalates to stop=2:
     * fx_resident_poll() MUST return FX_BUSY until panic teardown finishes (no rph0!=rph hack!). */
    make_pkg(5u, &dm);
    platform.module_identity[0] = 5u;
    g_mode = 0;
    g_notify_calls = 0u;
    g_notify_rc = FX_IO;
    FxResident *r5 = NULL;
    assert(fx_resident_start(&r5, &platform, &dm, 5u, 1u, &io, host) == FX_OK);
    fx_resident_request_stop(r5, 0u);
    assert(fx_resident_poll(r5) == FX_BUSY);
    assert(fx_resident_phase(r5) == FX_RESIDENT_FAULT && fx_resident_error(r5) == FX_IO);
    assert(g_notify_calls == 1u);
    g_notify_rc = FX_OK;
    assert(fx_resident_poll(r5) == FX_IO);
    assert(g_notify_calls == 2u);

    /* Case 7 (F-03): stop==1 error while owner is already FX_OWNER_QUIESCED escalates to
     * stop==2 (FX_BUSY on poll 1), delivers real notify(PANIC) + fx_service_fault() on poll 2,
     * and terminates cleanly with FX_IO without livelock or re-notification. */
    make_pkg(6u, &dm);
    platform.module_identity[0] = 6u;
    g_mode = 0;
    g_notify_calls = 0u;
    g_notify_rc = FX_IO;
    FxResident *r6 = NULL;
    assert(fx_resident_start(&r6, &platform, &dm, 6u, 1u, &io, host) == FX_OK);
    assert(fx_platform_stop(fx_resident_owner(r6), 0u) == FX_OK);
    fx_resident_request_stop(r6, 0u);
    assert(fx_resident_poll(r6) == FX_BUSY);
    assert(fx_resident_phase(r6) == FX_RESIDENT_FAULT && fx_resident_error(r6) == FX_IO);
    assert(atomic_load(&fx_resident_owner(r6)->phase) == FX_OWNER_QUIESCED && g_notify_calls == 1u);
    assert(fx_resident_poll(r6) == FX_IO && g_notify_calls == 2u);
    assert(fx_resident_poll(r6) == FX_IO && g_notify_calls == 2u);

    /* Case 8: Direct request_stop(1u) on RUNNING resident (without prior latch) must agree on Poll 1 and Poll 2. */
    make_pkg(7u, &dm);
    platform.module_identity[0] = 7u;
    g_mode = 0;
    g_notify_calls = 0u;
    g_notify_rc = FX_OK;
    FxResident *r7 = NULL;
    assert(fx_resident_start(&r7, &platform, &dm, 7u, 1u, &io, host) == FX_OK);
    fx_resident_request_stop(r7, 1u);
    assert(fx_resident_poll(r7) == FX_STATE);
    assert(fx_resident_phase(r7) == FX_RESIDENT_FAULT && fx_resident_error(r7) == FX_STATE);
    assert(fx_resident_poll(r7) == FX_STATE && g_notify_calls == 1u);

    /* Case 9: stop==2 where notify(PANIC) returns FX_IO while stop_res returns FX_BUSY:
     * MUST NOT re-send PANIC on retry and MUST return FX_IO once teardown completes. */
    make_pkg(8u, &dm);
    platform.module_identity[0] = 8u;
    g_mode = 3;
    g_notify_calls = 0u;
    g_notify_rc = FX_IO;
    g_stop_hook_calls = 0u;
    g_stop_hook_rc = FX_BUSY;
    FxResident *r8 = NULL;
    assert(fx_resident_start(&r8, &platform, &dm, 8u, 1u, &io, host) == FX_OK);
    fx_resident_request_stop(r8, 1u);
    assert(fx_resident_poll(r8) == FX_BUSY);
    assert(g_notify_calls == 1u && g_stop_hook_calls == 1u);
    g_stop_hook_rc = FX_OK;
    assert(fx_resident_poll(r8) == FX_IO);
    assert(g_notify_calls == 1u && g_stop_hook_calls == 2u);

    puts("RESIDENT_7F7_OK");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-7f7-res-', dir=TMP_ROOT) as td:
            srcs = [
                ROOT / 'src/resident.c', ROOT / 'src/worker_wait.c', ROOT / 'src/capacity.c',
                ROOT / 'src/platform.c', ROOT / 'src/platform_bindings.c', ROOT / 'src/platform_ui_events.c',
                ROOT / 'src/platform_ui_snapshot.c', ROOT / 'src/platform_ui_store.c', ROOT / 'src/binding_store.c', ROOT / 'src/services.c',
                ROOT / 'src/accounting.c', ROOT / 'src/native_call.c', ROOT / 'src/slot_pool.c',
                ROOT / 'src/module.c', ROOT / 'src/extensions.c', ROOT / 'src/extensions_providers.c', ROOT / 'src/extensions_streams.c', ROOT / 'src/stream.c',
                ROOT / 'src/module_bus.c', ROOT / 'src/sha256.c', ROOT / 'src/memory.c',
            ]
            r = _compile_run_wsl(Path(td), 'res7f7', srcs, harness, 'tsan')
            self.assertIn('RESIDENT_7F7_OK', r.stdout)

    def test_real_native_scene_global_active_isolation_and_image_cap(self) -> None:
        ensure_tsan_ready(self)
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        harness = r"""
#include "fenestra_native_scene.h"
#include "fenestra_native_ui.h"
#include "fenestra_hooks.h"
#include "fenestra_platform_native.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxHookRegistry g_hooks;
static uint32_t g_caps = FX_SCENE_CAP_PAGE | FX_SCENE_CAP_GLOBAL | FX_SCENE_CAP_IMAGE | FX_SCENE_CAP_ALPHA;
static int g_global_ready = 1;
static int g_page_ref_rc = FX_OK;
static uint8_t g_page_a[128], g_page_b[128];
static uint32_t g_cur_page_id = 10u;

static void *my_alloc(uint32_t bytes, uint32_t align) { (void)align; return calloc(1u, bytes ? bytes : 1u); }
static void my_free(void *p) { free(p); }

static FxSceneLayerRegistry g_scene_layers;
FxHookRegistry *fx_native_hooks(void) { return &g_hooks; }
uint32_t fx_hooks_owner_count(const FxHookRegistry *h, const FxPlatformOwner *o) { (void)h; (void)o; return 0u; }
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
FxResult fx_ui_page_slot(FxPlatformOwner *o, uint32_t ctrl, uint32_t *slot) {
    (void)o;
    if (ctrl == 10u) { *slot = 0u; return FX_OK; }
    if (ctrl == 11u) { *slot = 1u; return FX_OK; }
    return FX_ARGUMENT;
}
FxResult fx_ui_reference(FxPlatformOwner *o, int retain) {
    (void)o; (void)retain; return g_page_ref_rc;
}
FxResult fx_ui_poll_message(FxPlatformOwner *o, void *out, uint32_t cap, uint32_t *bytes) {
    (void)o; (void)out; (void)cap; if (bytes) *bytes = 0u; return FX_OK;
}
uint32_t fx_native_display_capabilities(void) { return g_caps; }
uint32_t fx_native_display_global_ready(void) { return (uint32_t)g_global_ready; }
uint32_t fx_native_display_is_current(const FxNativeDisplay *d) { return d && atomic_load(&d->attached); }
void *fx_native_display_current_page(uint32_t id) {
    if (id == 10u) return g_page_a;
    if (id == 11u) return g_page_b;
    return NULL;
}
void *fx_native_display_current_page_id(uint32_t *id_out) {
    if (id_out) *id_out = g_cur_page_id;
    return fx_native_display_current_page(g_cur_page_id);
}
static int g_attach_rc = FX_OK;
FxResult fx_native_display_attach(FxNativeDisplay *d, void *page, const FxDemoScene *s) {
    if (g_attach_rc != FX_OK) return (FxResult)g_attach_rc;
    d->page = page; d->scene = s; d->global_overlay = page ? 0u : 1u;
    atomic_store(&d->attached, 1u);
    return FX_OK;
}
FxResult fx_native_display_present(FxNativeDisplay *d, const FxDemoScene *s) {
    (void)d; (void)s; return FX_OK;
}
void fx_native_display_detach(FxNativeDisplay *d) { atomic_store(&d->attached, 0u); d->page = NULL; }
FxResult fx_native_display_sync_global_order(
    uint32_t (*collect)(void *, FxNativeDisplay **, uint32_t),
    void (*on_evict)(void *, FxNativeDisplay *),
    void *ctx) {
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
static FxResult do_submit(FxPlatformOwner *o, uint64_t *cookie, uint32_t page,
                          const FxSceneCommand *cmds, uint32_t count, const uint8_t *data, uint32_t dbytes) {
    FxServiceRequest q = {0};
    FxServiceReply a = {0};
    q.arg[2] = FX_SCENE_SUBMIT;
    if (dbytes) {
        FxSceneImageSubmission sub = {
            .base = {FX_SCENE_ABI, sizeof(sub), page, 320u, 240u, count, (uintptr_t)cmds},
            .data = (uintptr_t)data, .data_bytes = dbytes, .reserved = 0u,
        };
        q.bytes = sizeof(sub);
        memcpy(q.data, &sub, sizeof(sub));
    } else {
        FxSceneSubmission sub = {FX_SCENE_ABI, sizeof(sub), page, 320u, 240u, count, (uintptr_t)cmds};
        q.bytes = sizeof(sub);
        memcpy(q.data, &sub, sizeof(sub));
    }
    return fx_native_scene_resource(NULL, FX_RESOURCE_CALL, NULL, o, 1u, cookie, &q, &a);
}

int main(void) {
    FxNamedBinding binds[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)my_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)my_free},
    };
    FxPlatform platform = {.abi = 1u, .count = 2u, .model = "test", .firmware = "test", .bindings = binds};
    FxPlatformOwner owner = {.platform = &platform, .owner = 1u, .generation = 1u};
    FxNativeUi ui = {0};
    ui.owner = &owner;
    ui.page_base = 10u;
    atomic_store(&owner.native_ui, (uintptr_t)&ui);

    uint64_t c1 = 0u, c2 = 0u;
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_ATTACH, NULL, &owner, 1u, &c1, NULL, NULL) == FX_OK);
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_ATTACH, NULL, &owner, 1u, &c2, NULL, NULL) == FX_OK);
    FxNativeSceneBudget *budget = find_budget(&owner);
    assert(budget != NULL);

    FxSceneCommand clear_cmd[1] = {{FX_SCENE_CLEAR, 0u, 0u, 0u, FX_SCENE_CLEAR_TRANSPARENT, 0u}};
    /* 1. Global overlay MUST leave budget->active == NULL so a 2nd handle can submit per-page! */
    assert(do_submit(&owner, &c1, FX_SCENE_GLOBAL_PAGE, clear_cmd, 1u, NULL, 0u) == FX_OK);
    assert(atomic_load(&budget->active) == NULL);
    assert(do_submit(&owner, &c2, 10u, clear_cmd, 1u, NULL, 0u) == FX_OK);
    assert(atomic_load(&budget->active) == (FxNativeSceneState *)(uintptr_t)c2);

    /* 2. Active per-page handle switching to global while layer registry is FULL releases budget->active. */
    FxNativeSceneState dummy_layers[FX_SCENE_MAX_LAYERS] = {0};
    fx_native_scene_layers_reset();
    g_scene_layers.count = FX_SCENE_MAX_LAYERS;
    for (uint32_t i = 0u; i < FX_SCENE_MAX_LAYERS; ++i) g_scene_layers.layers[i] = &dummy_layers[i];
    assert(do_submit(&owner, &c2, FX_SCENE_GLOBAL_PAGE, clear_cmd, 1u, NULL, 0u) == FX_BUDGET);
    assert(atomic_load(&budget->active) == NULL);
    assert(atomic_load(&((FxNativeSceneState *)(uintptr_t)c2)->display.attached) == 0u);
    assert((atomic_load(&((FxNativeSceneState *)(uintptr_t)c2)->gate) & 1u) == 0u);
    fx_native_scene_layers_reset();

    /* 3. Active per-page handle switching to global SUCCEEDING also leaves budget->active == NULL. */
    assert(do_submit(&owner, &c2, 10u, clear_cmd, 1u, NULL, 0u) == FX_OK);
    assert(atomic_load(&budget->active) == (FxNativeSceneState *)(uintptr_t)c2);
    assert(do_submit(&owner, &c2, FX_SCENE_GLOBAL_PAGE, clear_cmd, 1u, NULL, 0u) == FX_OK);
    assert(atomic_load(&budget->active) == NULL);

    /* 4. Per-page A -> per-page B with real attach() failure releases budget->active. */
    uint64_t c3 = 0u;
    assert(fx_native_scene_resource(NULL, FX_RESOURCE_ATTACH, NULL, &owner, 1u, &c3, NULL, NULL) == FX_OK);
    assert(do_submit(&owner, &c3, 10u, clear_cmd, 1u, NULL, 0u) == FX_OK);
    assert(atomic_load(&budget->active) == (FxNativeSceneState *)(uintptr_t)c3);
    g_attach_rc = FX_BUDGET;
    assert(do_submit(&owner, &c3, 11u, clear_cmd, 1u, NULL, 0u) == FX_BUDGET);
    assert(atomic_load(&budget->active) == NULL);
    g_attach_rc = FX_OK;

    /* 4b. Unattached handle that still owns budget->active switching to GLOBAL releases budget->active. */
    atomic_store(&budget->active, (FxNativeSceneState *)(uintptr_t)c3);
    atomic_store(&((FxNativeSceneState *)(uintptr_t)c3)->display.attached, 0u);
    assert(do_submit(&owner, &c3, FX_SCENE_GLOBAL_PAGE, clear_cmd, 1u, NULL, 0u) == FX_OK);
    assert(atomic_load(&budget->active) == NULL);

    /* 5. CAP_IMAGE==0 (both TEXT_UTF8==0 and TEXT_UTF8==1) rejects FX_SCENE_IMAGE, clears store.ready,
     *    and still allows FX_SCENE_TEXT_UTF8 portable OpenVG fallback. */
    uint8_t img_data[64] = {0};
    FxSceneImage img = {.format = FX_SCENE_RGBA8, .width = 1u, .height = 1u, .stride = 4u, .pixels = 32u, .reserved = 0u};
    memcpy(img_data, &img, sizeof(img));
    FxSceneCommand img_cmds[2] = {clear_cmd[0], {FX_SCENE_IMAGE, 0u, 0u, 1u, 1u, 0u}};
    uint8_t txt_data[64] = {0};
    FxSceneText td = {.text_offset = 32u, .text_bytes = 2u, .font_px = 14u, .color_rgb = 0xffffffu};
    memcpy(txt_data, &td, sizeof(td));
    memcpy(txt_data + 32u, "ok", 2u);
    FxSceneCommand txt_cmds[2] = {clear_cmd[0], {FX_SCENE_TEXT_UTF8, 0u, 0u, 40u, 20u, 0u}};
    const uint32_t cap_modes[2] = {
        FX_SCENE_CAP_PAGE | FX_SCENE_CAP_GLOBAL | FX_SCENE_CAP_ALPHA | FX_SCENE_CAP_TEXT_UTF8,
        FX_SCENE_CAP_PAGE | FX_SCENE_CAP_GLOBAL | FX_SCENE_CAP_ALPHA,
    };
    for (uint32_t m = 0u; m < 2u; ++m) {
        g_caps = cap_modes[m];
        assert(do_submit(&owner, &c1, FX_SCENE_GLOBAL_PAGE, img_cmds, 2u, img_data, sizeof(img_data)) == FX_CAPABILITY);
        assert(((FxNativeSceneState *)(uintptr_t)c1)->store.ready == 0u);
        assert(do_submit(&owner, &c1, FX_SCENE_GLOBAL_PAGE, txt_cmds, 2u, txt_data, sizeof(txt_data)) == FX_OK);
    }

    puts("SCENE_7F7_OK");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix='fenestra-7f7-scene-', dir=TMP_ROOT) as td:
            srcs = [ROOT / 'src/native_scene.c', ROOT / 'src/scene.c', ROOT / 'src/memory.c']
            r = _compile_run_wsl(Path(td), 'scene7f7', srcs, harness, 'asan')
            self.assertIn('SCENE_7F7_OK', r.stdout)


if __name__ == '__main__':
    unittest.main()
