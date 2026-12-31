"""Behavioral regression tests for v3 runtime, Port lifecycle, UI store, and ROM-contract fixes."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "host", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _native_runner import (  # noqa: E402
    asan_exec_prefix,
    default_tmp_root,
    ensure_qemu_ready,
    is_native_posix,
    run_cmd,
    to_runner_path,
    tool_available,
)
import displaced  # noqa: E402
from platform_profiles import PROFILES  # noqa: E402

TMP_ROOT = default_tmp_root()


def _require_or_skip(tc: unittest.TestCase, tool: str | None, msg: str) -> str:
    if tool:
        return tool
    if os.environ.get("FENESTRA_STRICT_TESTS") == "1" or os.environ.get("FENESTRA_REQUIRE_CLANG") == "1":
        tc.fail(msg)
    tc.skipTest(msg)
    raise AssertionError("unreachable")


def _host_cc(tc: unittest.TestCase) -> str:
    return _require_or_skip(tc, shutil.which("clang") or shutil.which("gcc"), "host C compiler required")


def _compile_and_run_c(
    tc: unittest.TestCase,
    work_dir: Path,
    name: str,
    c_path: Path,
    srcs: list[str],
    inc_dirs: list[Path],
    defs: list[str],
) -> str:
    """Compile and run on Linux/WSL with ASan+UBSan when available, plus host C compiler."""
    runner_cc = "gcc" if tool_available("gcc") else ("clang" if tool_available("clang") else None)
    use_runner = runner_cc is not None
    if not use_runner and (
        os.environ.get("FENESTRA_REQUIRE_SANITIZERS") == "1"
        or os.environ.get("FENESTRA_STRICT_TESTS") == "1"
    ):
        tc.fail("Linux/WSL clang/gcc ASan+UBSan runner required")
    if use_runner:
        assert runner_cc is not None
        r_c = to_runner_path(c_path)
        r_exe = to_runner_path(work_dir / f"{name}_san")
        r_incs = [arg for inc in inc_dirs for arg in ("-I", to_runner_path(inc))]
        r_srcs = [to_runner_path(ROOT / s) for s in srcs]
        cmd = [
            runner_cc, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all", "-fno-omit-frame-pointer",
            *defs, *r_incs, r_c, *r_srcs, "-o", r_exe,
        ]
        comp = run_cmd(cmd, capture_output=True, text=True, timeout=60)
        tc.assertEqual(comp.returncode, 0, f"san compile ({name}):\n{comp.stdout}\n{comp.stderr}")
        ran = run_cmd([*asan_exec_prefix(), r_exe], capture_output=True, text=True, timeout=30)
        tc.assertEqual(ran.returncode, 0, f"san run ({name}):\n{ran.stdout}\n{ran.stderr}")
        return ran.stdout

    cc = _host_cc(tc)
    exe = work_dir / (f"{name}.exe" if os.name == "nt" else name)
    incs = [arg for inc in inc_dirs for arg in ("-I", str(inc))]
    cmd = [
        cc, "-std=c11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
        "-D_CRT_SECURE_NO_WARNINGS",
        *defs, *incs, str(c_path), *(str(ROOT / s) for s in srcs), "-o", str(exe),
    ]
    comp = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    tc.assertEqual(comp.returncode, 0, f"host compile ({name}):\n{comp.stdout}\n{comp.stderr}")
    ran = subprocess.run([str(exe)], capture_output=True, text=True, timeout=30)
    tc.assertEqual(ran.returncode, 0, f"host run ({name}):\n{ran.stdout}\n{ran.stderr}")
    return ran.stdout


class V3HardeningBehavioralTests(unittest.TestCase):
    def test_core_runtime_acquire_release_bind_and_owner_destroy_zero_leak(self) -> None:
        """Verify FxCoreRuntime, FxModuleBus, and FxPlatformOwner sub-allocations free to 0 live bytes."""
        harness = r"""
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_core_port.h"
#include "fenestra_core_runtime.h"
#include "fenestra_extensions.h"
#include "fenestra_module_manager.h"
#include "fenestra_native_font.h"
#include "fenestra_nor_cpu.h"
#include "fenestra_platform.h"
#include "fenestra_resident.h"
#include "fenestra_sha256.h"
#include "fenestra_ui_document.h"

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }

typedef struct AllocNode {
    struct AllocNode *next;
    uint32_t bytes;
    uint32_t magic;
    _Alignas(16) uint8_t pad[8];
    uint8_t data[];
} AllocNode;
_Static_assert((offsetof(AllocNode, data) % 16u) == 8u, "force 8-mod-16 return address");

static AllocNode *g_live_head;
static _Atomic uint32_t g_live_count;
static _Atomic uint64_t g_live_bytes;
static uint32_t g_fail_at;
static uint32_t g_calls;

static void heap_reset(uint32_t fail_at) {
    assert(atomic_load(&g_live_count) == 0u);
    assert(atomic_load(&g_live_bytes) == 0u);
    g_fail_at = fail_at;
    g_calls = 0u;
}

static void *t_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    ++g_calls;
    if (g_fail_at && g_calls == g_fail_at) return 0;
    AllocNode *n = (AllocNode *)calloc(1u, sizeof(AllocNode) + bytes);
    assert(n != 0);
    assert(((uintptr_t)n->data & 15u) == 8u);
    n->bytes = bytes;
    n->magic = UINT32_C(0xA110CA7E);
    n->next = g_live_head;
    g_live_head = n;
    atomic_fetch_add(&g_live_count, 1u);
    atomic_fetch_add(&g_live_bytes, bytes);
    return n->data;
}

static void t_free(void *ptr) {
    if (!ptr) return;
    AllocNode *target = (AllocNode *)((uint8_t *)ptr - offsetof(AllocNode, data));
    assert(target->magic == UINT32_C(0xA110CA7E));
    AllocNode **link = &g_live_head;
    int found = 0;
    while (*link) {
        if (*link == target) {
            *link = target->next;
            found = 1;
            break;
        }
        link = &(*link)->next;
    }
    assert(found == 1);
    target->magic = 0u;
    atomic_fetch_sub(&g_live_count, 1u);
    atomic_fetch_sub(&g_live_bytes, target->bytes);
    free(target);
}

char fx_core_boot_drive(void) { return 'A'; }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
struct FxHookRegistry;
uint32_t fx_hooks_owner_count(const struct FxHookRegistry *h, const FxPlatformOwner *o) { (void)h; (void)o; return 0u; }

static FxServiceRequest g_req;
static FxServiceReply g_rep;
static FxPlatformOwner g_own;
static FxPlatformOwner g_stack_own;
static FxModuleManager g_mgr;

static void *idx_alloc(void *c, uint32_t b) { (void)c; return t_alloc(b, 0u); }
static void idx_free(void *c, void *p) { (void)c; t_free(p); }
static uint32_t g_dir_idx;
static FxResult dir_open(void *c) { (void)c; g_dir_idx = 0u; return FX_OK; }
static FxResult dir_next(void *c, FxModuleDirectoryEntry *e) {
    (void)c;
    if (g_dir_idx++ > 0u) return FX_EMPTY;
    memset(e, 0, sizeof(*e));
    strcpy(e->name, "demo_test.wlm.disabled");
    e->bytes = 256u;
    return FX_OK;
}
static FxResult dir_close(void *c) { (void)c; return FX_OK; }
static FxResult dir_read(void *c, const char *n, uint8_t *o, uint32_t cap, uint32_t *got) {
    const uint8_t *pkg = (const uint8_t *)c;
    (void)n;
    if (!pkg) return FX_IO;
    uint32_t cp = cap < 156u ? cap : 156u;
    memcpy(o, pkg, cp);
    *got = cp;
    return FX_OK;
}
static FxResult mgr_rename(void *c, const char *from, const char *to) { (void)c; (void)from; (void)to; return FX_OK; }
static FxResult res_prep(void *c, FxPlatformOwner *o) { (void)c; (void)o; return FX_OK; }
static FxResult res_prot(void *c, FxPlatformOwner *o, uint8_t *p, uint32_t b, uint32_t perm) {
    (void)c; (void)o; (void)p; (void)b; (void)perm; return FX_OK;
}
static int res_enter(void *c, uintptr_t e, const FxNativeBootstrap *b, FxNativeExports *x) {
    (void)c; (void)e; (void)b; (void)x; return 0;
}
static FxResult plat_call_u64(void *ctx, const FxNamedBinding *b, const uint64_t args[8], uint64_t *out) {
    (void)ctx;
    if (!b || !b->address || !out) return FX_ARGUMENT;
    if (strcmp(b->name, "rtos.memory.allocate") == 0) {
        void *p = ((void *(*)(uint32_t, uint32_t))(uintptr_t)b->address)((uint32_t)args[0], (uint32_t)args[1]);
        *out = (uint64_t)(uintptr_t)p;
        return FX_OK;
    }
    if (strcmp(b->name, "rtos.memory.release") == 0) {
        ((void (*)(void *))(uintptr_t)b->address)((void *)(uintptr_t)args[0]);
        *out = 0u;
        return FX_OK;
    }
    return FX_CAPABILITY;
}

