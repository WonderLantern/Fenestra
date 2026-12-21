"""M1 differential model test: resident lifecycle, shared step wake/sleep, and scene cleanup.

Directly links real production src/resident.c, src/platform.c, src/native_resources.c,
src/native_scene.c, src/worker_wait.c, src/extensions.c, etc., under ASan/UBSan and
multi-threaded TSan (>= 3 real pthread_create threads), plus 6 real-source positive-control
mutants verifying the harness catches A1, A2, B1, H-01, and R3-H01 regressions.
"""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from _native_runner import (
    default_tmp_root,
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tsan_exec_prefix,
)

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = default_tmp_root()

M1_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_memory.h"
#include "fenestra_native_sdk.h"
#include "fenestra_worker_wait.h"
#include "fenestra_resident.h"
#include "fenestra_native_scene.h"
#include "fenestra_hooks.h"
#include "fenestra_native_ui.h"
#include "fenestra_resources.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxHookRegistry g_hooks;
FxHookRegistry *fx_native_hooks(void) { return &g_hooks; }
static int g_disp_global_ready = 1;
static int g_disp_current = 1;
static uint32_t g_disp_caps = FX_SCENE_CAP_GLOBAL | FX_SCENE_CAP_IMAGE;
uint32_t fx_native_display_capabilities(void) { return g_disp_caps; }
uint32_t fx_native_display_global_ready(void) { return (uint32_t)g_disp_global_ready; }
void *fx_native_display_current_page(uint32_t page) { (void)page; return (void *)(uintptr_t)0x1000u; }
void *fx_native_display_current_page_id(uint32_t *out) { if (out) *out = 1u; return (void *)(uintptr_t)0x1000u; }
uint32_t fx_native_display_is_current(const FxNativeDisplay *d) { (void)d; return (uint32_t)g_disp_current; }
FxResult fx_native_display_attach(FxNativeDisplay *d, void *page, const FxScene *s) {
    d->page = page; d->scene = s;
    atomic_store_explicit(&d->attached, 1u, memory_order_release);
    return FX_OK;
}
void fx_native_display_detach(FxNativeDisplay *d) {
    atomic_store_explicit(&d->attached, 0u, memory_order_release);
    d->page = NULL;
}
FxResult fx_native_display_present(FxNativeDisplay *d, const FxScene *s) { (void)d; (void)s; return FX_OK; }
FxResult fx_native_display_sync_global_order(
    uint32_t (*collect)(void *, FxNativeDisplay **, uint32_t),
    void (*evict)(void *, FxNativeDisplay *),
    void *ctx) { (void)collect; (void)evict; (void)ctx; return FX_OK; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)fx_owner_latch_fault(o, e); }
FxNativeMappingRegistry *fx_native_mappings(void) { return NULL; }
FxResult fx_native_mmu_geometry(FxNativeMmuGeometry *g) { (void)g; return FX_CAPABILITY; }
FxResult fx_native_mmu_collect_roots_locked(const FxNativeMmuContext *src, uint64_t out[FX_NOR_CPU_MAX_ROOTS], uint32_t *count) {
    (void)src; (void)out; if (count) *count = 0u; return FX_OK;
}
FxResult fx_native_module_bus(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                              uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)op; (void)b; (void)o; (void)tok; (void)cookie; (void)q; (void)a; return FX_CAPABILITY;
}
FxResult fx_machine_resource(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                             uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)op; (void)b; (void)o; (void)tok; (void)cookie; (void)q; (void)a; return FX_CAPABILITY;
}
FxResult fx_hook_resource(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                          uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)op; (void)b; (void)o; (void)tok; (void)cookie; (void)q; (void)a; return FX_CAPABILITY;
}

static FxExtensionDomain *g_domain = NULL;
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return g_domain; }

static _Atomic uint32_t g_ev_bits = 0u;
static _Atomic uint64_t g_fake_now_ms = 1000u;
static int32_t ev_create(const uint32_t *cfg) { (void)cfg; return 1; }
static int32_t ev_set(int32_t id, uint32_t bits) { (void)id; atomic_fetch_or(&g_ev_bits, bits); return 0; }
static int32_t ev_clear(int32_t id, uint32_t mask) { (void)id; atomic_fetch_and(&g_ev_bits, mask); return 0; }
static int32_t ev_wait(int32_t id, uint32_t pat, uint32_t mode, uint32_t *out, int32_t timeout) {
    (void)id; (void)mode;
    uint32_t b = atomic_load(&g_ev_bits);
    if (b & pat) { if (out) *out = b & pat; return 0; }
    if (out) *out = 0u;
    atomic_fetch_add(&g_fake_now_ms, (timeout > 0) ? (uint64_t)timeout : 1u);
    return -50;
}
static int32_t ev_is_irq(void) { return 0; }

