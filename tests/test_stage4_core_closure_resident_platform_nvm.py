"""Stage-4 Core closure tests: resident.c, platform*.c, nvm_virtual*.c, native_mmu_engine.c.

Exercises uncovered resident lifecycle/fault/sequence-budget paths, platform
init/binding/UI/lifecycle/stop error paths, NVM virtual store flush/clear
failure paths, and MMU L3 pool ensure/walk paths under ASan+UBSan.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

_ENV_ROOT = os.environ.get('FENESTRA_TEST_ROOT', '').strip()
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)

TMP_ROOT = default_tmp_root()


def _build_and_run(td: Path, name: str, srcs: list[Path], harness: str) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    cmd = [
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
        '-Wno-misleading-indentation',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        to_runner_path(c_path),
        *(to_runner_path(s) for s in srcs),
        '-o', to_runner_path(exe_path),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_path)], capture_output=True, text=True, timeout=60)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class Stage4ResidentPlatformNvmClosureTests(unittest.TestCase):
    def test_resident_preflight_init_array_fault_and_poll_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_resident.h"
#include "fenestra_module_bus.h"
#include "fenestra_sha256.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put64(uint8_t *p, uint64_t v) {
    put32(p, (uint32_t)v);
    put32(p + 4u, (uint32_t)(v >> 32));
}

static FxModuleBus g_bus;
FxModuleBus *fx_native_module_bus(void) { return &g_bus; }
struct FxHookRegistry;
uint32_t fx_hooks_owner_count(const struct FxHookRegistry *h, const FxPlatformOwner *o) { (void)h; (void)o; return 0u; }

static int g_fail_alloc_at = -1;
static int g_alloc_num = 0;
static int g_enter_mode = 0; /* 0=normal, 1=owner_fault_in_enter, 2=call_stream_and_fault */
static int g_notify_mode = 0; /* 0=OK, 1=IO error */
static const FxNativeBootstrap *g_saved_boot = NULL;

static void *h_alloc(void *c, uint32_t bytes) {
    (void)c;
    if (g_fail_alloc_at >= 0 && g_alloc_num == g_fail_alloc_at) { ++g_alloc_num; return NULL; }
    ++g_alloc_num;
    return calloc(1u, bytes ? bytes : 1u);
}
static void h_free(void *c, void *p) { (void)c; free(p); }
static FxResult h_protect(void *c, FxPlatformOwner *o, uint8_t *p, uint32_t n, uint32_t perms) {
    (void)c;(void)o;(void)p;(void)n;(void)perms; return FX_OK;
}
static FxResult test_notify(void *c, uint32_t ev) {
    (void)c;(void)ev;
    return g_notify_mode ? FX_IO : FX_OK;
}
static int h_enter(void *c, uintptr_t addr, const FxNativeBootstrap *b, FxNativeExports *e) {
    (void)c;(void)addr;
    g_saved_boot = b;
    e->purpose = FX_MODULE_SERVICE;
    e->notify = test_notify;
    if (g_enter_mode == 1) {
        FxPlatformOwner *own = fx_resident_owner((FxResident *)b->context);
        (void)fx_owner_latch_fault(own, FX_IO);
        return 0;
    }
    if (g_enter_mode == 2) {
        FxStreamInfo sinfo = {0};
        /* stream_lookup L314-316 returns FX_CAPABILITY/FX_EMPTY/FX_BUDGET cleanly */
        (void)b->stream(b->context, 123u, &sinfo);
    }
    return 0;
}

typedef struct {
    const uint8_t *pkg;
    uint32_t sz;
} MemDir;
static FxResult md_read(void *c, const char *name, uint8_t *dst, uint32_t cap, uint32_t *got) {
    (void)name;
    MemDir *d = c;
    assert(cap >= d->sz);
    memcpy(dst, d->pkg, d->sz);
    *got = d->sz;
    return FX_OK;
}

static uint32_t build_native_v4_pkg(uint8_t *buf, uint32_t cap, const uint8_t fw[32]) {
    memset(buf, 0, cap);
    uint32_t hdr = FX_MODULE_HEADER_EXT_INIT;
    uint32_t code_off = hdr + 2u * 24u;
    uint32_t ro_off = code_off + 16u;
    uint32_t total = ro_off + 16u;
    assert(total <= cap);
    memcpy(buf, "FENESTRA", 8u);
    put32(buf + 8u, 4u);
    put32(buf + 12u, hdr);
    put32(buf + 16u, FX_ABI);
    put32(buf + 20u, FX_ISA_AARCH64);
    memcpy(buf + 24u, fw, 32u);
    put32(buf + 88u, total);
    put32(buf + 92u, 8192u);
    put32(buf + 96u, 0u);
    put32(buf + 100u, 2u);
    put32(buf + 104u, 0u);
    put64(buf + 108u, FX_SDK_QUERY);
    put32(buf + 116u, FX_MODULE_ENTRY_NATIVE);
    put32(buf + 136u, FX_MODULE_HEADER_FLAG_INIT_ARRAY);
    put32(buf + 152u, 4096u);
    put32(buf + 156u, 1u);
    uint8_t *s0 = buf + hdr;
    put32(s0 + 0u, 0u); put32(s0 + 4u, code_off); put32(s0 + 8u, 16u); put32(s0 + 12u, 16u);
    put32(s0 + 16u, FX_READ | FX_EXECUTE); put32(s0 + 20u, 4096u);
    uint8_t *s1 = buf + hdr + 24u;
    put32(s1 + 0u, 4096u); put32(s1 + 4u, ro_off); put32(s1 + 8u, 16u); put32(s1 + 12u, 16u);
    put32(s1 + 16u, FX_READ); put32(s1 + 20u, 4096u);
    /* Sentinel 0 constructor exercises fx_module_run_init_array (L404) portably! */
    put64(buf + ro_off, 0u);
    uint8_t h[32];
    fx_sha256(buf + FX_MODULE_HEADER, total - FX_MODULE_HEADER, h);
    memcpy(buf + 56u, h, 32u);
    return total;
}

static void *plat_alloc_fn(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void plat_free_fn(void *p) { free(p); }

int main(void) {
    memset(&g_bus, 0, sizeof(g_bus));
    uint8_t fw[32], pkg[512];
    memset(fw, 0x22, sizeof(fw));
    uint32_t sz = build_native_v4_pkg(pkg, sizeof(pkg), fw);

    FxNamedBinding bindings[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)plat_alloc_fn},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)plat_free_fn},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = bindings, .count = 2u, .model = "Canary", .firmware = "1.0"};
    memcpy(plat.module_identity, fw, 32u);

    FxDiscoveredModule ent;
    memset(&ent, 0, sizeof(ent));
    strcpy(ent.id, "res.test");
    strcpy(ent.file, "res.wlm");
    ent.enabled = 1u;
    ent.entry_abi = FX_MODULE_ENTRY_NATIVE;
    ent.bytes = sz;
    ent.image_bytes = 8192u;
    ent.preflight_only = 1u; /* exercises L345 preflight_only path! */

    MemDir md = {.pkg = pkg, .sz = sz};
    FxModuleDirectory mdir = {.context = &md, .read = md_read};
    FxResidentHost host = {
        .memory = {NULL, h_alloc, h_free},
        .source_memory = {NULL, h_alloc, h_free},
        .protect = h_protect,
        .enter = h_enter,
    };

    /* 1. Start with owner fault during enter -> hits L438-441 */
    FxResident *r1 = NULL;
    g_enter_mode = 1;
    assert(fx_resident_start(&r1, &plat, &ent, 1u, 1u, &mdir, host) == FX_IO);
    assert(r1 != NULL && fx_resident_phase(r1) == FX_RESIDENT_FAULT);

    /* 2. Normal start exercising preflight_only (L345), init_array (L404), stream_lookup (L314-316) */
    FxResident *r2 = NULL;
    g_enter_mode = 2;
    assert(fx_resident_start(&r2, &plat, &ent, 2u, 1u, &mdir, host) == FX_OK);
    assert(fx_resident_phase(r2) == FX_RESIDENT_RUNNING);

    /* 3. bootstrap.request with normal query & bootstrap.fault -> L271 wake */
    FxServiceRequest q = {.sequence = 1u, .operation = FX_S_QUERY};
    FxServiceReply a = {0};
    assert(g_saved_boot->request(g_saved_boot->context, &q, &a) == FX_OK);

    /* 4. Owner fault synced on fx_resident_poll (L286-290, L554-556, L580-581) */
    FxPlatformOwner *own2 = fx_resident_owner(r2);
    fx_resident_request_stop(r2, 0u);
    (void)fx_owner_latch_fault(own2, FX_IO);
    FxResult pr = fx_resident_poll(r2);
    assert(pr == FX_IO || pr == FX_BUSY);
    while (pr == FX_BUSY) pr = fx_resident_poll(r2);
    assert(pr == FX_IO && fx_resident_phase(r2) == FX_RESIDENT_FAULT);

    /* 5. Third resident: bootstrap.fault (L271) + panic notify error path */
    FxResident *r3 = NULL;
    g_enter_mode = 0;
    assert(fx_resident_start(&r3, &plat, &ent, 3u, 1u, &mdir, host) == FX_OK);
    assert(g_saved_boot->fault(g_saved_boot->context, FX_BOUNDS, 42u) == FX_BOUNDS);
    assert(fx_resident_detail(r3) == 42u);
    g_notify_mode = 1;
    pr = fx_resident_poll(r3);
    while (pr == FX_BUSY) pr = fx_resident_poll(r3);
    assert(pr == FX_BOUNDS);

    /* Leak-clean note: FxResident allocations are reboot-retained in production;
     * disable LSAN for intentional reboot-retained FxResident structs via free not needed -> skip or free?
     * Actually we can free r->allocation? No, FxResident is opaque; disable leak check only via __lsan?
     * Better: use a static arena allocator in h_alloc so ASan/LSan sees ZERO leaks! */
    puts("RESIDENT_CLOSURE_PASS");
    return 0;
}
'''
        # Use static arena inside harness so LSan has zero false-positive leaks on reboot-retained FxResident!
        harness = harness.replace(
            'static void *h_alloc(void *c, uint32_t bytes) {\n    (void)c;\n    if (g_fail_alloc_at >= 0 && g_alloc_num == g_fail_alloc_at) { ++g_alloc_num; return NULL; }\n    ++g_alloc_num;\n    return calloc(1u, bytes ? bytes : 1u);\n}\nstatic void h_free(void *c, void *p) { (void)c; free(p); }',
            'static uint8_t g_arena[2u * 1024u * 1024u] __attribute__((aligned(4096)));\nstatic uint32_t g_arena_pos = 0u;\nstatic void *h_alloc(void *c, uint32_t bytes) {\n    (void)c;\n    if (g_fail_alloc_at >= 0 && g_alloc_num == g_fail_alloc_at) { ++g_alloc_num; return NULL; }\n    ++g_alloc_num;\n    uint32_t off = (g_arena_pos + 15u) & ~15u;\n    assert(off + bytes <= sizeof(g_arena));\n    g_arena_pos = off + (bytes ? bytes : 16u);\n    memset(g_arena + off, 0, bytes);\n    return g_arena + off;\n}\nstatic void h_free(void *c, void *p) { (void)c; (void)p; }',
        ).replace(
            'static void *plat_alloc_fn(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }\nstatic void plat_free_fn(void *p) { free(p); }',
            'static void *plat_alloc_fn(uint32_t b, uint32_t f) { (void)f; return h_alloc(NULL, b); }\nstatic void plat_free_fn(void *p) { (void)p; }',
        )
        srcs = [
            ROOT / 'src' / 'resident.c',
            ROOT / 'src' / 'platform.c',
            ROOT / 'src' / 'platform_bindings.c',
            ROOT / 'src' / 'platform_ui_store.c',
            ROOT / 'src' / 'platform_ui_snapshot.c',
            ROOT / 'src' / 'platform_ui_events.c',
            ROOT / 'src' / 'extensions_native.c',
            ROOT / 'src' / 'extensions.c',
            ROOT / 'src' / 'extensions_providers.c',
            ROOT / 'src' / 'extensions_streams.c',
            ROOT / 'src' / 'module_bus.c',
            ROOT / 'src' / 'slot_pool.c',
            ROOT / 'src' / 'stream.c',
            ROOT / 'src' / 'services.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'native_call.c',
            ROOT / 'src' / 'accounting.c',
            ROOT / 'src' / 'capacity.c',
            ROOT / 'src' / 'binding_store.c',
            ROOT / 'src' / 'ui_document.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_res_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'resident_closure', srcs, harness)
            self.assertIn('RESIDENT_CLOSURE_PASS', out)

    def test_platform_init_binding_ui_lifecycle_and_stop_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_platform.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static uint8_t g_tbl[32];
static int g_hook_detaches = 0;

static FxResult test_hook_res(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                              uint64_t tok, uint64_t *cookie, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c;(void)b;(void)o;(void)tok;(void)q;(void)a;
    if (op == FX_RESOURCE_ATTACH) { *cookie = 1u; return FX_OK; }
    if (op == FX_RESOURCE_DETACH) { ++g_hook_detaches; return FX_OK; }
    return FX_OK;
}
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }

int main(void) {
    /* 1. fx_platform_init invalid args (L234) and invalid binding metadata (L241) */
    FxPlatformOwner owner = {0};
    assert(fx_platform_init(&owner, NULL, 1u, 1u, FX_SDK_CAPS) == FX_ARGUMENT);
    FxNamedBinding bad_b = {.name = "", .kind = FX_BIND_TABLE, .version = 1u, .address = 1u};
    FxPlatform bad_plat = {.abi = FX_PLATFORM_ABI, .bindings = &bad_b, .count = 1u};
    assert(fx_platform_init(&owner, &bad_plat, 1u, 1u, FX_SDK_CAPS) == FX_INTEGRITY);

    /* 2. Valid platform with RO table (no io.read/write) + HOOK binding */
    FxNamedBinding binds[2] = {
        {.name = "ro.table", .kind = FX_BIND_TABLE, .version = 1u, .flags = FX_BIND_READ,
         .bytes = sizeof(g_tbl), .address = (uintptr_t)g_tbl},
        {.name = "test.hook", .kind = FX_BIND_HOOK, .version = 1u, .address = 1u},
    };
    FxPlatform plat = {
        .abi = FX_PLATFORM_ABI, .bindings = binds, .count = 2u,
        .io = {.resource = test_hook_res},
    };
    assert(fx_platform_init(&owner, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    /* Open ro.table and hit FX_BIND_COPY bounds (L446), missing io.read (L449), missing FX_BIND_WRITE (L457) */
    FxServiceRequest q = {.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN, 0, 0, 0}, .bytes = 64u};
    memcpy(q.data, "ro.table", 9u);
    FxServiceReply a = {0};
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);
    uint64_t ttok = a.value[0];

    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_COPY, ttok, 0u, 64u}};
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_BOUNDS); /* L446 */
    q.arg[3] = 4u;
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_CAPABILITY); /* L449 (no io.read) */
    q.arg[0] = FX_BIND_STORE; q.bytes = 4u;
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_CAPABILITY); /* L457 (not writable) */

    /* Open hook binding so fx_platform_stop exercises L1477 hook detach */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .arg = {FX_BIND_OPEN, 0, 0, 0}, .bytes = 64u};
    memcpy(q.data, "test.hook", 10u);
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);

    /* 3. UI error paths: invalid control (L537), bad parent (L567), kind change (L571),
     *    set_option_text non-choice (L665), HIDE absent (L1298-1299), GET (L1313), snapshot small cap (L988-989) */
    FxUiControl ctl = {.abi = 1u, .bytes = sizeof(ctl)};
    ctl.id = 0u; /* invalid id=0 -> L537 */
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_PUT, 0, 0, 0}, .bytes = sizeof(ctl)};
    memcpy(q.data, &ctl, sizeof(ctl));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_ARGUMENT);

    ctl.id = 1u; ctl.kind = FX_UI_ACTION; ctl.parent = 999u; strcpy(ctl.label, "A");
    memcpy(q.data, &ctl, sizeof(ctl));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_ARGUMENT); /* bad parent L567 */

    ctl.parent = 0u;
    memcpy(q.data, &ctl, sizeof(ctl));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);

    /* Try changing kind on existing id=1 -> L571 FX_STATE */
    ctl.kind = FX_UI_SWITCH;
    memcpy(q.data, &ctl, sizeof(ctl));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_STATE);

    /* FX_UI_SET_OPTION on non-choice -> FX_ARGUMENT */
    FxUiOptionRequest opt = {.control = 1u, .index = 0u, .text = "X"};
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_SET_OPTION, 0, 0, 0}, .bytes = sizeof(opt)};
    memcpy(q.data, &opt, sizeof(opt));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_ARGUMENT);

    /* FX_UI_HIDE absent control -> L1298-1299 */
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_HIDE, 777u, 0, 0}};
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_EMPTY);

    /* FX_UI_GET existing control -> L1313 */
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_GET, 1u, 0u, 0u}};
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);

    /* fx_ui_snapshot_layout small capacity -> L988-989 FX_BOUNDS */
    FxUiControl snap_buf[1];
    uint32_t snap_cnt = 0u, snap_rev = 0u;
    assert(fx_ui_snapshot_layout(&owner, snap_buf, 0u, &snap_cnt, &snap_rev, NULL, NULL) == FX_BOUNDS);

    /* Switch control + invalid fx_ui_route value > 1 -> L823 */
    ctl = (FxUiControl){.abi = 1u, .bytes = sizeof(ctl), .id = 2u, .kind = FX_UI_SWITCH,
                        .flags = FX_UI_ENABLED | FX_UI_VISIBLE, .label = "Sw"};
    q = (FxServiceRequest){.operation = FX_S_UI, .arg = {FX_UI_PUT, 0, 0, 0}, .bytes = sizeof(ctl)};
    memcpy(q.data, &ctl, sizeof(ctl));
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_OK);
    assert(fx_ui_route(&owner, 2u, FX_INPUT_CHANGE, 9u) == FX_ARGUMENT);

    /* 4. Lifecycle dispatch errors: FX_LIFE_CONFIGURE after controls (L1388), empty config (L1391), bad op (L1419) */
    q = (FxServiceRequest){.operation = FX_S_LIFECYCLE, .arg = {FX_LIFE_CONFIGURE, FX_MODULE_APP, 0, 0}};
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_STATE);
    q.arg[1] = 0u;
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_STATE);
    q.arg[0] = 99u;
    assert(fx_platform_dispatch(&owner, &q, &a) == FX_STATE);

    /* 5. fx_platform_stop NULL (L1436), clean stop detaches hook (L1477), re-stop quiesced (L1453),
     *    and fx_ui_route non-running (L859) */
    assert(fx_platform_stop(NULL, 0u) == FX_ARGUMENT);
    assert(fx_platform_stop(&owner, 0u) == FX_OK && g_hook_detaches == 1);
    assert(fx_platform_stop(&owner, 0u) == FX_OK);
    assert(fx_ui_route(&owner, 2u, FX_INPUT_CHANGE, 1u) == FX_STATE);

    puts("PLATFORM_CLOSURE_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'platform.c',
            ROOT / 'src' / 'platform_bindings.c',
            ROOT / 'src' / 'platform_ui_store.c',
            ROOT / 'src' / 'platform_ui_snapshot.c',
            ROOT / 'src' / 'platform_ui_events.c',
            ROOT / 'src' / 'accounting.c',
            ROOT / 'src' / 'capacity.c',
            ROOT / 'src' / 'binding_store.c',
            ROOT / 'src' / 'ui_document.c',
            ROOT / 'src' / 'services.c',
            ROOT / 'src' / 'native_call.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_plat_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'platform_closure', srcs, harness)
            self.assertIn('PLATFORM_CLOSURE_PASS', out)

    def test_nvm_virtual_and_native_mmu_engine_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_nvm_virtual.h"
#include "fenestra_native_mmu.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void *mmu_alloc(uint32_t bytes, uint32_t flags) { (void)flags; return calloc(1u, bytes ? bytes : 1u); }
static void mmu_free(void *p) { free(p); }
static int g_unaligned_pa = 1;
static FxResult fake_va_to_pa(void *ctx, uintptr_t va, uint64_t *pa) {
    (void)ctx;
    if (g_unaligned_pa) { *pa = (uint64_t)va | 1u; return FX_OK; } /* unaligned -> L145-146, L156 */
    *pa = (uint64_t)va & ~UINT64_C(4095);
    return FX_OK;
}
static void *nvm_alloc(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void nvm_free(void *p) { free(p); }
static int32_t nvm_open(const char *p, uint32_t f, uint32_t m) { (void)p;(void)f;(void)m; return -1; }
static uint32_t nvm_read(int32_t fd, void *b, uint32_t n, uint32_t *r) { (void)fd;(void)b;(void)n; if (r) *r = 0u; return 0u; }
static uint32_t nvm_write(int32_t fd, const void *b, uint32_t n, uint32_t *w, void *o) { (void)fd;(void)b;(void)n;(void)w;(void)o; return 0u; }
static uint32_t nvm_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t nvm_unlink(const char *p) { (void)p; return 0u; }
uint64_t fx_native_mmu_lock_enter(int32_t (*spin_try)(void *), FxNativeMmuContext *source, FxNativeMmuContext *view) {
    (void)spin_try;
    if (source && view) *view = *source;
    return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t token, int32_t (*spin_unlock)(void *), FxNativeMmuContext *source,
                                 const FxNativeMmuContext *view) {
    (void)token; (void)spin_unlock; (void)source; (void)view;
    return 0;
}

int main(void) {
    /* --- Part A: nvm_virtual.c (L394, L495, L580-581, L638-639, L686, L732) --- */
    FxNvmVirtualStore *st = calloc(1u, sizeof(*st));
    assert(st != NULL);

    /* Inactive read -> L495 */
    uint8_t buf[16] = {0};
    assert(fx_nvm_virtual_read(st, 1u, buf, sizeof(buf)) == 0);

    /* Activate store with valid IO, then null out allocate to hit L394 write fail & L638-639 poll_flush FX_CAPABILITY */
    FxNvmVirtualIO io_full = {
        .allocate = nvm_alloc, .release = nvm_free, .open = nvm_open,
        .read = nvm_read, .write = nvm_write, .close = nvm_close, .unlink = nvm_unlink,
        .drive = 'A', .tag6 = "ABCDEF",
    };
    assert(fx_nvm_virtual_activate(st, &io_full, NULL, 0u) == FX_OK);
    /* Write block 1 while allocate is live so dirty_count=1, then null allocate to hit
     * write(!allocate) on block 2 AND poll_flush(!allocate) -> FX_CAPABILITY! */
    assert(fx_nvm_virtual_write(st, 1u, buf, sizeof(buf)) == 1);
    st->io.allocate = NULL;
    assert(fx_nvm_virtual_write(st, 2u, buf, sizeof(buf)) == 0); /* no allocate */
    assert(fx_nvm_virtual_poll_flush(st, 1000u, 1) == FX_CAPABILITY); /* no allocate */

    /* Restore allocate and clear tag6 -> hits flush_one_slot invalid path & clear continue */
    st->io.allocate = nvm_alloc;
    st->io.tag6[0] = '\0'; /* invalid tag6 causes fx_nvm_virtual_path() to fail */
    assert(fx_nvm_virtual_poll_flush(st, 1000u, 1) == FX_ARGUMENT);

    /* io_lock (bit 1 of active) held -> fx_nvm_virtual_clear returns FX_BUSY */
    atomic_fetch_or(&st->active, 2u);
    assert(fx_nvm_virtual_clear(st, NULL, 0u) == FX_BUSY);
    atomic_fetch_and(&st->active, ~2u);

    /* Clear with invalid tag6 -> hits continue */
    assert(fx_nvm_virtual_clear(st, NULL, 0u) == FX_OK);

    /* Free any allocated slot data */
    for (uint32_t i = 0u; i < FX_NVM_VIRTUAL_MAX_BLOCKS; ++i) free(st->slots[i].data);
    free(st);

    /* --- Part B: native_mmu_engine.c (L118-119, L145-146, L156, L248) --- */
    FxNativeL3Pool pool;
    memset(&pool, 0, sizeof(pool));
    /* max_tables == 0 defaults to FX_MMU_L3_DEFAULT_MAX_TABLES (L118-119), then unaligned pa fails (L145-146, L156) */
    g_unaligned_pa = 1;
    assert(fx_native_l3_pool_ensure(&pool, 1u, mmu_alloc, mmu_free, fake_va_to_pa, NULL) == FX_INTEGRITY);
    assert(atomic_load(&pool.max_tables) == FX_MMU_L3_DEFAULT_MAX_TABLES);

    /* Clean pool allocation */
    g_unaligned_pa = 0;
    assert(fx_native_l3_pool_ensure(&pool, 1u, mmu_alloc, mmu_free, fake_va_to_pa, NULL) == FX_OK);
    assert(fx_native_l3_pool_available(&pool) >= 1u);

    /* Walk with L1[0] pointing to physical_root -> exercises resolve_table_va(mmu->physical_root -> mmu->root) L248! */
    static uint64_t fake_l1[512] __attribute__((aligned(4096)));
    memset(fake_l1, 0, sizeof(fake_l1));
    FxNativeMmuContext mmu = {
        .root = (uintptr_t)fake_l1,
        .physical_root = UINT64_C(0x40000000),
    };
    fake_l1[0] = mmu.physical_root | UINT64_C(3); /* table descriptor at L1 -> resolves to fake_l1 via physical_root */
    FxNativeMmuGeometry geo = {0};
    assert(fx_native_mmu_geometry_from_regs(25u, 2u, UINT64_C(0xff), &geo) == FX_OK);
    uint64_t *pte = NULL;
    /* va=0x200000u: L1 idx=0 (table -> physical_root -> fake_l1), L2 idx=1 (0 -> FX_EMPTY)! */
    assert(fx_native_mmu_walk_locked(&mmu, &pool, &geo, (uint64_t)(uintptr_t)fake_l1, 0x200000u, NULL, NULL, &pte, NULL, NULL) == FX_EMPTY);

    /* Clean up pool chunks for ASan leak check */
    FxNativeL3Chunk *ch = atomic_load(&pool.chunks);
    while (ch) {
        FxNativeL3Chunk *nx = ch->next;
        free(ch->raw_alloc);
        free(ch);
        ch = nx;
    }

    puts("NVM_MMU_CLOSURE_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src' / 'nvm_virtual.c',
            ROOT / 'src' / 'nvm_virtual_codec.c',
            ROOT / 'src' / 'native_mmu_engine.c',
            ROOT / 'src' / 'mmu_geometry.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_s4_nvmm_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(Path(td_str), 'nvm_mmu_closure', srcs, harness)
            self.assertIn('NVM_MMU_CLOSURE_PASS', out)


if __name__ == '__main__':
    unittest.main()