int main(void) {
    FxPortServicesV4 svc = {
        .abi = FX_PORT_SERVICES_ABI,
        .bytes = (uint32_t)sizeof(svc),
        .callbacks = {.allocate = t_alloc, .release = t_free},
    };

    /* 1. fx_core_runtime_init ABI validation (M02) + 16B alignment on 8-mod-16 heap + lazy bus + bind(0, 0) zero-leak. */
    heap_reset(0u);
    FxPortServicesV4 bad_svc = svc;
    bad_svc.abi = FX_PORT_SERVICES_ABI + 1u;
    assert(fx_core_runtime_init(&bad_svc) == FX_ARGUMENT);
    bad_svc.abi = 1u;
    assert(fx_core_runtime_init(&bad_svc) == FX_ARGUMENT);
    assert(fx_core_runtime_init(&svc) == FX_OK);
    FxCoreRuntime *rt = fx_core_runtime();
    assert(rt != 0 && ((uintptr_t)rt & 15u) == 0u);
    FxModuleBus *bus = fx_core_module_bus();
    assert(bus != 0);
    assert(atomic_load(&g_live_count) >= 2u);
    fx_core_runtime_bind(0, 0);
    assert(fx_core_runtime() == 0);
    assert(atomic_load(&g_live_count) == 0u && atomic_load(&g_live_bytes) == 0u);

    /* 2. fx_core_runtime_acquire ownership tracking: first caller owns, second caller borrows. */
    int owned1 = 0, owned2 = 1;
    FxCoreRuntime *r1 = fx_core_runtime_acquire(&svc, &owned1);
    FxCoreRuntime *r2 = fx_core_runtime_acquire(&svc, &owned2);
    assert(r1 != 0 && r1 == r2 && owned1 == 1 && owned2 == 0 && ((uintptr_t)r1 & 15u) == 0u);
    fx_core_runtime_release(r1);
    assert(fx_core_runtime() == 0);
    assert(atomic_load(&g_live_count) == 0u && atomic_load(&g_live_bytes) == 0u);

    /* 3. Freestanding fx_platform_init OOM at k=1 rolls back owner completely to zeroed state. */
    FxNamedBinding binds[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)t_alloc},
        {.name = "rtos.memory.release",  .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)t_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 2u};
    heap_reset(1u);
    memset(&g_own, 0, sizeof(g_own));
    assert(fx_platform_init(&g_own, &plat, 7u, 3u, FX_SDK_CAPS) == FX_BUDGET);
    assert(atomic_load(&g_own.phase) == 0u);
    assert(g_own.owner == 0u && g_own.generation == 0u && g_own.platform == 0 && g_own.ui == 0);
    assert(atomic_load(&g_live_count) == 0u);

    /* 4. Inline FxUiControlExt budget accounting + 16B owner/UI alignment + multi-block teardown to 0 bytes. */
    heap_reset(0u);
    assert(fx_core_runtime_init(&svc) == FX_OK);
    FxPlatformOwner *co = fx_core_owner_create(&plat, 9u, 1u, FX_SDK_CAPS);
    assert(co != 0 && ((uintptr_t)co & 15u) == 0u && ((uintptr_t)co->ui & 15u) == 0u);
    for (uint32_t i = 1u; i <= 24u; ++i) {
        FxUiControl c = {
            .abi = FX_UI_CONTROL_ABI, .bytes = sizeof(c), .id = i,
            .kind = FX_UI_CHOICE, .flags = FX_UI_ENABLED | FX_UI_VISIBLE,
            .value = 0u, .option_count = (i <= 3u || i == 20u) ? 10u : 2u,
        };
        snprintf(c.label, sizeof(c.label), "Control-%u", i);
        for (uint32_t k = 0u; k < FX_UI_OPTIONS; ++k)
            snprintf(c.options[k], sizeof(c.options[k]), "Opt-%u", k);
        memset(&g_req, 0, sizeof(g_req));
        memset(&g_rep, 0, sizeof(g_rep));
        g_req.operation = FX_S_UI;
        g_req.arg[0] = FX_UI_PUT;
        g_req.bytes = sizeof(c);
        memcpy(g_req.data, &c, sizeof(c));
        assert(fx_platform_dispatch(co, &g_req, &g_rep) == FX_OK);
    }
    memset(&g_req, 0, sizeof(g_req));
    memset(&g_rep, 0, sizeof(g_rep));
    g_req.operation = FX_S_UI;
    g_req.arg[0] = FX_UI_CONTROL_CAPACITY;
    assert(fx_platform_dispatch(co, &g_req, &g_rep) == FX_OK);
    FxUiControlCapacity cap_info = {0};
    memcpy(&cap_info, g_rep.data, sizeof(cap_info));
    assert(cap_info.used >= 4u * 4096u);
    assert(cap_info.peak >= cap_info.used);

    memset(&g_req, 0, sizeof(g_req));
    memset(&g_rep, 0, sizeof(g_rep));
    g_req.operation = FX_S_UI;
    g_req.arg[0] = FX_UI_QUEUE;
    g_req.arg[1] = 64u;
    assert(fx_platform_dispatch(co, &g_req, &g_rep) == FX_OK);

    for (uint32_t i = 0u; i < 24u; ++i) {
        FxBindingInfo bi = {
            .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u,
            .address = 0x40180000u + i * 4u,
        };
        snprintf(bi.name, sizeof(bi.name), "custom.test.fn.%u", i);
        memset(&g_req, 0, sizeof(g_req));
        memset(&g_rep, 0, sizeof(g_rep));
        g_req.operation = FX_S_PLATFORM;
        g_req.arg[0] = FX_BIND_DECLARE;
        g_req.bytes = sizeof(bi);
        memcpy(g_req.data, &bi, sizeof(bi));
        assert(fx_platform_dispatch(co, &g_req, &g_rep) == FX_OK);
    }
    fx_core_owner_destroy(co);
    fx_core_runtime_bind(0, 0);
    assert(atomic_load(&g_live_count) == 0u && atomic_load(&g_live_bytes) == 0u);

    /* 5. Standalone freestanding FxPlatformOwner + 16B FxOwnerUi alignment + fx_platform_destroy zero-leak. */
    heap_reset(0u);
    memset(&g_stack_own, 0, sizeof(g_stack_own));
    assert(fx_platform_init(&g_stack_own, &plat, 11u, 1u, FX_SDK_CAPS) == FX_OK);
    assert(((uintptr_t)g_stack_own.ui & 15u) == 0u);
    assert(atomic_load(&g_live_count) == 1u);
    FxUiControl big1 = {
        .abi = FX_UI_CONTROL_ABI, .bytes = sizeof(big1), .id = 1u,
        .kind = FX_UI_CHOICE, .flags = FX_UI_ENABLED | FX_UI_VISIBLE, .option_count = 12u,
    };
    strcpy(big1.label, "Big1");
    for (uint32_t k = 0u; k < FX_UI_OPTIONS; ++k) strcpy(big1.options[k], "O");
    memset(&g_req, 0, sizeof(g_req));
    memset(&g_rep, 0, sizeof(g_rep));
    g_req.operation = FX_S_UI;
    g_req.arg[0] = FX_UI_PUT;
    g_req.bytes = sizeof(big1);
    memcpy(g_req.data, &big1, sizeof(big1));
    assert(fx_platform_dispatch(&g_stack_own, &g_req, &g_rep) == FX_OK);
    fx_platform_destroy(&g_stack_own);
    assert(g_stack_own.ui == 0);
    assert(atomic_load(&g_live_count) == 0u && atomic_load(&g_live_bytes) == 0u);

    /* 6. fx_module_manager_init + scan + fx_module_manager_destroy zero-leak. */
    heap_reset(0u);
    FxModuleManagerIO mio = {
        .directory = {.context = 0, .open = dir_open, .next = dir_next, .close = dir_close, .read = dir_read},
        .memory = {.context = 0, .allocate = idx_alloc, .release = idx_free},
        .rename = mgr_rename,
    };
    assert(fx_module_manager_init(&g_mgr, &plat, &mio, 0) == FX_OK);
    assert(fx_module_manager_scan(&g_mgr) == FX_OK);
    assert(g_mgr.count == 1u && atomic_load(&g_live_count) >= 2u);
    fx_module_manager_destroy(&g_mgr);
    assert(atomic_load(&g_live_count) == 0u && atomic_load(&g_live_bytes) == 0u);

    /* 7. fx_resident_start pre-start OOM on r->allocation tears down r->owner to 0 live bytes! */
    static uint8_t pkg[156];
    memset(pkg, 0, sizeof(pkg));
    memcpy(pkg, "FENESTRA", 8u);
    uint32_t ver = 4u, hbytes = 128u, fabi = FX_ABI, fisa = FX_ISA_AARCH64;
    uint32_t pkg_sz = 156u, img_bytes = 4096u, entry_off = 0u, segs = 1u, entry_abi = FX_MODULE_ENTRY_NATIVE;
    memcpy(pkg + 8u, &ver, 4u);
    memcpy(pkg + 12u, &hbytes, 4u);
    memcpy(pkg + 16u, &fabi, 4u);
    memcpy(pkg + 20u, &fisa, 4u);
    memcpy(pkg + 88u, &pkg_sz, 4u);
    memcpy(pkg + 92u, &img_bytes, 4u);
    memcpy(pkg + 96u, &entry_off, 4u);
    memcpy(pkg + 100u, &segs, 4u);
    memcpy(pkg + 116u, &entry_abi, 4u);
    /* Segment 0 at offset 128 (24B): img_off=0, file_off=152, file_bytes=4, mem_bytes=4096, flags=R|X, align=4096. */
    uint32_t s_foff = 152u, s_fbytes = 4u, s_mbytes = 4096u, s_flags = FX_READ | FX_EXECUTE, s_align = 4096u, ret_insn = 0xd65f03c0u;
    memcpy(pkg + 128u + 4u, &s_foff, 4u);
    memcpy(pkg + 128u + 8u, &s_fbytes, 4u);
    memcpy(pkg + 128u + 12u, &s_mbytes, 4u);
    memcpy(pkg + 128u + 16u, &s_flags, 4u);
    memcpy(pkg + 128u + 20u, &s_align, 4u);
    memcpy(pkg + 152u, &ret_insn, 4u);
    fx_sha256(pkg + 128u, 156u - 128u, pkg + 56u);
    FxDiscoveredModule dm = {.bytes = 156u, .image_bytes = 4096u, .entry_abi = FX_MODULE_ENTRY_NATIVE, .enabled = 1u, .preflight_only = 1u};
    strcpy(dm.id, "res_oom");
    strcpy(dm.file, "res_oom.wlm");
    FxModuleDirectory rdir = {.context = pkg, .open = dir_open, .next = dir_next, .close = dir_close, .read = dir_read};
    FxResidentHost rhost = {
        .memory = {.context = 0, .allocate = idx_alloc, .release = idx_free},
        .source_memory = {.context = 0, .allocate = idx_alloc, .release = idx_free},
        .prepare_owner = res_prep,
        .refresh_ui = fx_native_ui_refresh_owner,
        .protect = res_prot,
        .enter = res_enter,
    };
    /* Allocs in fx_resident_start: 1=source, 2=r, 3=r->owner.ui, 4=r->allocation (FAIL -> must destroy r->owner.ui!). */
    heap_reset(4u);
    FxResident *res_out = 0;
    assert(fx_resident_start(&res_out, &plat, &dm, 15u, 1u, &rdir, rhost) == FX_BUDGET);
    assert(res_out == 0);
    assert(atomic_load(&g_live_count) == 0u && atomic_load(&g_live_bytes) == 0u);

    /* 8. #121.3 + M12: ui_document.c grown slots + current + staging teardown on fx_core_owner_destroy, plus FAULT preservation on FINISH. */
    heap_reset(0u);
    assert(fx_core_runtime_init(&svc) == FX_OK);
    FxPlatform doc_plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 2u, .io = {.call = plat_call_u64}};
    FxPlatformOwner *doc_own = fx_core_owner_create(&doc_plat, 19u, 1u, FX_SDK_CAPS);
    assert(doc_own != 0);
    uint64_t doc_cookie = 0u;
    assert(fx_ui_document_resource(0, FX_RESOURCE_ATTACH, 0, doc_own, 101u, &doc_cookie, 0, 0) == FX_OK);
    /* Populate >FX_UI_CONTROLS (20 controls) so Documents grows s->slots dynamically, committing 19 and leaving #20 in staging! */
    for (uint32_t cid = 1u; cid <= 20u; ++cid) {
        FxUiDocumentRequest dreq = {.control = cid, .bytes = 5u};
        memset(&g_req, 0, sizeof(g_req));
        memset(&g_rep, 0, sizeof(g_rep));
        g_req.arg[2] = FX_DOCUMENT_BEGIN;
        g_req.bytes = sizeof(dreq);
        memcpy(g_req.data, &dreq, sizeof(dreq));
        assert(fx_ui_document_resource(0, FX_RESOURCE_CALL, 0, doc_own, 101u, &doc_cookie, &g_req, &g_rep) == FX_OK);
        uint64_t dtok = g_rep.value[0];
        dreq.token = dtok;
        dreq.offset = 0u;
        dreq.bytes = 5u;
        memset(&g_req, 0, sizeof(g_req));
        memset(&g_rep, 0, sizeof(g_rep));
        g_req.arg[2] = FX_DOCUMENT_WRITE;
        g_req.bytes = sizeof(dreq) + 5u;
        memcpy(g_req.data, &dreq, sizeof(dreq));
        memcpy(g_req.data + sizeof(dreq), "hello", 5u);
        assert(fx_ui_document_resource(0, FX_RESOURCE_CALL, 0, doc_own, 101u, &doc_cookie, &g_req, &g_rep) == FX_OK);
        if (cid < 20u) {
            dreq.bytes = 0u;
            memset(&g_req, 0, sizeof(g_req));
            memset(&g_rep, 0, sizeof(g_rep));
            g_req.arg[2] = FX_DOCUMENT_COMMIT;
            g_req.bytes = sizeof(dreq);
            memcpy(g_req.data, &dreq, sizeof(dreq));
            assert(fx_ui_document_resource(0, FX_RESOURCE_CALL, 0, doc_own, 101u, &doc_cookie, &g_req, &g_rep) == FX_OK);
        }
    }
    /* M12: FX_LIFE_FINISH on a faulted owner must return FX_STATE and NEVER clobber FX_OWNER_FAULT! */
    assert(fx_owner_latch_fault(doc_own, FX_INTEGRITY) == 1);
    assert(atomic_load(&doc_own->phase) == FX_OWNER_FAULT);
    memset(&g_req, 0, sizeof(g_req));
    memset(&g_rep, 0, sizeof(g_rep));
    g_req.operation = FX_S_LIFECYCLE;
    g_req.arg[0] = FX_LIFE_FINISH;
    assert(fx_platform_dispatch(doc_own, &g_req, &g_rep) == FX_STATE);
    assert(atomic_load(&doc_own->phase) == FX_OWNER_FAULT);
    fx_core_owner_destroy(doc_own);
    fx_core_runtime_bind(0, 0);
    assert(atomic_load(&g_live_count) == 0u && atomic_load(&g_live_bytes) == 0u);

    /* 9. #121.2: fx_native_text_bank_create + fx_native_text_bank_destroy frees 100% of language tables & font map. */
    heap_reset(0u);
    uint8_t stock_fonts[16] = {1u, 1u, 2u};
    uint8_t stock_attr_row[16] = {3u, 3u, 3u};
    uintptr_t stock_attrs[4] = {
        (uintptr_t)stock_attr_row, (uintptr_t)stock_attr_row,
        (uintptr_t)stock_attr_row, (uintptr_t)stock_attr_row,
    };
    FxIndexMemory tb_mem = {0, idx_alloc, idx_free};
    FxNativeTextBank *tb = 0;
    assert(fx_native_text_bank_create(tb_mem, stock_fonts, stock_attrs, 16u, 4u, 80u, 1u, 3u, &tb) == FX_OK);
    assert(tb != 0 && atomic_load(&g_live_count) == 1u);
    fx_native_text_bank_destroy(tb_mem, tb);
    assert(atomic_load(&g_live_count) == 0u && atomic_load(&g_live_bytes) == 0u);

    puts("V3_RUNTIME_OWNER_OK");
    return 0;
}
"""
        srcs = [
            "src/core_runtime.c",
            "src/platform.c",
            "src/platform_bindings.c",
            "src/platform_ui_store.c",
            "src/platform_ui_snapshot.c",
            "src/platform_ui_events.c",
            "src/binding_store.c",
            "src/module_bus.c",
            "src/module_manager.c",
            "src/native_font.c",
            "src/nor_cpu.c",
            "src/resident.c",
            "src/services.c",
            "src/text_regions.c",
            "src/ui_document.c",
            "src/module.c",
            "src/runtime.c",
            "src/slot_pool.c",
            "src/extensions.c",
            "src/extensions_providers.c",
            "src/extensions_streams.c",
            "src/accounting.c",
            "src/observation.c",
            "src/ptp.c",
            "src/native_call.c",
            "src/stream.c",
            "src/frame_broker.c",
            "src/overlay_service.c",
            "src/overlay_file.c",
            "src/overlay_bulk.c",
            "src/overlay_ranges.c",
            "src/overlay.c",
            "src/hud.c",
            "src/sha256.c",
            "src/memory.c",
        ]
        with tempfile.TemporaryDirectory(prefix="fx-v3-rt-", dir=TMP_ROOT) as td:
            d = Path(td)
            c_path = d / "h.c"
            c_path.write_text(harness, encoding="utf-8", newline="\n")
            out = _compile_and_run_c(
                self, d, "h", c_path, srcs,
                [ROOT / "include", ROOT / "src"],
                ["-fno-builtin", "-DFX_FREESTANDING=1", "-DFX_UNIVERSAL_CORE=1"],
            )
            self.assertIn("V3_RUNTIME_OWNER_OK", out)

    def test_core_port_reloc_addend_overflow_and_post_reloc_validation_no_leak(self) -> None:
        """Verify fx_core_port_validate rejects >total_mem reloc addends and publish() frees raw pre-protect_rx."""
        harness = r"""