static void *alloc_cb(void *ctx, uint32_t n) { (void)ctx; return malloc(n ? n : 1u); }
static void free_cb(void *ctx, void *p) { (void)ctx; free(p); }
static void *rtos_alloc_cb(uint32_t n, uint32_t align) { (void)align; return malloc(n ? n : 1u); }
static void rtos_free_cb(void *p) { free(p); }
static FxResult protect_cb(void *ctx, FxPlatformOwner *o, uint8_t *p, uint32_t n, uint32_t f) {
    (void)ctx; (void)o; (void)p; (void)n; (void)f; return FX_OK;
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
    strcpy(d->id, "m1_mod"); strcpy(d->file, "m1_mod.wlm");
    d->enabled = 1u; d->entry_abi = FX_MODULE_ENTRY_NATIVE;
    d->bytes = sizeof(g_pkg); d->image_bytes = 8192u;
    fx_sha256(g_pkg, sizeof(g_pkg), d->digest);
}
static FxResult read_cb(void *ctx, const char *name, uint8_t *out, uint32_t cap, uint32_t *bytes) {
    (void)ctx; (void)name;
    if (cap <= sizeof(g_pkg)) return FX_BOUNDS;
    memcpy(out, g_pkg, sizeof(g_pkg)); *bytes = sizeof(g_pkg); return FX_OK;
}

static FxWorkerWait g_wait;
static FxPlatformOwner *g_entered_owner = NULL;
static void resident_wake(void *ctx) { fx_worker_wait_signal(ctx); }
static FxResult prepare_owner(void *ctx, FxPlatformOwner *owner) {
    FxWorkerWait *w = ctx;
    g_entered_owner = owner;
    if (w && w->initialized) {
        owner->wake_context = w;
        atomic_store_explicit(&owner->wake_callback, (uintptr_t)resident_wake, memory_order_release);
    }
    return FX_OK;
}

static FxResult tick_hook_res(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                              uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)b; (void)o; (void)tok; (void)q; (void)a;
    if (op == FX_RESOURCE_ATTACH) { *cookie = 1u; return FX_OK; }
    if (op == FX_RESOURCE_DETACH || op == FX_RESOURCE_PANIC) { *cookie = 0u; return FX_OK; }
    return FX_OK;
}
static _Atomic int g_dev_stop_rc = FX_OK;
static FxResult dev_res(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                        uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)ctx; (void)b; (void)o; (void)tok; (void)q; (void)a;
    if (op == FX_RESOURCE_ATTACH) { *cookie = 1u; return FX_OK; }
    if (op == FX_RESOURCE_PANIC || op == FX_RESOURCE_DETACH) {
        int rc = atomic_load(&g_dev_stop_rc);
        if (rc == FX_BUSY) return FX_BUSY;
        *cookie = 0u;
        return (FxResult)rc;
    }
    return FX_OK;
}
static FxResult dispatch_res(void *ctx, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                             uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    if (!b || !b->address) return FX_CAPABILITY;
    FxResult (*fn)(void *, uint32_t, const FxNamedBinding *, FxPlatformOwner *, uint64_t, uint64_t *,
                   const FxServiceRequest *, FxServiceReply *) =
        (FxResult (*)(void *, uint32_t, const FxNamedBinding *, FxPlatformOwner *, uint64_t, uint64_t *,
                      const FxServiceRequest *, FxServiceReply *))b->address;
    return fn(ctx, op, b, o, tok, cookie, q, a);
}

static int g_entry_mode = 0;
static _Atomic int g_notify_rc = FX_OK;
static _Atomic uint32_t g_notify_calls = 0u;
static const FxNativeBootstrap *g_saved_api = NULL;
static FxResult notify_cb(void *ctx, uint32_t ev) {
    (void)ctx; (void)ev;
    atomic_fetch_add(&g_notify_calls, 1u);
    return (FxResult)atomic_load(&g_notify_rc);
}
static int entry_cb(void *ctx, uintptr_t addr, const FxNativeBootstrap *api, FxNativeExports *out) {
    (void)ctx; (void)addr;
    g_saved_api = api;
    out->purpose = FX_MODULE_SERVICE;
    out->notify = notify_cb;
    if (g_entry_mode == 1) {
        FxServiceRequest q = {0}; FxServiceReply a = {0};
        q.sequence = 1u; q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN; q.bytes = 64u;
        memcpy(q.data, "core.tick", 9u);
        assert(api->request(api->context, &q, &a) == FX_OK);
    } else if (g_entry_mode == 2) {
        FxServiceRequest q = {0}; FxServiceReply a = {0};
        q.sequence = 1u; q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN; q.bytes = 64u;
        memcpy(q.data, "test.dev", 8u);
        assert(api->request(api->context, &q, &a) == FX_OK);
    } else if (g_entry_mode == 3) {
        assert(fx_platform_stop(g_entered_owner, 0u) == FX_OK);
        return -7;
    } else if (g_entry_mode == 4) {
        FxServiceRequest q = {0}; FxServiceReply a = {0};
        q.sequence = 1u; q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN; q.bytes = 64u;
        memcpy(q.data, "camera.display.scenes", 21u);
        assert(api->request(api->context, &q, &a) == FX_OK);
        uint64_t scene_tok = a.value[0];
        FxSceneCommand cmds[2] = {0};
        cmds[0].kind = FX_SCENE_CLEAR; cmds[0].rgb = 0u;
        cmds[1].kind = FX_SCENE_RECT; cmds[1].x = 0; cmds[1].y = 0; cmds[1].glyph = 16u; cmds[1].scale = 16u; cmds[1].rgb = 0xffffffu;
        uint8_t *mod_rw = (uint8_t *)(addr + 4096u + 64u);
        memcpy(mod_rw, cmds, sizeof(cmds));
        FxSceneSubmission sub = {0};
        sub.abi = FX_SCENE_ABI; sub.bytes = sizeof(sub); sub.page = FX_SCENE_GLOBAL_PAGE;
        sub.width = 64u; sub.height = 64u; sub.count = 2u; sub.commands = (uintptr_t)mod_rw;
        memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
        q.sequence = 2u; q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_CALL;
        q.arg[1] = scene_tok; q.arg[2] = FX_SCENE_SUBMIT; q.bytes = sizeof(sub);
        memcpy(q.data, &sub, sizeof(sub));
        assert(api->request(api->context, &q, &a) == FX_OK);
    } else if (g_entry_mode == 5) {
        atomic_store_explicit(&g_entered_owner->phase, FX_OWNER_FAULT, memory_order_release);
        atomic_store_explicit(&g_entered_owner->first_error, 0u, memory_order_release);
    }
    return 0;
}

static FxNamedBinding g_bindings[11];
static FxPlatform g_platform;
static FxResidentHost g_host;
static FxModuleDirectory g_io = {.read = read_cb};

static void setup_platform_full(uint8_t id) {
    memset(g_bindings, 0, sizeof(g_bindings));
    g_bindings[0] = (FxNamedBinding){.name = "core.tick", .kind = FX_BIND_HOOK, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)tick_hook_res};
    g_bindings[1] = (FxNamedBinding){.name = "test.dev", .kind = FX_BIND_DEVICE, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)dev_res};
    g_bindings[2] = (FxNamedBinding){.name = "camera.display.scenes", .kind = FX_BIND_DEVICE, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)fx_native_scene_resource};
    g_bindings[3] = (FxNamedBinding){.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rtos_alloc_cb};
    g_bindings[4] = (FxNamedBinding){.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rtos_free_cb};
    g_bindings[5] = (FxNamedBinding){.name = "rtos.event.create", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_create};
    g_bindings[6] = (FxNamedBinding){.name = "rtos.event.set", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_set};
    g_bindings[7] = (FxNamedBinding){.name = "rtos.event.set-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_set};
    g_bindings[8] = (FxNamedBinding){.name = "rtos.event.clear-keep", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_clear};
    g_bindings[9] = (FxNamedBinding){.name = "rtos.event.wait", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_wait};
    g_bindings[10] = (FxNamedBinding){.name = "rtos.context.is-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_is_irq};
    memset(&g_platform, 0, sizeof(g_platform));
    g_platform.abi = 1u; g_platform.count = 11u; g_platform.model = "ZR m1"; g_platform.firmware = "test";
    g_platform.bindings = g_bindings; g_platform.io.resource = dispatch_res; g_platform.module_identity[0] = id;
    g_host = (FxResidentHost){
        .memory = {0, alloc_cb, free_cb}, .source_memory = {0, alloc_cb, free_cb},
        .context = &g_wait, .prepare_owner = prepare_owner, .protect = protect_cb, .enter = entry_cb,
    };
}
static void reset_wait(void) {
    memset(&g_wait, 0, sizeof(g_wait));
    atomic_store(&g_ev_bits, 0u);
    assert(fx_worker_wait_init(&g_wait, &g_platform, 33u) == FX_OK);
}

static void on_fault_noop(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }

static FxResident *g_mt_res = NULL;
static _Atomic uint32_t g_mt_go = 0u, g_t1_steps = 0u, g_t2_steps = 0u, g_t3_steps = 0u;
static void *mt_ctrl(void *arg) {
    (void)arg;
    while (!atomic_load(&g_mt_go)) {}
    uint64_t now = 2000u;
    for (int i = 0; i < 100; ++i) {
        uint64_t t = fx_worker_wait_ticket(&g_wait);
        int y = fx_resident_step(g_mt_res, now, 33u, 0, fx_platform_pulse, fx_native_scene_poll, on_fault_noop);
        if (!y) {
            uint32_t exp = 0u;
            assert(fx_worker_wait_step(&g_wait, t, 1u, &exp) == FX_OK);
        }
        atomic_fetch_add(&g_t1_steps, 1u);
        now += 10u;
    }
    return NULL;
}
static void *mt_fault(void *arg) {
    (void)arg;
    while (!atomic_load(&g_mt_go)) {}
    for (int i = 0; i < 100; ++i) {
        if (i == 25 && g_saved_api) (void)g_saved_api->fault(g_saved_api->context, FX_IO, 0xbeefu);
        if (i == 50) fx_resident_request_stop(g_mt_res, 1u);
        uint64_t d = fx_resident_detail(g_mt_res);
        assert(d == 0u || d == 0xbeefu);
        FxResult e = fx_resident_error(g_mt_res);
        assert(e == FX_OK || e == FX_IO || e == FX_TIMEOUT || e == FX_STATE);
        atomic_fetch_add(&g_t2_steps, 1u);
    }
    return NULL;
}
static void *mt_obs(void *arg) {
    (void)arg;
    while (!atomic_load(&g_mt_go)) {}
    for (int i = 0; i < 100; ++i) {
        if (i == 25) (void)fx_owner_latch_fault(fx_resident_owner(g_mt_res), FX_TIMEOUT);
        uint64_t d = fx_resident_detail(g_mt_res);
        assert(d == 0u || d == 0xbeefu);
        uint32_t ph = fx_resident_phase(g_mt_res);
        assert(ph >= FX_RESIDENT_RUNNING && ph <= FX_RESIDENT_FAULT);
        atomic_fetch_add(&g_t3_steps, 1u);
    }
    return NULL;
}

int main(void) {
    g_domain = fx_extensions_create((FxIndexMemory){0, alloc_cb, free_cb}, 256u * 1024u);
    assert(g_domain != NULL);

    /* A1: shared fx_resident_step() throttles core.tick and never self-wakes into zero-sleep livelock */
    setup_platform_full(1u);
    reset_wait();
    g_entry_mode = 1;
    FxDiscoveredModule dm; make_pkg(1u, &dm);
    FxResident *r = NULL;
    assert(fx_resident_start(&r, &g_platform, &dm, 1u, 1u, &g_io, g_host) == FX_OK);
    uint32_t sig0 = atomic_load(&g_wait.signals);
    uint64_t sleep0 = atomic_load(&g_wait.sleeps);
    uint32_t yield_count = 0u, zero_run = 0u, max_zero_run = 0u;
    uint64_t now = 1000u;
    for (int i = 0; i < 80; ++i) {
        uint64_t t = fx_worker_wait_ticket(&g_wait);
        int y = fx_resident_step(r, now, 33u, 0, fx_platform_pulse, fx_native_scene_poll, on_fault_noop);
        if (y) {
            ++yield_count;
            zero_run = 0u;
            now += 1u;
        } else {
            uint64_t sb = atomic_load(&g_wait.sleeps);
            uint32_t exp = 0u;
            assert(fx_worker_wait_step(&g_wait, t, 10u, &exp) == FX_OK);
            if (atomic_load(&g_wait.sleeps) == sb) {
                ++zero_run;
                if (zero_run > max_zero_run) max_zero_run = zero_run;
            } else {
                zero_run = 0u;
            }
            now += 1u;
        }
    }
    /* Across 80 ms at period_ms=33, pulse fires at t=1000,1033,1066 (<=3 times, never 80). */
    assert(yield_count >= 2u && yield_count <= 3u);
    assert((atomic_load(&g_wait.signals) - sig0) <= yield_count);
    assert(atomic_load(&g_wait.sleeps) - sleep0 >= 77u);
    assert(max_zero_run == 0u);

    /* A1: fx_platform_stop(0) FX_BUSY retry must not re-signal wake */
    atomic_store(&g_dev_stop_rc, FX_BUSY);
    reset_wait();
    g_entry_mode = 2;
    make_pkg(2u, &dm); g_platform.module_identity[0] = 2u;
    FxResident *r2 = NULL;
    assert(fx_resident_start(&r2, &g_platform, &dm, 2u, 1u, &g_io, g_host) == FX_OK);
    uint32_t bs0 = atomic_load(&g_wait.signals);
    assert(fx_platform_stop(fx_resident_owner(r2), 0u) == FX_BUSY);
    uint32_t bs1 = atomic_load(&g_wait.signals);
    assert(fx_platform_stop(fx_resident_owner(r2), 0u) == FX_BUSY);
    uint32_t bs2 = atomic_load(&g_wait.signals);
    assert(bs1 == bs0 + 1u);
    assert(bs2 == bs1);
    atomic_store(&g_dev_stop_rc, FX_OK);
    assert(fx_platform_stop(fx_resident_owner(r2), 0u) == FX_OK);

    /* A2-(7): owner==QUIESCED + request_stop(1) -> FAULT always has nonzero error */
    g_entry_mode = 2;
    make_pkg(3u, &dm); g_platform.module_identity[0] = 3u;
    FxResident *r3 = NULL;
    assert(fx_resident_start(&r3, &g_platform, &dm, 3u, 1u, &g_io, g_host) == FX_OK);
    assert(fx_platform_stop(fx_resident_owner(r3), 0u) == FX_OK);
    fx_resident_request_stop(r3, 1u);
    FxResult p3_1 = fx_resident_poll(r3);
    FxResult p3_2 = fx_resident_poll(r3);
    assert(fx_resident_phase(r3) == FX_RESIDENT_FAULT);
    assert(fx_resident_error(r3) != FX_OK);
    assert(p3_1 == p3_2 && p3_2 == fx_resident_error(r3));

    /* A2-(4): fail_start() on QUIESCED owner returns exact fx_resident_error() */
    g_entry_mode = 3;
    make_pkg(4u, &dm); g_platform.module_identity[0] = 4u;
    FxResident *r4 = NULL;
    FxResult sr4 = fx_resident_start(&r4, &g_platform, &dm, 4u, 1u, &g_io, g_host);
    assert(sr4 != FX_OK && sr4 == fx_resident_error(r4));
    assert(fx_resident_phase(r4) == FX_RESIDENT_FAULT);

    /* A2-(8): fx_owner_latch_fault() must not poison empty first_error on latched==2 */
    g_entry_mode = 5;
    make_pkg(5u, &dm); g_platform.module_identity[0] = 5u;
    FxResident *r5 = NULL;
    FxResult sr5 = fx_resident_start(&r5, &g_platform, &dm, 5u, 1u, &g_io, g_host);
    assert(sr5 == fx_resident_error(r5) && sr5 == FX_STATE);
    assert(atomic_load(&fx_resident_owner(r5)->first_error) == 0u);
    FxPlatformOwner ow = {0};
    atomic_store(&ow.phase, FX_OWNER_FAULT);
    atomic_store(&ow.first_error, 0u);
    assert(fx_owner_latch_fault(&ow, FX_STATE) == 2);
    assert(atomic_load(&ow.first_error) == 0u);

    /* A2-(3): stop==2 + dev FX_IO -> consistent Poll 1 == Poll 2 == resident_error != FX_OK */
    g_entry_mode = 2;
    make_pkg(6u, &dm); g_platform.module_identity[0] = 6u;
    atomic_store(&g_dev_stop_rc, FX_IO);
    atomic_store(&g_notify_calls, 0u);
    FxResident *r6 = NULL;
    assert(fx_resident_start(&r6, &g_platform, &dm, 6u, 1u, &g_io, g_host) == FX_OK);
    fx_resident_request_stop(r6, 1u);
    FxResult p6_1 = fx_resident_poll(r6);
    FxResult p6_2 = fx_resident_poll(r6);
    assert(p6_1 != FX_OK && p6_1 == p6_2 && p6_2 == fx_resident_error(r6));
    assert(atomic_load(&g_notify_calls) == 1u);
    atomic_store(&g_dev_stop_rc, FX_OK);

    /* A2-(3) quiesced variant + F-03: owner==QUIESCED + stop==1 + notify==FX_IO must
     * escalate to stop==2 (FX_BUSY on poll 1), deliver real notify(PANIC) on poll 2,
     * and return exact preserved FX_IO on poll 2 and 3. */
    g_entry_mode = 0;
    make_pkg(9u, &dm); g_platform.module_identity[0] = 9u;
    atomic_store(&g_notify_rc, FX_IO);
    atomic_store(&g_notify_calls, 0u);
    FxResident *r6q = NULL;
    assert(fx_resident_start(&r6q, &g_platform, &dm, 9u, 1u, &g_io, g_host) == FX_OK);
    assert(fx_platform_stop(fx_resident_owner(r6q), 0u) == FX_OK);
    fx_resident_request_stop(r6q, 0u);
    assert(fx_resident_poll(r6q) == FX_BUSY);
    assert(fx_resident_phase(r6q) == FX_RESIDENT_FAULT && fx_resident_error(r6q) == FX_IO);
    assert(atomic_load(&g_notify_calls) == 1u);
    assert(fx_resident_poll(r6q) == FX_IO);
    assert(atomic_load(&g_notify_calls) == 2u);
    assert(fx_resident_poll(r6q) == FX_IO && fx_resident_error(r6q) == FX_IO);
    assert(atomic_load(&g_notify_calls) == 2u);
    atomic_store(&g_notify_rc, FX_OK);

    /* F-05: owner.phase==FX_OWNER_FAULT with first_error==0 transiently must NOT poison r->error with FX_STATE. */
    make_pkg(10u, &dm); g_platform.module_identity[0] = 10u;
    FxResident *r_f05 = NULL;
    assert(fx_resident_start(&r_f05, &g_platform, &dm, 10u, 1u, &g_io, g_host) == FX_OK);
    atomic_store_explicit(&fx_resident_owner(r_f05)->phase, FX_OWNER_FAULT, memory_order_release);
    assert(fx_resident_poll(r_f05) == FX_OK && fx_resident_error(r_f05) == FX_OK);
    atomic_store_explicit(&fx_resident_owner(r_f05)->first_error, (uint32_t)FX_IO, memory_order_release);
    assert(fx_resident_poll(r_f05) == FX_IO && fx_resident_error(r_f05) == FX_IO);

    /* H-01: simulate preemption right between state=FAULT CAS and stop=2 edge update.
     * Even when stop==1, notified==1, torn_down==1, FAULT must require stop level 2:
     * escalate stop to 2, deliver real notify(PANIC), and only then settle FX_IO
     * (fx_resident_step returns 0 once synchronously settled; poll returns FX_BUSY if busy). */
    make_pkg(11u, &dm); g_platform.module_identity[0] = 11u;
    atomic_store(&g_notify_rc, FX_OK);
    atomic_store(&g_notify_calls, 0u);
    FxResident *r_h01 = NULL;
    assert(fx_resident_start(&r_h01, &g_platform, &dm, 11u, 1u, &g_io, g_host) == FX_OK);
    fx_resident_request_stop(r_h01, 0u);
    assert(fx_resident_poll(r_h01) == FX_OK && atomic_load(&g_notify_calls) == 1u);
    /* Inject state=(FX_RESIDENT_FAULT, FX_IO) with stop==1, notified==1, torn_down==1
     * (exact window where thread B won state CAS before raising stop=2). */
    struct H01Hack {
        FxPlatformOwner owner; FxServiceOwner service; FxNativeBootstrap bootstrap;
        FxNativeExports exports; FxResidentHost host; FxModule module;
        FxDiscoveredModule entry; void *allocation; uint8_t *image;
        _Atomic uint64_t state; _Atomic uint32_t stop, request_lock, poll_lock;
        _Atomic uint64_t detail; _Atomic uint32_t detail_ready, notified, torn_down;
    };
    struct H01Hack *hh = (struct H01Hack *)r_h01;
    atomic_store_explicit(&hh->notified, 1u, memory_order_release);
    atomic_store_explicit(&hh->torn_down, 1u, memory_order_release);
    atomic_store_explicit(&hh->stop, 1u, memory_order_release);
    atomic_store_explicit(&hh->detail, 555u, memory_order_release);
    atomic_store_explicit(&hh->detail_ready, 1u, memory_order_release);
    atomic_store_explicit(&hh->state, ((uint64_t)(uint32_t)FX_IO << 32) | (uint64_t)FX_RESIDENT_FAULT, memory_order_release);
    assert(fx_resident_detail(r_h01) == 555u);
    assert(fx_resident_step(r_h01, 2000u, 33u, 1, fx_platform_pulse, fx_native_scene_poll, on_fault_noop) == 0);
    assert(atomic_load(&g_notify_calls) == 2u);
    assert(atomic_load(&hh->stop) == 2u && atomic_load(&hh->notified) == 2u && atomic_load(&hh->torn_down) == 2u);
    assert(fx_resident_poll(r_h01) == FX_IO && atomic_load(&g_notify_calls) == 2u);

    /* R3-H01 Case A: state=(FAULT, FX_IO) with stop==0, notified==0, torn_down==0 on QUIESCED owner.
     * fx_resident_poll() must NOT short-circuit on !stop; it must escalate stop->2, notify(PANIC), and settle FX_IO. */
    g_entry_mode = 0;
    make_pkg(12u, &dm); g_platform.module_identity[0] = 12u;
    atomic_store(&g_notify_rc, FX_OK);
    atomic_store(&g_notify_calls, 0u);
    FxResident *r_r3a = NULL;
    assert(fx_resident_start(&r_r3a, &g_platform, &dm, 12u, 1u, &g_io, g_host) == FX_OK);
    assert(fx_platform_stop(fx_resident_owner(r_r3a), 0u) == FX_OK);
    struct H01Hack *ha = (struct H01Hack *)r_r3a;
    atomic_store_explicit(&ha->notified, 0u, memory_order_release);
    atomic_store_explicit(&ha->torn_down, 0u, memory_order_release);
    atomic_store_explicit(&ha->stop, 0u, memory_order_release);
    atomic_store_explicit(&ha->detail, 777u, memory_order_release);
    atomic_store_explicit(&ha->detail_ready, 1u, memory_order_release);
    atomic_store_explicit(&ha->state, ((uint64_t)(uint32_t)FX_IO << 32) | (uint64_t)FX_RESIDENT_FAULT, memory_order_release);
    assert(fx_resident_poll(r_r3a) == FX_IO);
    assert(atomic_load(&g_notify_calls) == 1u);
    assert(atomic_load(&ha->stop) == 2u && atomic_load(&ha->notified) == 2u && atomic_load(&ha->torn_down) == 2u);
    assert(fx_resident_detail(r_r3a) == 777u);
    assert(fx_resident_poll(r_r3a) == FX_IO && atomic_load(&g_notify_calls) == 1u);

    /* R3-H01 Case B: state=(FAULT, FX_IO) with stop==0 on owner.phase==FX_OWNER_FAULT, first_error==0. */
    g_entry_mode = 2;
    make_pkg(13u, &dm); g_platform.module_identity[0] = 13u;
    atomic_store(&g_dev_stop_rc, FX_OK);
    atomic_store(&g_notify_calls, 0u);
    FxResident *r_r3b = NULL;
    assert(fx_resident_start(&r_r3b, &g_platform, &dm, 13u, 1u, &g_io, g_host) == FX_OK);
    atomic_store_explicit(&fx_resident_owner(r_r3b)->phase, FX_OWNER_FAULT, memory_order_release);
    atomic_store_explicit(&fx_resident_owner(r_r3b)->first_error, 0u, memory_order_release);
    struct H01Hack *hb = (struct H01Hack *)r_r3b;
    atomic_store_explicit(&hb->notified, 0u, memory_order_release);
    atomic_store_explicit(&hb->torn_down, 0u, memory_order_release);
    atomic_store_explicit(&hb->stop, 0u, memory_order_release);
    atomic_store_explicit(&hb->detail, 888u, memory_order_release);
    atomic_store_explicit(&hb->detail_ready, 1u, memory_order_release);
    atomic_store_explicit(&hb->state, ((uint64_t)(uint32_t)FX_IO << 32) | (uint64_t)FX_RESIDENT_FAULT, memory_order_release);
    assert(fx_resident_poll(r_r3b) == FX_IO);
    assert(atomic_load(&g_notify_calls) == 1u);
    assert(atomic_load(&hb->stop) == 2u && atomic_load(&hb->notified) == 2u && atomic_load(&hb->torn_down) == 2u);
    assert(fx_resident_detail(r_r3b) == 888u);
    assert(fx_resident_poll(r_r3b) == FX_IO && atomic_load(&g_notify_calls) == 1u);

    /* R3-H01 Case C: stop==0 + busy device teardown must return FX_BUSY until teardown finishes. */
    g_entry_mode = 2;
    make_pkg(14u, &dm); g_platform.module_identity[0] = 14u;
    atomic_store(&g_dev_stop_rc, FX_BUSY);
    atomic_store(&g_notify_calls, 0u);
    FxResident *r_r3c = NULL;
    assert(fx_resident_start(&r_r3c, &g_platform, &dm, 14u, 1u, &g_io, g_host) == FX_OK);
    struct H01Hack *hc = (struct H01Hack *)r_r3c;
    atomic_store_explicit(&hc->notified, 0u, memory_order_release);
    atomic_store_explicit(&hc->torn_down, 0u, memory_order_release);
    atomic_store_explicit(&hc->stop, 0u, memory_order_release);
    atomic_store_explicit(&hc->state, ((uint64_t)(uint32_t)FX_IO << 32) | (uint64_t)FX_RESIDENT_FAULT, memory_order_release);
    assert(fx_resident_poll(r_r3c) == FX_BUSY);
    assert(atomic_load(&g_notify_calls) == 1u);
    assert(atomic_load(&hc->stop) == 2u && atomic_load(&hc->notified) == 2u && atomic_load(&hc->torn_down) == 0u);
    atomic_store(&g_dev_stop_rc, FX_OK);
    assert(fx_resident_poll(r_r3c) == FX_IO);
    assert(atomic_load(&g_notify_calls) == 1u && atomic_load(&hc->torn_down) == 2u);

    /* B1: fx_resident_step() cleans up scene attachment and layer slot after PANIC */
    fx_native_scene_layers_reset();
    g_entry_mode = 4;
    make_pkg(7u, &dm); g_platform.module_identity[0] = 7u;
    FxResident *r7 = NULL;
    assert(fx_resident_start(&r7, &g_platform, &dm, 7u, 1u, &g_io, g_host) == FX_OK);
    FxNativeSceneLayerSnapshot snap = {0};
    assert(fx_native_scene_layers_snapshot(&snap) == FX_OK && snap.count == 1u);
    FxNativeSceneState *sc = snap.layers[0];
    assert(atomic_load(&sc->display.attached) == 1u);
    fx_resident_request_stop(r7, 1u);
    (void)fx_resident_step(r7, 2000u, 33u, 0, fx_platform_pulse, fx_native_scene_poll, on_fault_noop);
    assert(fx_native_scene_layers_snapshot(&snap) == FX_OK);
    assert(atomic_load(&sc->display.attached) == 0u && snap.count == 0u);

    /* Multi-threaded TSan interleaving with 3 real pthread_create threads */
    reset_wait();
    g_entry_mode = 1;
    make_pkg(8u, &dm); g_platform.module_identity[0] = 8u;
    atomic_store(&g_notify_rc, FX_OK);
    atomic_store(&g_dev_stop_rc, FX_OK);
    assert(fx_resident_start(&g_mt_res, &g_platform, &dm, 8u, 1u, &g_io, g_host) == FX_OK);
    pthread_t t1, t2, t3;
    assert(pthread_create(&t1, NULL, mt_ctrl, NULL) == 0);
    assert(pthread_create(&t2, NULL, mt_fault, NULL) == 0);
    assert(pthread_create(&t3, NULL, mt_obs, NULL) == 0);
    atomic_store(&g_mt_go, 1u);
    assert(pthread_join(t1, NULL) == 0);
    assert(pthread_join(t2, NULL) == 0);
    assert(pthread_join(t3, NULL) == 0);
    assert(atomic_load(&g_t1_steps) > 0u && atomic_load(&g_t2_steps) > 0u && atomic_load(&g_t3_steps) > 0u);
    assert(fx_resident_phase(g_mt_res) == FX_RESIDENT_FAULT && fx_resident_error(g_mt_res) != FX_OK);

    puts("M1_MODEL_OK");
    return 0;
}
"""


def _m1_sources(root: Path, overrides: dict[str, Path] | None = None) -> list[Path]:
    rels = [
        'src/resident.c', 'src/worker_wait.c', 'src/capacity.c',
        'src/platform.c', 'src/binding_store.c', 'src/services.c',
        'src/accounting.c', 'src/native_call.c', 'src/slot_pool.c',
        'src/module.c', 'src/extensions.c', 'src/stream.c',
        'src/module_bus.c', 'src/sha256.c', 'src/memory.c',
        'src/native_scene.c', 'src/scene.c', 'src/native_resources.c',
    ]
    ov = overrides or {}
    return [ov.get(r, root / r) for r in rels]


def _build_run(folder: Path, name: str, inc_overrides: list[Path], srcs: list[Path], mode: str,
               include_default: bool = True):
    hp = folder / f'{name}.c'
    hp.write_text(M1_HARNESS, encoding='utf-8', newline='\n')
    exe = folder / name
    san = ['-fsanitize=thread'] if mode == 'tsan' else ['-fsanitize=address,undefined']
    incs = [*inc_overrides, *((ROOT / 'include',) if include_default else ()), ROOT / 'src']
    inc_args: list[str] = []
    for inc in incs:
        inc_args += ['-I', to_runner_path(inc)]
    comp = run_cmd([
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-pthread',
        *san, '-fno-omit-frame-pointer',
        *inc_args, to_runner_path(hp), *(to_runner_path(s) for s in srcs), '-o', to_runner_path(exe),
    ], capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    prefix = tsan_exec_prefix() if mode == 'tsan' else ['env', 'ASAN_OPTIONS=detect_leaks=0:halt_on_error=1', 'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1']
    return run_cmd([*prefix, to_runner_path(exe)], capture_output=True, text=True, timeout=60)


class ModelResidentWakeTests(unittest.TestCase):
    def setUp(self) -> None:
        ensure_tsan_ready(self)

    def test_m1_green_and_positive_control_mutants(self) -> None:
        with tempfile.TemporaryDirectory(prefix='fx-m1-', dir=TMP_ROOT) as td:
            folder = Path(td)
            for mode in ('asan', 'tsan'):
                res = _build_run(folder, f'm1_{mode}', [], _m1_sources(ROOT), mode)
                self.assertEqual(res.returncode, 0, f'M1 {mode} failed:\n{res.stdout}\n{res.stderr}')
                self.assertIn('M1_MODEL_OK', res.stdout)

            # Mutant 1: restore unconditional wake in platform.c fx_platform_stop()
            plat = (ROOT / 'src/platform.c').read_text(encoding='utf-8')
            old_w = 'if(wake_edge)fx_platform_wake(s);'
            self.assertIn(old_w, plat)
            m_plat = folder / 'platform_mut.c'
            m_plat.write_text(plat.replace(old_w, '(void)wake_edge; fx_platform_wake(s);', 1), encoding='utf-8', newline='\n')
            r1 = _build_run(folder, 'm1_mut_wake', [], _m1_sources(ROOT, {'src/platform.c': m_plat}), 'asan')
            self.assertNotEqual(r1.returncode, 0, 'Mutant 1 (unconditional wake) unexpectedly passed!')

            # Mutant 2: drop period_ms throttle in resident.c fx_resident_step()
            res_txt = (ROOT / 'src/resident.c').read_text(encoding='utf-8')
            old_p = 'if (!r->pulse_valid || now_ms < r->last_pulse_ms || now_ms - r->last_pulse_ms >= step) {'
            self.assertIn(old_p, res_txt)
            m_res1 = folder / 'resident_mut_pulse.c'
            m_res1.write_text(res_txt.replace(old_p, '(void)step; if (1) {', 1), encoding='utf-8', newline='\n')
            r2 = _build_run(folder, 'm1_mut_pulse', [], _m1_sources(ROOT, {'src/resident.c': m_res1}), 'asan')
            self.assertNotEqual(r2.returncode, 0, 'Mutant 2 (unthrottled pulse) unexpectedly passed!')

            # Mutant 3: skip poll_scene() inside resident.c fx_resident_step()
            old_s = '    if (poll_scene)\n        poll_scene(&r->owner);\n    if (status == FX_BUSY) {'
            self.assertIn(old_s, res_txt)
            m_res2 = folder / 'resident_mut_scene.c'
            m_res2.write_text(res_txt.replace(old_s, '    if (0 && poll_scene)\n        poll_scene(&r->owner);\n    if (status == FX_BUSY) {', 1), encoding='utf-8', newline='\n')
            r3 = _build_run(folder, 'm1_mut_scene', [], _m1_sources(ROOT, {'src/resident.c': m_res2}), 'asan')
            self.assertNotEqual(r3.returncode, 0, 'Mutant 3 (skip scene poll) unexpectedly passed!')

            # Mutant 4: restore latched==2 first_error poisoning in fenestra_platform.h.
            # Copy the full include/ dir so quoted #include "fenestra_platform.h" inside
            # sibling headers resolves to the mutated copy instead of ROOT/include.
            import shutil
            inc_mut = folder / 'inc_mut'
            shutil.copytree(ROOT / 'include', inc_mut)
            ph = (inc_mut / 'fenestra_platform.h').read_text(encoding='utf-8')
            old_l = '        if (phase == FX_OWNER_FAULT) {\n            /* Only the transition winner (latched == 1) may publish first_error;\n             * secondary observers must not race to poison an empty slot with FX_STATE. */\n            return 2;\n        }'
            self.assertIn(old_l, ph)
            (inc_mut / 'fenestra_platform.h').write_text(
                ph.replace(old_l, '        if (phase == FX_OWNER_FAULT) { uint32_t z=0u; (void)atomic_compare_exchange_strong_explicit(&owner->first_error,&z,(uint32_t)error,memory_order_release,memory_order_relaxed); return 2; }', 1),
                encoding='utf-8', newline='\n',
            )
            r4 = _build_run(folder, 'm1_mut_latch', [inc_mut], _m1_sources(ROOT), 'asan', include_default=False)
            self.assertNotEqual(r4.returncode, 0, 'Mutant 4 (latch==2 poison) unexpectedly passed!')

            # Mutant 5 (H-01): drop FAULT -> stop level 2 escalation in required_stop_level()
            old_req = 'return (phase == FX_RESIDENT_FAULT || stop >= 2u) ? 2u : stop;'
            self.assertIn(old_req, res_txt)
            m_res3 = folder / 'resident_mut_h01.c'
            m_res3.write_text(res_txt.replace(old_req, '(void)phase; return stop;', 1), encoding='utf-8', newline='\n')
            r5 = _build_run(folder, 'm1_mut_h01', [], _m1_sources(ROOT, {'src/resident.c': m_res3}), 'asan')
            self.assertNotEqual(r5.returncode, 0, 'Mutant 5 (H-01 FAULT stop==1 shortcut) unexpectedly passed!')

            # Mutant 6 (R3-H01): re-insert if (!stop) short-circuit before required_stop_level()
            old_need = '    if (!need)\n        return (FxResult)state_error(st);'
            self.assertIn(old_need, res_txt)
            m_res4 = folder / 'resident_mut_r3h01.c'
            m_res4.write_text(res_txt.replace(old_need, '    (void)need;\n    if (!stop)\n        return (FxResult)state_error(st);', 1), encoding='utf-8', newline='\n')
            r6 = _build_run(folder, 'm1_mut_r3h01', [], _m1_sources(ROOT, {'src/resident.c': m_res4}), 'asan')
            self.assertNotEqual(r6.returncode, 0, 'Mutant 6 (R3-H01 !stop short-circuit) unexpectedly passed!')


if __name__ == '__main__':
    unittest.main()