#include <assert.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_core_img[8192] __attribute__((aligned(4096)));
static uint8_t g_ctrl[4096] __attribute__((aligned(4096)));
const struct { uint64_t hash; const void *addr; } fx_core_exports_stub[1] = {{0u, 0}};
#define FX_UNIVERSAL_CORE 1
#include "fenestra_boot_control.h"
#include "fenestra_core_port.h"
#include "fenestra_core_runtime.h"
#include "fenestra_extensions.h"
const FxCoreExport fx_core_exports[1] = {{0u, 0}};
const uint32_t fx_core_export_count = 0u;
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }

static uint32_t g_port_allocs;
static uint32_t g_protect_calls;
static uint8_t g_port_blob[16384];
static uint32_t g_port_blob_len;
static uint32_t g_read_pos;
static int g_install_fail;

static FxCardMountState m_mount(void *c) { (void)c; return FX_CARD_MOUNT_READY; }
static uint64_t m_clock(void *c) { (void)c; return 0u; }
static FxResult m_wait(void *c, uint32_t ms) { (void)c; (void)ms; return FX_OK; }
static void *m_alloc(void *c, uint32_t n) {
    (void)c;
    ++g_port_allocs;
    return calloc(1u, n);
}
static void m_free(void *c, void *p) {
    (void)c;
    assert(p != 0 && g_port_allocs > 0u);
    --g_port_allocs;
    free(p);
}
static int32_t m_open(void *c, const char *p, uint32_t m) {
    (void)c; (void)p; (void)m;
    g_read_pos = 0u;
    return 1;
}
static uint32_t m_read(void *c, int32_t fd, void *b, uint32_t m, uint32_t *a) {
    (void)c; (void)fd;
    uint32_t rem = g_read_pos < g_port_blob_len ? (g_port_blob_len - g_read_pos) : 0u;
    uint32_t n = rem < m ? rem : m;
    if (n) memcpy(b, g_port_blob + g_read_pos, n);
    g_read_pos += n;
    *a = n;
    return 0u;
}
static uint32_t m_close(void *c, int32_t fd) { (void)c; (void)fd; return 0u; }
static FxResult m_copy(uint32_t o, const void *d, uint32_t n) { (void)o; (void)d; (void)n; return FX_OK; }
struct FxHookRegistry;
uint32_t fx_hooks_owner_count(const struct FxHookRegistry *h, const FxPlatformOwner *o) { (void)h; (void)o; return 0u; }
static FxResult m_protect(uintptr_t b, uint32_t rx, uint32_t rw) {
    (void)b; (void)rx; (void)rw;
    ++g_protect_calls;
    return FX_OK;
}

static uint32_t g_rt_live;
static void *rt_alloc(uint32_t n, uint32_t f) { (void)f; ++g_rt_live; return calloc(1u, n); }
static void rt_free(void *p) { assert(p && g_rt_live > 0u); --g_rt_live; free(p); }

static void build_valid_port(const uint8_t app[32], const uint8_t abi[32],
                             uint64_t bad_dispatch, uint64_t bad_opt_cb, uint64_t bad_font_off) {
    memset(g_port_blob, 0, sizeof(g_port_blob));
    const uint32_t rx = 8192u, rwf = 0u, rwm = 4096u;
    FxCorePort hdr = {0};
    hdr.magic = FX_CORE_PORT_MAGIC;
    hdr.abi = FX_CORE_PORT_ABI;
    hdr.header_bytes = sizeof(hdr);
    memcpy(hdr.application, app, 32u);
    memcpy(hdr.core_abi, abi, 32u);
    hdr.rx_bytes = rx;
    hdr.rw_file_bytes = rwf;
    hdr.rw_mem_bytes = rwm;
    hdr.install = 256u;
    hdr.attach = 260u;
    hdr.dispatch = bad_dispatch ? bad_dispatch : 264u;
    hdr.services = 512u;

    FxPortServicesV4 svc = {0};
    svc.abi = FX_PORT_SERVICES_ABI;
    svc.bytes = sizeof(svc);
    svc.callbacks.allocate = (void *(*)(uint32_t, uint32_t))(uintptr_t)300u;
    svc.callbacks.release = (void (*)(void *))(uintptr_t)304u;
    svc.callbacks.module_fault = (void (*)(FxPlatformOwner *, FxResult))(uintptr_t)308u;
    svc.callbacks.module_loaded = (uint32_t (*)(const char *))(uintptr_t)312u;
    svc.callbacks.apps_flush_native = (FxResult (*)(void))(uintptr_t)316u;
    svc.callbacks.ui_flush_owner = (FxResult (*)(FxPlatformOwner *))(uintptr_t)320u;
    if (bad_opt_cb)
        svc.callbacks.delay_ms = (int32_t (*)(uint32_t))(uintptr_t)bad_opt_cb;
    svc.hal = (const FxPortHal *)(uintptr_t)4608u;
    svc.board = (const FxPortBoardProfile *)(uintptr_t)5120u;
    svc.display_ui.display = (const FxNativeDisplayProfile *)(uintptr_t)1024u;
    svc.display_ui.ui_dispatch = (const FxNativeUiDispatchProfile *)(uintptr_t)1536u;
    svc.display_ui.font = (const FxNativeFontProfile *)(uintptr_t)(bad_font_off ? bad_font_off : 2048u);
    svc.comm.ptp = (const FxNativePtpProfile *)(uintptr_t)2560u;
    svc.comm.linux_ipc = (const FxNativeLinuxProfile *)(uintptr_t)3072u;
    svc.comm.rtos = (const FxNativeRtosProfile *)(uintptr_t)3584u;
    svc.comm.startup_files = (const FxStartupFileProfile *)(uintptr_t)4096u;
    memcpy(g_port_blob + hdr.services, &svc, sizeof(svc));
    memcpy(g_port_blob, &hdr, sizeof(hdr));

    uint32_t relocs[32];
    uint32_t rc = 0u;
    for (uint32_t i = 0u; i < 4u; ++i)
        relocs[rc++] = (uint32_t)offsetof(FxCorePort, install) + i * 8u;
    /* Relocate mandatory callbacks & profiles in ascending offset order (skip bad_opt_cb if testing raw non-NULL offset!). */
    const uint32_t svc_ptrs[] = {
        (uint32_t)(512u + offsetof(FxPortServicesV4, callbacks.allocate)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, callbacks.release)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, callbacks.module_fault)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, callbacks.module_loaded)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, callbacks.apps_flush_native)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, callbacks.ui_flush_owner)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, hal)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, board)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, display_ui.display)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, display_ui.ui_dispatch)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, display_ui.font)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, comm.ptp)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, comm.linux_ipc)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, comm.rtos)),
        (uint32_t)(512u + offsetof(FxPortServicesV4, comm.startup_files)),
    };
    for (uint32_t i = 0u; i < sizeof(svc_ptrs) / sizeof(svc_ptrs[0]); ++i) {
        if (bad_font_off == UINT64_MAX && svc_ptrs[i] == 512u + offsetof(FxPortServicesV4, display_ui.font))
            continue;
        relocs[rc++] = svc_ptrs[i];
    }
    hdr.reloc_offset = rx;
    hdr.reloc_count = rc;
    memcpy(g_port_blob, &hdr, sizeof(hdr));
    memcpy(g_port_blob + rx, relocs, rc * 4u);
    g_port_blob_len = rx + rc * 4u;
    if (bad_font_off == UINT64_MAX) {
        uint64_t z = 0u;
        memcpy(g_port_blob + 512u + offsetof(FxPortServicesV4, display_ui.font), &z, 8u);
    }
    uint32_t crc = fx_core_port_crc32(g_port_blob, g_port_blob_len);
    memcpy(g_port_blob + 12u, &crc, 4u);
}

int main(void) {
    (void)g_install_fail; (void)rt_alloc; (void)rt_free;
    uint8_t app[32] = {7u}, abi[32];
    fx_core_port_abi_digest(abi);

    /* A. Reloc addend > total_mem (wraparound payload) MUST be rejected by fx_core_port_validate with FX_BOUNDS. */
    build_valid_port(app, abi, 0u, 0u, 0u);
    uint64_t wrap_addend = UINT64_C(0xfffffffffffff000);
    memcpy(g_port_blob + 512u + offsetof(FxPortServicesV4, display_ui.display), &wrap_addend, 8u);
    uint32_t crc = fx_core_port_crc32(g_port_blob, g_port_blob_len);
    memcpy(g_port_blob + 12u, &crc, 4u);
    assert(fx_core_port_validate(g_port_blob, g_port_blob_len, app, abi) == FX_BOUNDS);

    /* B. Unrelocated optional callback (delay_ms = 0x200 raw offset) rejected pre-protect_rx with 0 leaked allocs! */
    const FxCardBootIO io = {
        .mount_state = m_mount, .clock_ms = m_clock, .wait_ms = m_wait,
        .allocate = m_alloc, .release = m_free,
        .files = {.open = m_open, .read = m_read, .close = m_close},
        .missing_file_error = UINT32_C(0x80000010),
    };
    FxCardPayloadBoot boot = {
        .abi = FX_CARD_PAYLOAD_ABI, .bytes = sizeof(boot),
        .io = &io, .target = "P_TEST", .application = app,
        .image_bytes = 4096u, .capacity = FX_CARD_PAYLOAD_CAPACITY, .copy = m_copy,
        .loader_abi = FX_BOOT_LOADER_ABI,
        .loader_flags = FX_CARD_BOOT_FLAG_PIE_DDR,
        .arena_address = FX_CARD_PAYLOAD_ADDRESS,
        .control_address = (uint64_t)(uintptr_t)g_ctrl,
        .alias_address = (uint64_t)(uintptr_t)g_ctrl,
        .boot_drive = (uint32_t)'A',
        .image_base = (uint64_t)(uintptr_t)g_core_img,
        .image_rx_bytes = 4096u,
        .image_mem_bytes = 8192u,
        .protect_rx = m_protect,
    };
    g_port_allocs = 0u;
    g_protect_calls = 0u;
    memset(g_ctrl, 0, sizeof(g_ctrl));
    build_valid_port(app, abi, 0u, 0x200u, 0u);
    fx_universal_core_start(&boot);
    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 20u)) == FX_BOOT_STAGE_PORT_VALIDATE);
    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 24u)) == (uint32_t)FX_INTEGRITY);
    assert(g_protect_calls == 0u);
    assert(g_port_allocs == 0u);

    /* C. Missing mandatory display_ui.font (NULL) rejected pre-protect_rx with 0 leaked allocs! */
    memset(g_ctrl, 0, sizeof(g_ctrl));
    build_valid_port(app, abi, 0u, 0u, UINT64_MAX);
    fx_universal_core_start(&boot);
    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 20u)) == FX_BOOT_STAGE_PORT_VALIDATE);
    assert(atomic_load((_Atomic uint32_t *)(g_ctrl + 24u)) == (uint32_t)FX_INTEGRITY);
    assert(g_protect_calls == 0u);
    assert(g_port_allocs == 0u);

    puts("V3_PORT_VALIDATE_OK");
    return 0;
}
"""
        srcs = [
            "src/core_port.c",
            "src/core_runtime.c",
            "src/card_payload.c",
            "src/platform.c",
            "src/platform_bindings.c",
            "src/platform_ui_store.c",
            "src/platform_ui_snapshot.c",
            "src/platform_ui_events.c",
            "src/binding_store.c",
            "src/module_bus.c",
            "src/module_manager.c",
            "src/native_font.c",
            "src/nor_cpu.c",
            "src/resident.c",
            "src/services.c",
            "src/text_regions.c",
            "src/ui_document.c",
            "src/module.c",
            "src/runtime.c",
            "src/slot_pool.c",
            "src/extensions.c",
            "src/extensions_providers.c",
            "src/extensions_streams.c",
            "src/accounting.c",
            "src/observation.c",
            "src/ptp.c",
            "src/native_call.c",
            "src/stream.c",
            "src/frame_broker.c",
            "src/overlay_service.c",
            "src/overlay_file.c",
            "src/overlay_bulk.c",
            "src/overlay_ranges.c",
            "src/overlay.c",
            "src/hud.c",
            "src/sha256.c",
            "src/memory.c",
        ]
        with tempfile.TemporaryDirectory(prefix="fx-v3-port-", dir=TMP_ROOT) as td:
            d = Path(td)
            (d / "card_boot_profile.h").write_text(
                "#define FX_BOOT_CONTROL_ADDRESS 0x1000u\n#define FX_BOOT_ALIAS_ADDRESS 0x1000u\n"
                "#define FX_BOOT_PROGRESS_ADDRESS 0x1024u\n#define FX_CARD_PAYLOAD_ADDRESS 0x2000u\n"
                "#define FX_BOOT_PAGE 4096u\n",
                encoding="ascii",
            )
            c_path = d / "p.c"
            c_path.write_text(harness, encoding="utf-8", newline="\n")
            out = _compile_and_run_c(
                self, d, "p", c_path, srcs,
                [d, ROOT / "include", ROOT / "src"],
                ["-DFX_UNIVERSAL_CORE=1", "-DFX_CARD_BOOT_HOST_TEST=1"],
            )
            self.assertIn("V3_PORT_VALIDATE_OK", out)

    def test_about_sliding_history_and_linux_notify_failure_and_displaced_guard(self) -> None:
        """Verify R20-02 (>16-page About pagination), R127 (Linux OSCOM notify failure), and displaced PC-rel guard."""
        # 1. Displaced 16B trampoline emitter rejects PC-relative instructions and accepts pure register ops.
        site = next(iter(displaced.SITES["z9-c532"].values()))
        off = site - 0x40160000
        good_img = bytearray(off + 64)
        for k in range(4):
            struct.pack_into("<I", good_img, off + k * 4, 0xD503201F)  # NOP
        for _, s_addr in displaced.SITES["z9-c532"].items():
            s_off = s_addr - 0x40160000
            if s_off + 16 > len(good_img):
                good_img.extend(b"\x00" * (s_off + 32 - len(good_img)))
            for k in range(4):
                struct.pack_into("<I", good_img, s_off + k * 4, 0xD503201F)
        with tempfile.TemporaryDirectory() as td:
            gen = displaced.prepare("z9-c532", bytes(good_img), Path(td))
            self.assertGreater(len(gen), 0)
            for bad_insn in (
                0x10000020,  # ADR x0, #4
                0x90000020,  # ADRP x0, #4096
                0x58000040,  # LDR x0, #8 (literal)
                0x14000004,  # B #16
                0x94000004,  # BL #16
                0x34000040,  # CBZ w0, #8
                0x36000040,  # TBZ w0, #0, #8
                0x54000040,  # B.EQ #8
            ):
                bad_img = bytearray(good_img)
                struct.pack_into("<I", bad_img, off + 4, bad_insn)
                with self.assertRaises(ValueError):
                    displaced.prepare("z9-c532", bytes(bad_img), Path(td))

        # 2. Compiled C verification of R20-02 (>16-page About forward pagination) and R127 (Linux notify != 0).
        harness = r"""
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_about.h"
#include "fenestra_core_runtime.h"
#include "fenestra_native_linux.h"

static FxNativePage *g_cur_page;
static FxAboutState *g_ab_ref;
static _Alignas(8) uint8_t g_modal_obj[0x100];
static uint32_t m_dummy(void *o) { (void)o; return 1u; }
static void *m_cur_page(void) { return g_cur_page; }
static void *m_find_row(uint32_t id, void *rows) {
    (void)rows;
    memset(g_modal_obj, 0, sizeof(g_modal_obj));
    uint32_t *w = (uint32_t *)(void *)g_modal_obj;
    w[0] = id;
    w[2] = 4007u;
    w[3] = 2u;
    uintptr_t dtor = (uintptr_t)m_dummy;
    memcpy(g_modal_obj + 0x58u, &dtor, sizeof(dtor));
    int16_t b[4] = {0, 0, 240, 48}; /* ~2 lines per page -> >20 pages */
    memcpy(g_modal_obj + 0xd0u, b, sizeof(b));
    return g_modal_obj;
}
static uint32_t m_rel_txt(void *o) { (void)o; return 1u; }
static void m_dirty(void *o, uint32_t v) { (void)o; (void)v; }
static uint32_t m_measure(void *o, int16_t sz[2]) {
    (void)o;
    uint32_t lines = 1u, col = 0u, max_col = 0u;
    for (uint32_t i = 0u; i < g_ab_ref->work.units; ++i) {
        if (g_ab_ref->work.text[i] == '\n') { if (col > max_col) max_col = col; col = 0u; ++lines; }
        else ++col;
    }
    if (col > max_col) max_col = col;
    sz[0] = (int16_t)(max_col * 8u);
    sz[1] = (int16_t)(lines * 20u);
    return 1u;
}
static void m_bounds(void *o, int16_t b[4]) { (void)o; b[0] = 0; b[1] = 0; b[2] = 240; b[3] = 48; }
void fx_rtos_revoke(void) {}
FxResult fx_platform_module_transfer(FxPlatformOwner *o, uint64_t r, void *l, uint32_t b, uint32_t w) {
    (void)o; (void)r; (void)l; (void)b; (void)w; return FX_CAPABILITY;
}

/* Minimal Linux bridge test environment for R127 notify() failure check. */
static FxLinuxBridge g_lx;
static FxPtp g_ptp;
static volatile uint8_t g_usb_ready = 1u;
static volatile uint64_t g_usb_addr = 1u;
static volatile uint32_t g_usb_state = 2u;
static _Alignas(64) uint8_t g_pool[0x20000];
static _Atomic uintptr_t g_usb_chan;
static volatile uintptr_t g_usb_base;
static int32_t g_notify_rc;
static uint32_t g_alloc_live;

static FxLinuxBridge *lx_state(void) { return &g_lx; }
static FxPtp *lx_ptp(void) { return &g_ptp; }
static uint32_t lx_send(uint32_t op, const uint8_t *m) { (void)op; (void)m; return 0u; }
static uint8_t *lx_alloc(uint32_t n) {
    assert(n <= 4096u);
    ++g_alloc_live;
    return g_pool + 0x4000u;
}
static void lx_free(void *p) { (void)p; assert(g_alloc_live > 0u); --g_alloc_live; }
static int32_t lx_offset(const void *p) { return (int32_t)((const uint8_t *)p - g_pool); }
static int32_t lx_try_lock(void *l) { (void)l; return 0; }
static int32_t lx_unlock(void *l) { (void)l; return 0; }
static int32_t lx_enqueue(uintptr_t q, const void *m, uint32_t f) { (void)q; (void)m; (void)f; return 0; }
static int32_t lx_notify(uintptr_t q) { (void)q; return g_notify_rc; }

static FxNativeDisplayProfile g_disp_prof = {.ram_begin = 0u, .ram_end = UINT64_C(0xffffffffffff)};
static FxNativeLinuxProfile g_linux_prof = {
    lx_state, lx_ptp, &g_usb_ready, &g_usb_addr, &g_usb_state, &g_usb_chan, &g_usb_base,
    0u, 0u, 0x1f000u, "FXL3", lx_send, lx_alloc, lx_free, lx_offset,
    lx_try_lock, lx_unlock, lx_enqueue, lx_notify, 4u, 0u
};
static FxPortServicesV4 g_test_svc = {
    .display_ui = {.display = &g_disp_prof},
    .comm = {.linux_ipc = &g_linux_prof},
};
const FxPortServicesV4 *fx_core_services(void) { return &g_test_svc; }

int main(void) {
    /* A. R20-02: About reader advances smoothly across >20 pages via real fx_about_reader_refresh! */
    FxAboutState *ab = (FxAboutState *)calloc(1u, sizeof(*ab));
    assert(ab != 0);
    g_ab_ref = ab;
    static uint8_t dlg_hdr[340], par_hdr[340];
    uint32_t bg = 30u, fg = 31u;
    memcpy(dlg_hdr + 4u, &bg, 4u);
    memcpy(dlg_hdr + 72u, &fg, 4u);
    static FxNativeRow par_row, dlg_rows[2];
    static FxNativeEvent nav[6] = {{0x297u,0,0,0},{0x298u,0,0,0},{0x29du,0,0,0},{0x2b1u,0,0,0},{0x2c0u,0,0,0},{0x3cau,0,0,0}};
    FxNativeDescriptor par_desc = {0x80000001u, 0u, (uintptr_t)par_hdr, (uintptr_t)&par_row, 0u, 1u, {0}};
    FxNativePage par_page = {.identity = (FX_NATIVE_FENESTRA_PAGE << 16) | 2u, .descriptor = (uintptr_t)&par_desc};
    FxNativeDescriptor dlg_desc = {0x80000008u, 0u, (uintptr_t)dlg_hdr, (uintptr_t)dlg_rows, 0u, 2u, {0}};
    FxNativeDialogStyle dialog = {&dlg_desc, dlg_rows, 340u, 2u};
    FxNativeMenuProfile prof = {&par_page, &par_row, nav, 0x3cau, 0x297u, {0x298u,0x29du,0x2b1u,0x2c0u}, 0x7fffu, FX_NATIVE_FENESTRA_PAGE};
    FxNativeUiReaderProfile rprof = {
        { (uintptr_t)m_cur_page, (uintptr_t)m_find_row, (uintptr_t)m_rel_txt,
          (uintptr_t)m_dirty, (uintptr_t)m_dummy, (uintptr_t)m_dummy, 0x4fc0u },
        (uintptr_t)m_measure, (uintptr_t)m_bounds, 720u, 480u
    };
    uintptr_t acts[6] = {(uintptr_t)m_dummy,(uintptr_t)m_dummy,(uintptr_t)m_dummy,(uintptr_t)m_dummy,(uintptr_t)m_dummy,(uintptr_t)m_dummy};
    uintptr_t cbs[5] = {(uintptr_t)m_dummy,(uintptr_t)m_dummy,(uintptr_t)m_dummy,(uintptr_t)m_dummy,(uintptr_t)m_dummy};
    assert(fx_about_build_pages(ab, &prof, &dialog, &rprof, 4000u, 3900u, 3901u, 3902u,
                                acts, (uintptr_t)m_dummy, (uintptr_t)m_dummy, cbs, cbs) == FX_OK);
    static _Alignas(8) uint8_t fake_surface[0x100];
    ab->reader.page.surface = (uintptr_t)fake_surface;
    g_cur_page = &ab->reader.page;
    fx_about_select_doc(ab, FX_ABOUT_DOC_LICENSE, "Nikon ZR", "1.10", 0x00010110u);
    /* Append extra lines so doc requires >22 pages at 2 lines/page! */
    uint32_t pos = ab->doc_bytes;
    for (uint32_t ln = 0u; ln < 40u && pos + 20u < sizeof(ab->doc_buf); ++ln)
        pos += (uint32_t)snprintf(ab->doc_buf + pos, sizeof(ab->doc_buf) - pos, "Line-%02u-pagination\n", ln);
    ab->doc_bytes = pos;
    assert(fx_about_reader_refresh(ab, &rprof) == FX_OK);
    uint32_t steps = 0u;
    while (fx_about_reader_enabled(ab, 1u) && steps < 64u) {
        uint32_t prev_off = ab->offset;
        assert(fx_about_reader_step(ab, 1u) == 1);
        assert(fx_about_reader_refresh(ab, &rprof) == FX_OK);
        assert(ab->offset > prev_off);
        assert(ab->history_len <= FX_ABOUT_HISTORY_MAX);
        assert(ab->history[ab->history_len - 1u] == prev_off);
        ++steps;
    }
    assert(steps > FX_ABOUT_HISTORY_MAX + 3u);
    assert(ab->next == ab->doc_bytes);
    /* Walk back FX_ABOUT_HISTORY_MAX pages cleanly! */
    for (uint32_t b = 0u; b < FX_ABOUT_HISTORY_MAX; ++b) {
        assert(fx_about_reader_enabled(ab, 0u) == 1);
        assert(fx_about_reader_step(ab, 0u) == 1);
        assert(fx_about_reader_refresh(ab, &rprof) == FX_OK);
    }
    assert(ab->history_len == 0u);
    free(ab);

    /* B. R127: OSCOM notify(queue) returning -0x11 clears command_running, returns FX_PTP_BUSY, and does NOT double-free queued input. */
    g_linux_prof.pool = (uintptr_t)g_pool;
    g_linux_prof.queue_block_end = (uintptr_t)(g_pool + sizeof(g_pool));
    uintptr_t queue_addr = (uintptr_t)(g_pool + 0x1000u);
    uintptr_t block_addr = (uintptr_t)(g_pool + 0x2000u);
    *(uintptr_t *)(queue_addr + 8u) = block_addr;
    g_usb_base = queue_addr;
    atomic_store(&g_ptp.enabled, 1u);
    atomic_store(&g_ptp.backend_session, 1u);
    atomic_store(&g_ptp.generation, 1u);
    static _Alignas(64) uint8_t shared_mem[FX_LINUX_SHARED_BYTES];
    memset(shared_mem, 0, sizeof(shared_mem));
    g_lx.hooked = 1u;
    g_lx.shared = shared_mem;
    g_lx.session = 1u;
    g_lx.generation = 1u;
    fx_linux_tick(1u, 1u, 1);

    g_notify_rc = -0x11;
    g_alloc_live = 0u;
    uint8_t req[8] = {2u, 0u, 0u, 0u, 'e', 'c', 'h', 'o'};
    uint8_t out[64] = {0};
    uint32_t out_n = sizeof(out);
    uint32_t lrc = fx_linux_request(req, sizeof(req), out, &out_n);
    assert(lrc == FX_PTP_BUSY);
    assert(atomic_load(&g_lx.command_running) == 0u);
    /* Queued ring owns input once enqueue == 0, so release() must NOT have been called! */
    assert(g_alloc_live == 1u);

    puts("V3_ROM_CONTRACTS_OK");
    return 0;
}
"""
        srcs = [
            "src/native_linux.c",
            "src/transfers.c",
            "src/accounting.c",
            "src/ptp.c",
            "src/native_menu.c",
            "src/native_title.c",
            "src/text_page.c",
            "src/scene.c",
            "src/memory.c",
        ]
        with tempfile.TemporaryDirectory(prefix="fx-v3-rom-", dir=TMP_ROOT) as td:
            d = Path(td)
            (d / "native_translation_impl.h").write_text(
                "#ifndef FX_TEST_XLA_H\n#define FX_TEST_XLA_H\n#include <stdint.h>\n"
                "#define FX_TRANSLATE_EL1_READ 0u\n#define FX_TRANSLATE_EL1_WRITE 1u\n"
                "static inline uint64_t fx_translation_probe(uintptr_t va, uint32_t w) {\n"
                "    (void)w; return ((uint64_t)0xffu << 56) | ((uint64_t)va & UINT64_C(0x0000fffffffff000));\n"
                "}\n#endif\n",
                encoding="ascii",
            )
            c_path = d / "rom.c"
            c_path.write_text(harness, encoding="utf-8", newline="\n")
            out = _compile_and_run_c(
                self, d, "rom", c_path, srcs,
                [d, ROOT / "include", ROOT / "src"],
                ["-DFX_UNIVERSAL_CORE=1"],
            )
            self.assertIn("V3_ROM_CONTRACTS_OK", out)

    def test_port_setup_template_row_skips_prepended_fenestra_and_apps_rows(self) -> None:
        """Verify fx_port_setup_template_row(&s) selects stock Setup row (+2) across all 5 registered targets."""
        harness = r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "platform_port_profile.h"
#include "port_state.h"

static FxPortBoardProfile g_board = {
    .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT,
    .setup_template_row_index = FX_PORT_SETUP_TEMPLATE_ROW_INDEX,
};
static FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = sizeof(g_svc),
    .board = &g_board,
};
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }

int main(void) {
    static FxPortState s;
    memset(&s, 0, sizeof(s));
    /* Simulate fx_port_try_install_menu layout: rows[0]=Fenestra, rows[1]=Apps, rows[2..]=stock Setup rows. */
    const uint32_t fenestra_cb = 0x40199901u;
    const uint32_t apps_cb = 0x40199902u;
    s.rows[0].word[1] = 0x1001u;
    s.rows[0].word[4] = fenestra_cb;
    s.rows[1].word[1] = 0x1002u;
    s.rows[1].word[4] = apps_cb;
    for (uint32_t i = 0u; i < FX_PORT_SETUP_STOCK_ROW_COUNT; ++i) {
        s.rows[i + 2u].word[1] = 0xffffu;
        s.rows[i + 2u].word[4] = 0x40550000u + i * 4u;
    }
    const FxNativeRow *tpl = fx_port_setup_template_row(&s);
    assert(tpl == &s.rows[FX_PORT_SETUP_TEMPLATE_ROW_INDEX + 2u]);
    assert(tpl->word[1] == 0xffffu);
    assert(tpl->word[4] == 0x40550000u + FX_PORT_SETUP_TEMPLATE_ROW_INDEX * 4u);
    assert(tpl->word[4] != fenestra_cb && tpl->word[4] != apps_cb);
    puts("SETUP_TPL_ROW_OK");
    return 0;
}
"""
        cam_map = {
            "zr-c110": "zr_c110",
            "zr-c200": "zr_c110",
            "z9-c532": "z9_c532",
            "z9-c533": "z9_c532",
            "z63-c201": "z63_c201",
        }
        for target, prof in PROFILES.items():
            cam = cam_map[target]
            with tempfile.TemporaryDirectory(prefix=f"fx-v3-tpl-{target}-", dir=TMP_ROOT) as td:
                d = Path(td)
                rename_addr = prof["functions"]["camera.card.rename"]
                hdr_lines = [
                    "#ifndef FX_PLATFORM_PORT_PROFILE_H",
                    "#define FX_PLATFORM_PORT_PROFILE_H",
                    f'#define FX_TARGET_MODEL "{prof["model"]}"',
                    f'#define FX_TARGET_VERSION "{prof["version"]}"',
                    "#define FX_TARGET_RECORD_IDENTITY 0x00010100u",
                    "#define FX_PORT_DDR_MIN UINT64_C(0xa00000000)",
                    "#define FX_PORT_DDR_MAX UINT64_C(0xa40000000)",
                    f"#define FX_PORT_CARD_RENAME UINT64_C({rename_addr:#x})",
                ]
                for k, v in sorted(prof.get("port", {}).items()):
                    if v >= 0x40000000:
                        hdr_lines.append(f"#define FX_PORT_{k} UINT64_C({v:#x})")
                    else:
                        hdr_lines.append(f"#define FX_PORT_{k} {v}u")
                hdr_lines.append("#endif\n")
                (d / "platform_port_profile.h").write_text("\n".join(hdr_lines), encoding="ascii")
                c_path = d / "tpl.c"
                c_path.write_text(harness, encoding="utf-8", newline="\n")
                out = _compile_and_run_c(
                    self, d, f"tpl_{target.replace('-', '_')}", c_path, ["src/memory.c"],
                    [d, ROOT / "src/platform" / cam, ROOT / "src/platform/common", ROOT / "include", ROOT / "src"],
                    [],
                )
                self.assertIn("SETUP_TPL_ROW_OK", out)

    def test_cold_xip_guarded_mmu_route_migration_qemu_el1(self) -> None:
        """Production src/card_port_install.c (NO FX_PORT_INSTALL_TEST) on real AArch64 EL1 QEMU MMU (#123)."""
        ensure_qemu_ready(self)
        clang = _require_or_skip(self, shutil.which("clang"), "clang required for AArch64 QEMU EL1 build")
        lld = _require_or_skip(self, shutil.which("ld.lld"), "ld.lld required for AArch64 QEMU EL1 build")
        start_s = r"""
.section .text.boot, "ax"
.global _start
.global el1_vectors
.global gate_pop_unmap
.global gate_pop_map
.global gate_pop_protect
.global gate_pop_normal
_start:
    ldr x1, =el1_vectors
    msr vbar_el1, x1
    isb
    ldr x1, =__bss_start
    ldr x2, =__bss_end
1:  cmp x1, x2
    b.hs 2f
    str xzr, [x1], #8
    b 1b
2:  ldr x1, =stack_top
    mov sp, x1
    bl kernel_main
3:  wfi
    b 3b
.section .bss.boot_stack, "aw", %nobits
.balign 16
    .space 32768
stack_top:
.section .text.boot, "ax"
gate_pop_unmap:
    ldp x16, x17, [sp], #16
    adrp x16, fx_card_port_phase
    ldr w16, [x16, :lo12:fx_card_port_phase]
    cbz w16, 1f
    mov x0, #0x101
    ret
1:  b emu_ctx_unmap
gate_pop_map:
    ldp x16, x17, [sp], #16
    mov x0, #0x102
    ret
gate_pop_protect:
    ldp x16, x17, [sp], #16
    mov x0, #0x103
    ret
gate_pop_normal:
    ldp x16, x17, [sp], #16
    mov x0, #0x104
    ret
.balign 2048
el1_vectors:
.macro vec_e id
.balign 128
    mov x0, #\id
    mrs x1, esr_el1
    mrs x2, elr_el1
    mrs x3, far_el1
    b el1_abort_handler
.endm
.rept 16
    vec_e 0
.endr
"""
        profile_h = r"""
#ifndef CARD_BOOT_PROFILE_H
#define CARD_BOOT_PROFILE_H
#include <stdint.h>
#define FX_BOOT_DDR_MIN UINT64_C(0x42000000)
#define FX_BOOT_DDR_MAX UINT64_C(0x48000000)
#define FX_BOOT_CONTROL_ADDRESS 0x401ff000
#define FX_BOOT_ALIAS_ADDRESS   0x70000000
#define FX_BOOT_DRIVE           'A'
#define FX_BOOT_TARGET          "P_QEMU"
#define FX_BOOT_PAYLOAD_PATH    "A:\\FENESTRA\\BOOT.BIN"
#define FX_BOOT_DELAY           0x40173800
#define FX_BOOT_TASK_CREATE     0x40173800
#define FX_BOOT_TASK_RESUME     0x40173800
#define FX_BOOT_ALLOCATE        0x40173840
#define FX_BOOT_FREE            0x40173880
#define FX_BOOT_OPEN            0x40173800
#define FX_BOOT_READ            0x40173800
#define FX_BOOT_CLOSE           0x40173800
#define FX_BOOT_DRIVE_INDEX     0x40173800
#define FX_BOOT_DRIVE_STATUS    0x40173800
#define FX_BOOT_MAP             0x4016eb68
#define FX_BOOT_UNMAP           0x4016eba0
#define FX_BOOT_ATTRIBUTES      0x4016f0f4
#define FX_BOOT_INVALIDATE_ALL  0x4016f1d0
#define FX_BOOT_CTX_UNMAP       0x40172380
#define FX_BOOT_CTX_MAP         0x40172b88
#define FX_BOOT_CTX_PROTECT     0x401731c0
#define FX_BOOT_CTX_ATTRIBUTES  0x40173600
#define FX_BOOT_MMU_CONTEXT     0x42400000
static const uint8_t fx_boot_application_sha[32] = {0};
#endif
"""
        routes_h = r"""
extern const FxPortRoute fx_card_port_routes[4];
"""
        kernel_c = r"""
#include "card_boot_profile.h"
#include "card_boot_native.h"
#include "fenestra_port_services.h"
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"
#include <stdatomic.h>
#include <stdint.h>

extern void gate_pop_unmap(void);
extern void gate_pop_map(void);
extern void gate_pop_protect(void);
extern void gate_pop_normal(void);

_Atomic uint32_t fx_card_port_phase = 0u;
FxResult fx_card_port_install(const FxCardPayloadBoot *boot);
FxResult fx_port_card_port_attach(void) { return FX_OK; }

static const FxPortRoute g_routes[4] = {
    { (uint64_t)(uintptr_t)gate_pop_unmap,   FX_BOOT_CTX_UNMAP,   UINT32_C(0xd503201f), 0u, 0u },
    { (uint64_t)(uintptr_t)gate_pop_map,     FX_BOOT_CTX_MAP,     UINT32_C(0xd503201f), 0u, 0u },
    { (uint64_t)(uintptr_t)gate_pop_protect, FX_BOOT_CTX_PROTECT, UINT32_C(0xd503201f), 0u, 0u },
    { (uint64_t)(uintptr_t)gate_pop_normal,  0x40180100u,         UINT32_C(0xd503201f), 0u, 0u },
};
static const FxPortInstallSpec g_install_spec = {
    .routes = g_routes,
    .route_count = 4u,
    .max_drive_index = 7u,
    .phase_word = &fx_card_port_phase,
    .ddr_min = FX_BOOT_DDR_MIN,
    .ddr_max = FX_BOOT_DDR_MAX,
    .control_address = FX_BOOT_CONTROL_ADDRESS,
    .alias_address = FX_BOOT_ALIAS_ADDRESS,
    .alias_slot_address = FX_BOOT_CONTROL_ADDRESS + 40u,
    .progress_address = FX_BOOT_CONTROL_ADDRESS + 36u,
    .mmu_context = FX_BOOT_MMU_CONTEXT,
    .ctx_map = FX_BOOT_CTX_MAP,
    .ctx_unmap = FX_BOOT_CTX_UNMAP,
    .ctx_protect = FX_BOOT_CTX_PROTECT,
    .ctx_attributes = FX_BOOT_CTX_ATTRIBUTES,
    .boot_map = FX_BOOT_MAP,
    .boot_unmap = FX_BOOT_UNMAP,
    .boot_attributes = FX_BOOT_ATTRIBUTES,
    .invalidate_all = FX_BOOT_INVALIDATE_ALL,
    .drive_index = FX_BOOT_DRIVE_INDEX,
    .drive_status = FX_BOOT_DRIVE_STATUS,
    .heap_allocate = FX_BOOT_ALLOCATE,
    .heap_release = FX_BOOT_FREE,
    .task_delay = FX_BOOT_DELAY,
    .boot_drive = (uint32_t)'A',
};
static const FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = sizeof(g_svc),
    .install = &g_install_spec,
};
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }

uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *a, FxNativeMmuContext *b) {
    (void)s; (void)a; (void)b; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*s)(void *), FxNativeMmuContext *a, const FxNativeMmuContext *b) {
    (void)t; (void)s; (void)a; (void)b; return 0;
}

static volatile uint32_t *const UART0 = (volatile uint32_t *)0x09000000u;
static void uart_puts(const char *s) { while (*s) *UART0 = (uint32_t)(uint8_t)*s++; }
static void uart_hex(uint64_t v) {
    static const char hx[] = "0123456789abcdef";
    uart_puts("0x");
    for (int i = 60; i >= 0; i -= 4) *UART0 = (uint32_t)hx[(v >> i) & 0xfu];
}
static void shutdown_qemu(void) {
    __asm__ volatile("ldr x0, =0x84000008\nhvc #0\n" ::: "x0");
    for (;;) __asm__ volatile("wfi");
}
static void fail(const char *tag, uint64_t val) {
    uart_puts("XIP_EL1_FAIL:"); uart_puts(tag); uart_puts("="); uart_hex(val); uart_puts("\n");
    shutdown_qemu();
}
void el1_abort_handler(uint64_t id, uint64_t esr, uint64_t elr, uint64_t far) {
    uart_puts("XIP_EL1_ABORT id="); uart_hex(id); uart_puts(" esr="); uart_hex(esr);
    uart_puts(" elr="); uart_hex(elr); uart_puts(" far="); uart_hex(far); uart_puts("\n");
    shutdown_qemu();
}

__attribute__((aligned(4096))) static uint64_t g_l1_a[512];
__attribute__((aligned(4096))) static uint64_t g_l1_b[512];
__attribute__((aligned(4096))) static uint64_t g_l2_a[512];
__attribute__((aligned(4096))) static uint64_t g_l2_b[512];
__attribute__((aligned(4096))) static uint64_t g_l3_rom_a[512];
__attribute__((aligned(4096))) static uint64_t g_l3_rom_b[512];
__attribute__((aligned(4096))) static uint64_t g_l3_alias_a[512];
__attribute__((aligned(4096))) static uint64_t g_l3_alias_b[512];
__attribute__((aligned(4096))) static uint8_t g_ctrl_ddr[4096];
__attribute__((aligned(4096))) static uint8_t g_arena_ddr[4096];
__attribute__((aligned(4096))) static uint8_t g_heap[64u * 4096u];
static uint32_t g_heap_off = 0u;

static void *ddr_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    uint32_t n = (bytes + 63u) & ~63u;
    if (g_heap_off + n > sizeof(g_heap)) return 0;
    void *p = &g_heap[g_heap_off];
    g_heap_off += n;
    return p;
}
static void ddr_free(void *p) { (void)p; }
static void inv_all(void) { __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory"); }

static uint64_t *l3_slot_for(uintptr_t root, uint64_t va) {
    int is_b = (root == (uintptr_t)g_l1_b);
    if (va >= 0x40000000u && va < 0x40200000u)
        return &(is_b ? g_l3_rom_b : g_l3_rom_a)[(va - 0x40000000u) >> 12u];
    if (va >= 0x70000000u && va < 0x70200000u)
        return &(is_b ? g_l3_alias_b : g_l3_alias_a)[(va - 0x70000000u) >> 12u];
    return 0;
}
static int32_t emu_ctx_attr(FxNativeMmuContext *v, uint64_t va, uint32_t *out, int32_t fl) {
    (void)v; (void)fl;
    if (!out) return -1;
    if (va >= FX_BOOT_DDR_MIN && va < FX_BOOT_DDR_MAX) { *out = 0x100u; return 0; }
    uint64_t *pte = l3_slot_for(v->root, va);
    if (!pte || ((*pte) & 3u) != 3u) return -26;
    uint32_t ro = ((*pte) & (UINT64_C(1) << 7u)) ? 1u : 0u;
    uint32_t ex = ((*pte) & (UINT64_C(1) << 53u)) ? 0u : 2u;
    *out = 0x100u | ro | ex;
    return 0;
}
int32_t emu_ctx_unmap(FxNativeMmuContext *v, uint64_t va, uint64_t len, uint32_t f, int32_t fl) {
    (void)f; (void)fl;
    for (uint64_t off = 0u; off < len; off += 4096u) {
        uint64_t *pte = l3_slot_for(v->root, va + off);
        if (!pte) return -1;
        fx_native_mmu_write_pte_locked(pte, 0u);
    }
    return 0;
}
static int32_t emu_ctx_map(FxNativeMmuContext *v, uint64_t va, uint64_t len, uint64_t pa,
                           uint32_t mode, uint32_t dev, int32_t fl) {
    (void)dev; (void)fl;
    uint64_t attrs = (UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 54u);
    if (mode & 1u) attrs |= (UINT64_C(1) << 7u);
    if (!(mode & 2u)) attrs |= (UINT64_C(1) << 53u);
    for (uint64_t off = 0u; off < len; off += 4096u) {
        uint64_t *pte = l3_slot_for(v->root, va + off);
        if (!pte) return -1;
        fx_native_mmu_write_pte_locked(pte, ((pa + off) & FX_MMU_PA_MASK) | attrs | 3u);
    }
    return 0;
}
static int32_t emu_ctx_protect(FxNativeMmuContext *v, uint64_t va, uint64_t len,
                               uint32_t mode, uint32_t u, int32_t fl) {
    (void)v; (void)va; (void)len; (void)mode; (void)u; (void)fl;
    return 0;
}
static FxResult copy_veneers(uint32_t off, const void *data, uint32_t bytes) {
    if (off + bytes > sizeof(g_arena_ddr)) return FX_BOUNDS;
    memcpy(g_arena_ddr + off, data, bytes);
    fx_card_boot_clean((uintptr_t)(g_arena_ddr + off), bytes);
    fx_card_boot_sync_instructions();
    return FX_OK;
}

/* Emit a 4-word trampoline at XIP VA: nop (route->before); ldr x16, .+8; br x16; .quad target */
static void emit_xip_tramp(uintptr_t site, void *target) {
    uint32_t *w = (uint32_t *)site;
    w[0] = UINT32_C(0xd503201f); /* nop (matches route->before) */
    w[1] = UINT32_C(0x58000070); /* ldr x16, [pc, #12] -> w[4..5] */
    w[2] = UINT32_C(0xd61f0200); /* br x16 */
    w[3] = UINT32_C(0xd503201f); /* nop */
    uint64_t tgt = (uint64_t)(uintptr_t)target;
    w[4] = (uint32_t)(tgt & UINT32_C(0xffffffff));
    w[5] = (uint32_t)(tgt >> 32u);
}

void kernel_main(void) {
    /* Place real AArch64 stubs on XIP pages 0x4016f000, 0x40172000, 0x40173000, 0x40180000 BEFORE MMU on. */
    emit_xip_tramp(FX_BOOT_INVALIDATE_ALL, (void *)(uintptr_t)inv_all);
    emit_xip_tramp(FX_BOOT_CTX_UNMAP,      (void *)(uintptr_t)emu_ctx_unmap);
    emit_xip_tramp(FX_BOOT_CTX_MAP,        (void *)(uintptr_t)emu_ctx_map);
    emit_xip_tramp(FX_BOOT_CTX_PROTECT,    (void *)(uintptr_t)emu_ctx_protect);
    emit_xip_tramp(FX_BOOT_CTX_ATTRIBUTES, (void *)(uintptr_t)emu_ctx_attr);
    emit_xip_tramp(FX_BOOT_ALLOCATE,       (void *)(uintptr_t)ddr_alloc);
    emit_xip_tramp(FX_BOOT_FREE,           (void *)(uintptr_t)ddr_free);
    emit_xip_tramp(0x40180100u,            (void *)(uintptr_t)inv_all);

    /* Build TWO distinct 39-bit L1->L2->L3 page-table roots (primary + private root) in DDR! */
    uint64_t dev_attr  = (UINT64_C(1) << 2u) | (UINT64_C(1) << 10u) | (UINT64_C(3) << 53u);
    uint64_t ddr_rw    = (UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 54u);
    uint64_t xip_rx    = (UINT64_C(2) << 2u) | (UINT64_C(0) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 7u) | (UINT64_C(1) << 54u);
    uint64_t ddr_rx    = (UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 7u) | (UINT64_C(1) << 54u);

    g_l1_a[0] = dev_attr | 1u;
    g_l1_b[0] = dev_attr | 1u;
    g_l1_a[1] = ((uint64_t)(uintptr_t)g_l2_a) | 3u;
    g_l1_b[1] = ((uint64_t)(uintptr_t)g_l2_b) | 3u;
    for (uint32_t i = 0u; i < 512u; ++i) {
        uint64_t pa = UINT64_C(0x40000000) + ((uint64_t)i << 21u);
        g_l2_a[i] = ddr_rw | pa | 1u;
        g_l2_b[i] = ddr_rw | pa | 1u;
    }
    /* L2[0] = [0x40000000, 0x40200000) split to 4 KiB L3 pages (exact post-Frozen-Loader state!). */
    g_l2_a[0] = ((uint64_t)(uintptr_t)g_l3_rom_a) | 3u;
    g_l2_b[0] = ((uint64_t)(uintptr_t)g_l3_rom_b) | 3u;
    /* L2[0x180] = [0x70000000, 0x70200000) alias window, initially unmapped L3 entries! */
    g_l2_a[0x180] = ((uint64_t)(uintptr_t)g_l3_alias_a) | 3u;
    g_l2_b[0x180] = ((uint64_t)(uintptr_t)g_l3_alias_b) | 3u;
    for (uint32_t p = 0u; p < 512u; ++p) {
        uint64_t pa = UINT64_C(0x40000000) + ((uint64_t)p << 12u);
        g_l3_rom_a[p] = xip_rx | pa | 3u;
        g_l3_rom_b[p] = xip_rx | pa | 3u;
        g_l3_alias_a[p] = 0u;
        g_l3_alias_b[p] = 0u;
    }
    /* Map 0x401ff000 (control) and 0x401a0000 (arena) to DDR RO/RX, just as Frozen Loader does. */
    g_l3_rom_a[(0x401ff000u - 0x40000000u) >> 12u] = ddr_rx | (uint64_t)(uintptr_t)g_ctrl_ddr | 3u;
    g_l3_rom_b[(0x401ff000u - 0x40000000u) >> 12u] = ddr_rx | (uint64_t)(uintptr_t)g_ctrl_ddr | 3u;
    g_l3_rom_a[(0x401a0000u - 0x40000000u) >> 12u] = ddr_rx | (uint64_t)(uintptr_t)g_arena_ddr | 3u;
    g_l3_rom_b[(0x401a0000u - 0x40000000u) >> 12u] = ddr_rx | (uint64_t)(uintptr_t)g_arena_ddr | 3u;

    /* Populate FxNativeMmuContext at FX_BOOT_MMU_CONTEXT with private_roots=1 (2 distinct roots!). */
    FxNativeMmuContext *mmu = (FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    memset(mmu, 0, sizeof(*mmu));
    mmu->root = (uintptr_t)g_l1_a;
    mmu->physical_root = (uint64_t)(uintptr_t)g_l1_a;
    mmu->private_roots = 1u;
    mmu->roots[0] = (uintptr_t)g_l1_b;
    mmu->roots[1] = (uintptr_t)g_l1_b;
    mmu->roots[2] = (uintptr_t)g_l1_a;

    /* MAIR: idx0=0xff (WBWA DDR), idx1=0x04 (Device), idx2=0x44 (NC XIP). Enable EL1 MMU! */
    uint64_t mair = UINT64_C(0x00000000004404ff);
    uint64_t tcr  = UINT64_C(25) | (UINT64_C(1) << 8u) | (UINT64_C(1) << 10u) |
                    (UINT64_C(3) << 12u) | (UINT64_C(1) << 23u) | (UINT64_C(2) << 32u);
    __asm__ volatile(
        "msr mair_el1, %0\n msr tcr_el1, %1\n msr ttbr0_el1, %2\n isb\n"
        "tlbi vmalle1is\n dsb sy\n isb\n"
        "mrs x9, sctlr_el1\n orr x9, x9, #(1 << 0)\n orr x9, x9, #(1 << 2)\n orr x9, x9, #(1 << 12)\n"
        "msr sctlr_el1, x9\n isb\n"
        :: "r"(mair), "r"(tcr), "r"((uint64_t)(uintptr_t)g_l1_a) : "x9", "memory");

    /* Confirm pre-install state: 0x40172000 and 0x40173000 are genuinely cold XIP (< FX_BOOT_DDR_MIN)! */
    uint64_t pre72 = fx_translation_probe(0x40172000u, FX_TRANSLATE_EL1_READ);
    uint64_t pre73 = fx_translation_probe(0x40173000u, FX_TRANSLATE_EL1_READ);
    if ((pre72 & 1u) || (pre72 & FX_MMU_PA_MASK) != 0x40172000u) fail("pre72", pre72);
    if ((pre73 & 1u) || (pre73 & FX_MMU_PA_MASK) != 0x40173000u) fail("pre73", pre73);

    /* Confirm raw fx_card_boot_ensure_ddr_copy STILL refuses 0x40172000 (proves frozen loader unchanged!). */
    if (fx_card_boot_ensure_ddr_copy(0x40172000u, FX_BOOT_PAGE, 1u) != FX_CAPABILITY)
        fail("expected_frozen_refusal", 1u);

    /* Run UNMODIFIED production fx_card_port_install()! */
    FxCardPayloadBoot boot = {0};
    boot.abi = FX_CARD_PAYLOAD_ABI;
    boot.bytes = sizeof(boot);
    boot.capacity = sizeof(g_arena_ddr);
    boot.copy = copy_veneers;
    boot.arena_address = 0x401a0000u;
    boot.control_address = FX_BOOT_CONTROL_ADDRESS;
    boot.alias_address = FX_BOOT_ALIAS_ADDRESS;
    FxResult rc = fx_card_port_install(&boot);
    if (rc != FX_OK) fail("port_install_rc", (uint64_t)rc);

    /* Verify ALL 3 XIP route pages (0x40172000, 0x40173000, 0x40180000) migrated to DDR RO+RX in BOTH roots! */
    const uintptr_t pages[3] = { 0x40172000u, 0x40173000u, 0x40180000u };
    for (uint32_t i = 0u; i < 3u; ++i) {
        uint64_t r = fx_translation_probe(pages[i], FX_TRANSLATE_EL1_READ);
        uint64_t w = fx_translation_probe(pages[i], FX_TRANSLATE_EL1_WRITE);
        uint64_t pa = r & FX_MMU_PA_MASK;
        if ((r & 1u) || pa < FX_BOOT_DDR_MIN || pa >= FX_BOOT_DDR_MAX) fail("post_ddr_pa", pa);
        if (!(w & 1u)) fail("post_ro_expected", pages[i]);
        uint64_t pte_a = g_l3_rom_a[(pages[i] - 0x40000000u) >> 12u];
        uint64_t pte_b = g_l3_rom_b[(pages[i] - 0x40000000u) >> 12u];
        if ((pte_a & FX_MMU_PA_MASK) != pa || (pte_b & FX_MMU_PA_MASK) != pa) fail("root_b_sync", i);
        /* Verify WBWA DDR AttrIndx (0) & ISH (3) replaced NC XIP AttrIndx (2)! */
        if (((pte_a >> 2u) & 7u) != 0u || ((pte_a >> 8u) & 3u) != 3u) fail("ddr_attrs", pte_a);
    }

    /* Execute live patched stock route sites through 24-byte veneers -> PIE gates! */
    typedef uint64_t (*GateCall)(void);
    if (((GateCall)(uintptr_t)FX_BOOT_CTX_UNMAP)() != 0x101u)   fail("call_unmap_gate", 1u);
    if (((GateCall)(uintptr_t)FX_BOOT_CTX_MAP)() != 0x102u)     fail("call_map_gate", 2u);
    if (((GateCall)(uintptr_t)FX_BOOT_CTX_PROTECT)() != 0x103u) fail("call_prot_gate", 3u);
    if (((GateCall)(uintptr_t)0x40180100u)() != 0x104u)         fail("call_norm_gate", 4u);

    uart_puts("QEMU_COLD_XIP_ROUTE_MIGRATION_PASS\n");
    shutdown_qemu();
}
"""
        ld_script = r"""
ENTRY(_start)
SECTIONS {
  . = 0x42000000;
  .text : { KEEP(*(.text.boot)) *(.text*) }
  .rodata : { *(.rodata*) }
  .data : { *(.data*) }
  .bss (NOLOAD) : {
    __bss_start = .;
    *(.bss*) *(COMMON)
    __bss_end = .;
  }
}
"""
        with tempfile.TemporaryDirectory(prefix="fx-qemu-xip-", dir=TMP_ROOT) as td:
            d = Path(td)
            (d / "start.S").write_text(start_s, encoding="ascii", newline="\n")
            (d / "card_boot_profile.h").write_text(profile_h, encoding="ascii", newline="\n")
            (d / "card_port_routes.h").write_text(routes_h, encoding="ascii", newline="\n")
            (d / "kernel.c").write_text(kernel_c, encoding="ascii", newline="\n")
            (d / "link.ld").write_text(ld_script, encoding="ascii", newline="\n")
            cflags = [
                "--target=aarch64-none-elf", "-std=c11", "-O2", "-ffreestanding", "-fno-builtin",
                "-mgeneral-regs-only", "-mstrict-align", "-fno-stack-protector",
                "-Wall", "-Wextra", "-Werror", "-DFX_FREESTANDING=1",
                "-I", str(d), "-I", str(ROOT / "include"), "-I", str(ROOT / "src"),
            ]
            objs: list[Path] = []
            s_obj = d / "start.o"
            subprocess.run([clang, "--target=aarch64-none-elf", "-c", str(d / "start.S"), "-o", str(s_obj)], check=True, timeout=30)
            objs.append(s_obj)
            for idx, src in enumerate((
                d / "kernel.c",
                ROOT / "src/card_port_install.c",
                ROOT / "src/card_port_xip.c",
                ROOT / "src/card_boot_native.c",
                ROOT / "src/native_mmu_engine.c",
                ROOT / "src/mmu_geometry.c",
                ROOT / "src/memory.c",
            )):
                obj = d / f"o{idx}.o"
                comp = subprocess.run([clang, *cflags, "-c", str(src), "-o", str(obj)], capture_output=True, text=True, timeout=60)
                self.assertEqual(comp.returncode, 0, f"compile {src.name} failed:\n{comp.stdout}\n{comp.stderr}")
                objs.append(obj)
            elf = d / "xip_el1.elf"
            lnk = subprocess.run(
                [lld, "-m", "aarch64elf", "-T", str(d / "link.ld"), "--no-undefined", *(str(o) for o in objs), "-o", str(elf)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(lnk.returncode, 0, f"link failed:\n{lnk.stdout}\n{lnk.stderr}")
            qres = run_cmd(
                [
                    "timeout", "10",
                    "qemu-system-aarch64", "-M", "virt", "-cpu", "cortex-a53", "-smp", "1", "-m", "256M",
                    "-nic", "none", "-nographic", "-serial", "mon:stdio", "-monitor", "none",
                    "-kernel", to_runner_path(elf),
                ],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(qres.returncode, 0, f"qemu failed:\n{qres.stdout}\n{qres.stderr}")
            self.assertIn("QEMU_COLD_XIP_ROUTE_MIGRATION_PASS", qres.stdout)

    def test_native_linux_notify_fail_preserves_launch_possible(self) -> None:
        """#129: enqueue()==0 + notify()!=0 must keep launch_possible=1 so shared DDR cannot be reclaimed."""
        harness = r"""
#include "fenestra_native_linux.h"
#include "fenestra_native_display.h"
#include "fenestra_ptp.h"
#include "fenestra_port_services.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxLinuxBridge g_lin;
static FxPtp g_ptp;
static uint8_t g_pool[2 * 1024 * 1024] __attribute__((aligned(4096)));
static uint32_t g_pool_off = 0u;
static uint8_t g_ready = 1u;
static uint64_t g_pool_addr_val = 0u;
static uint32_t g_pool_sz_val = (uint32_t)sizeof(g_pool);
static _Atomic uintptr_t g_cb_slot = 0u;
static uintptr_t g_queue_slot = 0u;
static uint64_t g_queue_hdr[4];
static int g_notify_rc = 0, g_enq_rc = 0, g_rel_calls = 0;

static FxLinuxBridge *p_state(void) { return &g_lin; }
static FxPtp *p_ptp(void) { return &g_ptp; }
static uint8_t *p_alloc(uint32_t bytes) {
    uint32_t n = (bytes + 63u) & ~63u;
    if (g_pool_off + n > sizeof(g_pool)) return NULL;
    uint8_t *p = g_pool + g_pool_off;
    g_pool_off += n;
    return p;
}
static void p_free(void *p) { (void)p; ++g_rel_calls; }
static int32_t p_off(const void *p) { return (int32_t)((const uint8_t *)p - g_pool); }
static int32_t p_trylock(void *l) { (void)l; return 0; }
static int32_t p_unlock(void *l) { (void)l; return 0; }
static int32_t p_enq(uintptr_t q, const void *m, uint32_t w) { (void)q; (void)m; (void)w; return g_enq_rc; }
static int32_t p_notify(uintptr_t q) { (void)q; return g_notify_rc; }
static uint32_t p_recv(uint32_t op, const uint8_t *d) { (void)op; (void)d; return 0u; }

static FxNativeDisplayProfile g_disp;
static FxNativeLinuxProfile g_lprof;
static FxPortServicesV4 g_svc;
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }

void fx_rtos_revoke(void) {}

int main(void) {
    memset(&g_lin, 0, sizeof(g_lin));
    memset(&g_ptp, 0, sizeof(g_ptp));
    g_pool_addr_val = (uint64_t)(uintptr_t)g_pool;
    g_cb_slot = (uintptr_t)p_recv;
    uint8_t *qblock = p_alloc(256u);
    assert(qblock != NULL);
    g_queue_hdr[1] = (uint64_t)(uintptr_t)qblock;
    g_queue_slot = (uintptr_t)g_queue_hdr;
    g_lprof = (FxNativeLinuxProfile){
        .state = p_state, .ptp = p_ptp, .ready = &g_ready,
        .pool_address = &g_pool_addr_val, .pool_size = &g_pool_sz_val,
        .callback = &g_cb_slot, .queue = &g_queue_slot,
        .pool = (uint64_t)(uintptr_t)g_pool, .pool_bytes = (uint32_t)sizeof(g_pool),
        .queue_block_end = (uint64_t)(uintptr_t)(g_pool + sizeof(g_pool)),
        .receive = p_recv, .allocate = p_alloc, .release = p_free, .offset = p_off,
        .try_lock = p_trylock, .unlock = p_unlock, .enqueue = p_enq, .notify = p_notify,
    };
    g_disp.ram_begin = UINT64_C(0x1000);
    g_disp.ram_end = (uint64_t)(UINTPTR_MAX - 0x1000u);
    g_svc.abi = FX_PORT_SERVICES_ABI;
    g_svc.bytes = sizeof(g_svc);
    g_svc.display_ui.display = &g_disp;
    g_svc.comm.linux_ipc = &g_lprof;
    atomic_store(&g_ptp.enabled, 1u);
    atomic_store(&g_ptp.backend_session, 1u);
    atomic_store(&g_ptp.generation, 1u);

    uint8_t in[64], out[128];
    uint32_t n = 0u;
    /* op=1: open shared session */
    fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4u, UINT64_C(0x1122334455667788));
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(atomic_load(&g_lin.launch_possible) == 0u);
    assert(fx_linux_quiesced() == 1);

    /* Case A: enqueue() fails -> not queued -> launch_possible reverts to 0, input released once! */
    g_enq_rc = -1; g_notify_rc = 0; g_rel_calls = 0;
    fx_ptp_put32(in, 2u); memcpy(in + 4u, "echo hi", 7u);
    assert(fx_linux_request(in, 11u, out, &n) == FX_PTP_BUSY);
    assert(g_rel_calls == 1);
    assert(atomic_load(&g_lin.launch_possible) == 0u);
    assert(atomic_load(&g_lin.command_running) == 0u);
    assert(fx_linux_quiesced() == 1);

    /* Case B (#129): enqueue()==0 succeeds, notify()!=0 fails -> command IS queued ->
     * input NOT double-freed (g_rel_calls == 0), command_running cleared, AND launch_possible STAYS 1! */
    g_enq_rc = 0; g_notify_rc = -5; g_rel_calls = 0;
    fx_ptp_put32(in, 2u); memcpy(in + 4u, "echo hi", 7u);
    assert(fx_linux_request(in, 11u, out, &n) == FX_PTP_BUSY);
    assert(g_rel_calls == 0);
    assert(atomic_load(&g_lin.command_running) == 0u);
    assert(atomic_load(&g_lin.launch_possible) == 1u);
    assert(fx_linux_quiesced() == 0);

    puts("LINUX_NOTIFY_FAIL_PASS");
    return 0;
}
"""
        with tempfile.TemporaryDirectory(prefix="fx-v3-lin-", dir=TMP_ROOT) as td:
            d = Path(td)
            c_path = d / "lin.c"
            c_path.write_text(harness, encoding="utf-8", newline="\n")
            out = _compile_and_run_c(
                self, d, "lin_notify", c_path,
                ["src/native_linux.c", "src/ptp.c", "src/transfers.c", "src/accounting.c", "src/memory.c"],
                [ROOT / "include", ROOT / "src"],
                ["-DFX_UNIVERSAL_CORE=1"],
            )
            self.assertIn("LINUX_NOTIFY_FAIL_PASS", out)


if __name__ == "__main__":
    unittest.main()
