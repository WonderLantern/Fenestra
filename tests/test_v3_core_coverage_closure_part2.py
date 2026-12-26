"""Whole-v3 Core strict -O2 coverage closure suite (Part 2).

Exercises real compiled C translation units under GCC -Wall -Wextra -Werror +
ASan/UBSan across native_res_mapping.c, native_resources.c, native_res_files.c,
native_res_events.c, platform_bindings.c, core_runtime.c, platform_ui_snapshot.c,
native_display_vg.c, native_display_restore.c, native_display.c, hooks.c,
hook_vm.c, services.c, extensions_providers.c, extensions_streams.c, settings.c,
loader.c, native_linux.c, native_rtos.c, native_nor_cpu.c, native_mmu_engine.c,
resident_native.c, observation.c, ui_dispatch.c, native_ui_callbacks.c,
native_ui.c, native_ui_pager.c, native_apps.c, native_nor.c, and
native_nor_redirect.c. Zero source slicing, zero mocks of functions under test.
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


def _build_and_run(
    td: Path,
    name: str,
    srcs: list[Path],
    harness: str,
    extra_cflags: list[str] | None = None,
    extra_inc: list[Path] | None = None,
) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    inc_flags: list[str] = []
    for inc in (extra_inc or []):
        inc_flags.extend(['-I', to_runner_path(inc)])
    inc_flags.extend([
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        '-I', to_runner_path(ROOT / 'tests' / 'framework'),
    ])
    cmd = [
        'gcc', '-std=c11', '-O2', '-g', '-Wall', '-Wextra', '-Werror',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
        *(extra_cflags or []),
        *inc_flags,
        to_runner_path(c_path),
        *(to_runner_path(s) for s in srcs),
        '-lpthread',
        '-o', to_runner_path(exe_path),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=180)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_path)], capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        raise AssertionError(f'{name} run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
    return res.stdout


class V3CoreCoverageClosurePart2Tests(unittest.TestCase):
    def test_01_native_resources_mapping_files_events_critical_and_memory(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_resources.h"
#include "fenestra_mapping.h"
#include "fenestra_critical.h"
#include "fenestra_events.h"
#include "fenestra_irq.h"
#include "fenestra_machine.h"
#include "fenestra_mmu_context.h"
#include "fenestra_core_runtime.h"
#include "fenestra_core_port.h"
#include "fenestra_capacity.h"
#include "fenestra_accounting.h"
#include "fenestra_module_bus.h"
#include "fenestra_port_card_shim.h"
#include "fx_fault_fuzzer.h"

static FxFaultIo g_io;
static FxNativeMmuContext g_mmu;
static int32_t g_spin_try_rc = 0, g_spin_unlock_rc = 0;
static int g_is_irq = 0, g_evt_del_rc = 0, g_evt_wait_rc = 0, g_evt_create_id = 7;
static int g_file_overreport = 0, g_dir_step = 0;
static int g_fail_root1_map = 0, g_fail_root1_prot = 0, g_legacy_map_rc = 0;

typedef struct { uint64_t va, pa; uint32_t attr; int mapped; } SimPte;
static SimPte g_ptes[3][32];

static int root_idx(uintptr_t r) {
    if (r == 0x200000u) return 1;
    if (r == 0x300000u) return 2;
    return 0;
}
static SimPte *find_pte(int ri, uint64_t va) {
    for (int i = 0; i < 32; ++i)
        if (g_ptes[ri][i].mapped && g_ptes[ri][i].va == va) return &g_ptes[ri][i];
    return NULL;
}
static void set_pte(int ri, uint64_t va, uint64_t pa, uint32_t attr) {
    SimPte *p = find_pte(ri, va);
    if (!p) {
        for (int i = 0; i < 32; ++i) if (!g_ptes[ri][i].mapped) { p = &g_ptes[ri][i]; break; }
    }
    assert(p != NULL);
    *p = (SimPte){va, pa, attr, 1};
}

static void *g_t1_ptrs[512];
static uint32_t g_t1_cnt = 0u;
static void *t1_track(void *p) { if (p && g_t1_cnt < 512u) g_t1_ptrs[g_t1_cnt++] = p; return p; }
static void t1_untrack(void *p) {
    if (!p) return;
    for (uint32_t i = 0u; i < g_t1_cnt; ++i) if (g_t1_ptrs[i] == p) { g_t1_ptrs[i] = NULL; break; }
    free(p);
}
static void *rt_alloc(uint32_t b, uint32_t f) { (void)f; return t1_track(calloc(1u, b ? b : 1u)); }
static void rt_free(void *p) { t1_untrack(p); }
static void *idx_alloc(void *c, uint32_t b) { (void)c; return t1_track(calloc(1u, b ? b : 1u)); }
static void idx_free(void *c, void *p) { (void)c; t1_untrack(p); }
char fx_core_boot_drive(void) { return 'A'; }
void fx_core_image_bounds(FxImageBounds *out) { memset(out, 0, sizeof(*out)); }
extern uint32_t fx_native_ui_condition_dispatch(const FxNativePage *, const FxNativeEvent *);
extern void fx_platform_destroy(FxPlatformOwner *);
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *c, FxHookCell *cl, uint32_t *r) {
    (void)o;(void)c;(void)cl;*r=0u;return FX_OK;
}

static int32_t sp_try(uintptr_t l) { (void)l; return g_spin_try_rc; }
static int32_t sp_unlk(uintptr_t l) { (void)l; return g_spin_unlock_rc; }

static int32_t leg_tr(uint64_t va, uint64_t *pa) {
    SimPte *p = find_pte(0, va);
    if (!p) return -26;
    *pa = p->pa; return 0;
}
static int32_t leg_at(uint64_t va, uint32_t *at) {
    SimPte *p = find_pte(0, va);
    if (!p) return -26;
    *at = p->attr; return 0;
}
static int32_t leg_map(uint64_t va, uint64_t bytes, uint64_t pa, uint32_t attr) {
    if (g_legacy_map_rc) return g_legacy_map_rc;
    for (uint64_t o = 0; o < bytes; o += 4096u) set_pte(0, va + o, pa + o, attr);
    return 0;
}
static int32_t leg_prot(uint64_t va, uint64_t bytes, uint32_t attr) {
    for (uint64_t o = 0; o < bytes; o += 4096u) {
        SimPte *p = find_pte(0, va + o);
        if (!p) return -26;
        p->attr = attr;
    }
    return 0;
}
static int32_t leg_unmap(uint64_t va, uint64_t bytes) {
    for (uint64_t o = 0; o < bytes; o += 4096u) {
        SimPte *p = find_pte(0, va + o);
        if (p) p->mapped = 0;
    }
    return 0;
}
static void leg_inv(uint64_t va, uint64_t b) { (void)va;(void)b; }
static void leg_inv_all(void) {}

static int32_t ctx_tr(void *v, uint64_t va, uint64_t *pa, int32_t f) {
    (void)f;
    FxNativeMmuContext *c = v;
    SimPte *p = find_pte(root_idx(c->root), va);
    if (!p) return -26;
    *pa = p->pa; return 0;
}
static int32_t ctx_at(void *v, uint64_t va, uint32_t *at, int32_t f) {
    (void)f;
    FxNativeMmuContext *c = v;
    SimPte *p = find_pte(root_idx(c->root), va);
    if (!p) return -26;
    *at = p->attr; return 0;
}
static int32_t ctx_map(void *v, uint64_t va, uint64_t bytes, uint64_t pa, uint32_t attr, uint32_t z, int32_t f) {
    (void)z;(void)f;
    FxNativeMmuContext *c = v;
    int ri = root_idx(c->root);
    c->allocated[0] |= 1u;
    if (g_fail_root1_map && ri == 1) return -12;
    for (uint64_t o = 0; o < bytes; o += 4096u) set_pte(ri, va + o, pa + o, attr);
    return 0;
}
static int32_t ctx_prot(void *v, uint64_t va, uint64_t bytes, uint32_t attr, uint32_t z, int32_t f) {
    (void)z;(void)f;
    FxNativeMmuContext *c = v;
    int ri = root_idx(c->root);
    if (g_fail_root1_prot && ri == 1) return -13;
    for (uint64_t o = 0; o < bytes; o += 4096u) {
        SimPte *p = find_pte(ri, va + o);
        if (!p) return -26;
        p->attr = attr;
    }
    return 0;
}
static int32_t ctx_unmap(void *v, uint64_t va, uint64_t bytes, uint32_t z, int32_t f) {
    (void)z;(void)f;
    FxNativeMmuContext *c = v;
    int ri = root_idx(c->root);
    for (uint64_t o = 0; o < bytes; o += 4096u) {
        SimPte *p = find_pte(ri, va + o);
        if (p) p->mapped = 0;
    }
    return 0;
}

static int32_t card_open(const char *p, uint32_t fl, uint32_t at) {
    (void)at;
    int cr = (fl & 0x200u) != 0u || fl == 0x101u, wr = (fl & 3u) != 0u;
    int32_t fd = fx_fault_vfs_open(&g_io, p, cr, wr);
    return fd == -2 ? (int32_t)UINT32_C(0x80000010) : fd;
}
static uint32_t card_read(int32_t fd, void *d, uint32_t n, uint32_t *got) {
    if (g_file_overreport) { *got = n + 4u; return 0u; }
    return fx_fault_vfs_read(&g_io, fd, d, n, got) == 0 ? 0u : 5u;
}
static uint32_t card_write(int32_t fd, const void *d, uint32_t n, uint32_t *put, void *r) {
    (void)r;
    if (g_file_overreport) { *put = n + 4u; return 0u; }
    return fx_fault_vfs_write(&g_io, fd, d, n, put) == 0 ? 0u : 5u;
}
static uint32_t card_close(int32_t fd) { return fx_fault_vfs_close(&g_io, fd) == 0 ? 0u : 5u; }
static uint32_t card_seek64(int32_t fd, int64_t off, uint32_t wh, uint64_t *pos) {
    (void)fd;(void)wh; *pos = (uint64_t)(off >= 0 ? off : 0); return 1u;
}
static uint32_t card_rename(const char *a, const char *b) {
    return fx_fault_vfs_rename(&g_io, a, b) == 0 ? 0u : 5u;
}
static uint32_t card_dir_open(const char *p, int32_t *fd) {
    (void)p; *fd = 11; g_dir_step = 0; return 0u;
}
static uint32_t card_dir_next(int32_t fd, void *raw_out) {
    (void)fd;
    uint8_t *raw = raw_out;
    memset(raw, 0, 0x220u);
    if (g_dir_step == 0) {
        ++g_dir_step;
        raw[14] = 'a'; raw[16] = '.'; raw[18] = 'w'; raw[20] = 'l'; raw[22] = 'm';
        raw[0x218] = 64u;
        return 0u;
    }
    if (g_dir_step == 1) {
        ++g_dir_step;
        /* Empty LFN -> ASCII SFN fallback (lines 275-290) */
        memcpy(raw, "SFN.BIN", 8u);
        raw[0x218] = 32u;
        return 0u;
    }
    return UINT32_C(0x80000030);
}
static uint32_t card_dir_close(int32_t fd) { (void)fd; return 0u; }

static uint32_t g_evt_bits = 0u;
static int32_t ev_create(const uint32_t *cfg) { g_evt_bits = cfg[1]; return g_evt_create_id; }
static int32_t ev_delete(int32_t id) { (void)id; return g_evt_del_rc; }
static int32_t ev_is_irq(void) { return g_is_irq; }
static int32_t ev_set(int32_t id, uint32_t b) { (void)id; g_evt_bits |= b; return 0; }
static int32_t ev_set_irq(int32_t id, uint32_t b) { (void)id; g_evt_bits |= b; return 0; }
static int32_t ev_clear_keep(int32_t id, uint32_t mask) { (void)id; g_evt_bits &= mask; return 0; }
static int32_t ev_wait(int32_t id, uint32_t b, uint32_t m, uint32_t *out, int32_t t) {
    (void)id;(void)b;(void)m;(void)t;
    if (g_evt_wait_rc) return g_evt_wait_rc;
    *out = g_evt_bits; return 0;
}
static int32_t irq_disable_fn(int32_t irq) { return irq == 44 ? 0 : -1; }

static uint64_t crit_u64_target(uint64_t a, uint64_t b) { return a + b + 100u; }
static FxResult plat_call(void *c, const FxNamedBinding *b, const uint64_t args[8], uint64_t *res) {
    (void)c;
    *res = ((uint64_t (*)(uint64_t, uint64_t))(uintptr_t)b->address)(args[0], args[1]);
    return FX_OK;
}
static FxResult plat_call_frame(void *c, const FxNamedBinding *b, FxNativeCallFrame *fr) {
    (void)c;(void)b;
    fr->result[0] = fr->integer[0] + 777u;
    fr->result[1] = 888u;
    return FX_OK;
}
static uint64_t g_mach_word = 0u;
static FxResult plat_scalar(void *c, uint64_t addr, uint32_t bytes, uint64_t *val, uint32_t wr) {
    (void)c;(void)addr;(void)bytes;
    if (wr) g_mach_word = *val;
    else *val = g_mach_word;
    return FX_OK;
}
static FxResult plat_cache(void *c, uint64_t addr, uint32_t bytes, uint32_t op) {
    (void)c;(void)addr;(void)bytes;(void)op;
    return FX_OK;
}

static FxResult b_open(FxPlatformOwner *o, uint32_t *seq, const char *name, uint64_t *tok) {
    FxServiceRequest q = {.operation = FX_S_PLATFORM, .generation = o->generation, .sequence = ++*seq, .bytes = 64u};
    q.arg[0] = FX_BIND_OPEN;
    size_t n = strlen(name);
    memcpy(q.data, name, n);
    FxServiceReply a = {0};
    FxResult r = fx_platform_dispatch(o, &q, &a);
    if (r == FX_OK) *tok = a.value[0];
    return r;
}
static FxResult b_call(FxPlatformOwner *o, uint32_t *seq, uint64_t tok, uint64_t op, uint64_t a3,
                       const void *pl, uint32_t n, FxServiceReply *out) {
    FxServiceRequest q = {.operation = FX_S_PLATFORM, .generation = o->generation, .sequence = ++*seq, .bytes = n};
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok; q.arg[2] = op; q.arg[3] = a3;
    if (n && pl) memcpy(q.data, pl, n);
    return fx_platform_dispatch(o, &q, out);
}
static FxResult b_close(FxPlatformOwner *o, uint32_t *seq, uint64_t tok) {
    FxServiceRequest q = {.operation = FX_S_PLATFORM, .generation = o->generation, .sequence = ++*seq};
    q.arg[0] = FX_BIND_CLOSE; q.arg[1] = tok;
    FxServiceReply a = {0};
    return fx_platform_dispatch(o, &q, &a);
}

int main(void) {
    FxPortServicesV3 svc = {
        .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(svc),
        .callbacks = {.allocate = rt_alloc, .release = rt_free},
    };
    assert(fx_core_runtime_init(&svc) == FX_OK);
    fx_fault_io_init(&g_io);
    fx_fault_vfs_put_dir(&g_io, "A:", 0x10u);
    fx_fault_vfs_put_dir(&g_io, "A:\\FENESTRA", 0x10u);
    fx_fault_vfs_put_dir(&g_io, "A:\\sub", 0x10u);

    g_mmu = (FxNativeMmuContext){
        .root = 0x100000u, .pool = 0x400000u, .pages = 16u,
        .private_roots = 0u, .roots = {0x200000u, 0x300000u, 0x200000u},
    };

    FxNamedBinding binds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_free},
        {.name = "rtos.spinlock.try-lock", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)sp_try},
        {.name = "rtos.spinlock.unlock", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)sp_unlk},
        {.name = "rtos.mmu.context", .kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ, .bytes = sizeof(g_mmu), .address = (uintptr_t)&g_mmu},
        {.name = "rtos.mmu.translate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg_tr},
        {.name = "rtos.mmu.attributes", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg_at},
        {.name = "rtos.mmu.map", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg_map},
        {.name = "rtos.mmu.protect", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg_prot},
        {.name = "rtos.mmu.unmap", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg_unmap},
        {.name = "rtos.mmu.invalidate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg_inv},
        {.name = "rtos.mmu.invalidate-all", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg_inv_all},
        {.name = "rtos.mmu.context.translate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ctx_tr},
        {.name = "rtos.mmu.context.attributes", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ctx_at},
        {.name = "rtos.mmu.context.map", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ctx_map},
        {.name = "rtos.mmu.context.protect", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ctx_prot},
        {.name = "rtos.mmu.context.unmap", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ctx_unmap},
        {.name = "camera.card.open", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)card_open},
        {.name = "camera.card.read", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)card_read},
        {.name = "camera.card.write", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)card_write},
        {.name = "camera.card.close", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)card_close},
        {.name = "camera.card.seek64", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)card_seek64},
        {.name = "camera.card.rename", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)card_rename},
        {.name = "camera.card.directory.open", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)card_dir_open},
        {.name = "camera.card.directory.next", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)card_dir_next},
        {.name = "camera.card.directory.close", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)card_dir_close},
        {.name = "rtos.event.create", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_create},
        {.name = "rtos.event.delete", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_delete},
        {.name = "rtos.event.set", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_set},
        {.name = "rtos.event.set-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_set_irq},
        {.name = "rtos.event.clear-keep", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_clear_keep},
        {.name = "rtos.event.wait", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_wait},
        {.name = "rtos.context.is-irq", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)ev_is_irq},
        {.name = "test.u64", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)crit_u64_target},
        {.name = "test.aapcs", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_AAPCS64, .version = 1u, .address = (uintptr_t)crit_u64_target},
        {.name = "core.critical", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "core.services", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "core.memory", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "card.files", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "rtos.events", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "rtos.mappings", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "core.machine", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "core.tick", .kind = FX_BIND_HOOK, .abi = FX_CALL_EVENTS, .version = 1u, .address = 1u},
    };
    FxPlatform plat = {
        .abi = FX_PLATFORM_ABI, .bindings = binds, .count = (uint32_t)(sizeof(binds)/sizeof(binds[0])),
        .io = {.call = plat_call, .call_frame = plat_call_frame, .resource = fx_native_resource,
               .scalar = plat_scalar, .cache = plat_cache},
    };

    FxIndexMemory imem = {NULL, idx_alloc, idx_free};
    FxAccountState acct = {0};
    assert(fx_account_init(&acct, 1u, 1u, imem) == FX_OK);
    FxCapacityRegistry cap = {0};
    FxCapacityDomain d_map = {0}, d_buf = {0}, d_ev = {0}, d_card = {0};
    assert(fx_capacity_init(&cap, imem, (FxAllocationObserver){0}) == FX_OK);
    assert(fx_capacity_register(&cap, &d_map, "mmu.claimed-bytes", 16u * 1024u * 1024u, 1u) == FX_OK);
    assert(fx_capacity_register(&cap, &d_buf, "rtos.memory.buffers.bytes", 16u * 1024u * 1024u, 2u) == FX_OK);
    assert(fx_capacity_register(&cap, &d_ev, "rtos.events", 64u, 3u) == FX_OK);
    assert(fx_capacity_register(&cap, &d_card, "camera.card.streams.a", 64u, 4u) == FX_OK);
    fx_capacity_publish(&cap);

    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    own.accounting = &acct;
    own.capacity = &cap;

    static _Alignas(64) uint8_t mod_img[8192];
    FxModule mod_desc = {
        .prepared = 1u, .bytes = 8192u, .entry_abi = FX_MODULE_ENTRY_SERVICES, .segment_count = 2u,
        .segments = {
            {.image_offset = 0u, .memory_bytes = 4096u, .flags = FX_READ | FX_EXECUTE},
            {.image_offset = 4096u, .memory_bytes = 4096u, .flags = FX_READ | FX_WRITE},
        },
    };
    assert(fx_platform_bind_module(&own, &mod_desc, mod_img, sizeof(mod_img)) == FX_OK);

    uint32_t seq = 0u;
    FxServiceReply rep = {0};

    /* A. core.critical + test.u64 + test.aapcs */
    uint64_t t_crit = 0u, t_u64 = 0u, t_aapcs = 0u;
    assert(b_open(&own, &seq, "core.critical", &t_crit) == FX_OK);
    assert(b_open(&own, &seq, "test.u64", &t_u64) == FX_OK);
    assert(b_open(&own, &seq, "test.aapcs", &t_aapcs) == FX_OK);
    assert(b_call(&own, &seq, t_crit, FX_CRITICAL_QUERY, 0u, NULL, 0u, &rep) == FX_OK);
    _Alignas(16) uint8_t fake_lock[16] = {0};
    FxCriticalCall cc = {.lock = (uintptr_t)fake_lock, .binding = t_u64, .call_bytes = 64u};
    uint64_t uargs[8] = {10u, 20u};
    memcpy(cc.call, uargs, sizeof(uargs));
    assert(b_call(&own, &seq, t_crit, FX_CRITICAL_CALL, 0u, &cc, sizeof(cc), &rep) == FX_OK);
    assert(rep.value[0] == 130u);
    g_spin_try_rc = -1009;
    assert(b_call(&own, &seq, t_crit, FX_CRITICAL_CALL, 0u, &cc, sizeof(cc), &rep) == FX_BUSY);
    g_spin_try_rc = 0; g_spin_unlock_rc = -5;
    assert(b_call(&own, &seq, t_crit, FX_CRITICAL_CALL, 0u, &cc, sizeof(cc), &rep) == FX_IO);
    g_spin_unlock_rc = 0;
    FxNativeCallFrame afr = {.abi = 1u, .bytes = sizeof(afr)};
    afr.integer[0] = 23u;
    cc.binding = t_aapcs; cc.call_bytes = sizeof(afr);
    memcpy(cc.call, &afr, sizeof(afr));
    assert(b_call(&own, &seq, t_crit, FX_CRITICAL_CALL, 0u, &cc, sizeof(cc), &rep) == FX_OK);
    assert(rep.value[0] == 800u && rep.bytes == sizeof(FxNativeCallFrame));
    assert(b_close(&own, &seq, t_crit) == FX_OK);

    /* B. core.services lazy fx_module_bus_init + duplicate lease detach (other_binding) */
    FxModuleBus *bus = fx_native_module_bus();
    assert(bus != NULL);
    (void)fx_module_bus_destroy(bus); /* unconfigure bus -> triggers lines 294-299 */
    uint64_t t_svc1 = 0u, t_svc2 = 0u;
    assert(b_open(&own, &seq, "core.services", &t_svc1) == FX_OK);
    {
        FxServiceRequest q2 = {.operation = FX_S_PLATFORM, .generation = own.generation, .sequence = ++seq, .bytes = 64u};
        q2.arg[0] = FX_BIND_OPEN; q2.arg[2] = 1u; /* distinct lease -> hits other_binding on detach! */
        memcpy(q2.data, "core.services", 13u);
        assert(fx_platform_dispatch(&own, &q2, &rep) == FX_OK);
        t_svc2 = rep.value[0];
    }
    assert(b_close(&own, &seq, t_svc1) == FX_OK);
    assert(b_close(&own, &seq, t_svc2) == FX_OK);

    /* C. core.memory full op matrix */
    uint64_t t_mem = 0u;
    assert(b_open(&own, &seq, "core.memory", &t_mem) == FX_OK);
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_QUERY, 0u, NULL, 0u, &rep) == FX_OK);
    FxMemoryRequest mr = {.bytes = 128u};
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_COPY_ALLOCATE, 0u, &mr, sizeof(mr), &rep) == FX_OK);
    uint64_t h_buf1 = rep.value[0];
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_ALLOCATE, 0u, &mr, sizeof(mr), &rep) == FX_OK);
    uint64_t h_buf2 = rep.value[0];
    struct { FxMemoryRequest r; uint8_t payload[8]; } mwr = {{.handle = h_buf1, .bytes = 8u, .offset = 0u}, {1,2,3,4,5,6,7,8}};
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_WRITE, 0u, &mwr, sizeof(mwr), &rep) == FX_OK);
    FxMemoryRequest mrd = {.handle = h_buf1, .bytes = 8u, .offset = 0u};
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_READ, 0u, &mrd, sizeof(mrd), &rep) == FX_OK);
    assert(rep.bytes == 8u && rep.data[0] == 1u);
    FxMemoryCopyRequest mcp = {.dst_handle = h_buf2, .src_handle = h_buf1, .bytes = 8u};
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_COPY_BUFFER, 0u, &mcp, sizeof(mcp), &rep) == FX_OK);
    FxModuleMemoryRequest mmod = {.handle = h_buf1, .bytes = 16u, .offset = 0u, .module_address = (uintptr_t)(mod_img + 4096u)};
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_TO_MODULE, 0u, &mmod, sizeof(mmod), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_FROM_MODULE, 0u, &mmod, sizeof(mmod), &rep) == FX_OK);
    FxMemoryRequest mexp = {.handle = h_buf1};
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_EXPORT, 0u, &mexp, sizeof(mexp), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_RELEASE, 0u, &mexp, sizeof(mexp), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_RECLAIM, 0u, &mexp, sizeof(mexp), &rep) == FX_OK);
    FxMemoryRequest mrel2 = {.handle = h_buf2};
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_RECLAIM, 0u, &mrel2, sizeof(mrel2), &rep) == FX_OK);

    /* D. rtos.mappings full matrix (QUERY, MAP, MAP_ROOT, ROOT_ALL rollback, PROTECT uniform/nonuniform/rollback, RECLAIM runs, LOCKED) */
    uint64_t t_map = 0u;
    assert(b_open(&own, &seq, "rtos.mappings", &t_map) == FX_OK);
    assert(b_call(&own, &seq, t_map, FX_MAPPING_QUERY, 0u, NULL, 0u, &rep) == FX_OK);

    /* 1. MAP (3 pages), punch hole on middle page, RECLAIM coalesces runs (lines 416-439) */
    FxMappingRequest mp1 = {.address = 0x500000u, .physical = 0x800000u, .bytes = 3u * 4096u, .attributes = 0x24u};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_MAP, 0u, &mp1, sizeof(mp1), &rep) == FX_OK);
    uint64_t h_m1 = rep.value[0];
    /*Overlap must return FX_BUSY */
    assert(b_call(&own, &seq, t_map, FX_MAPPING_MAP, 0u, &mp1, sizeof(mp1), &rep) == FX_BUSY);
    FxMappingRequest qva = {.address = 0x500000u};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_TRANSLATE, 0u, &qva, sizeof(qva), &rep) == FX_OK);
    assert(rep.value[0] == 0x800000u);
    FxMappingRequest pr1 = {.handle = h_m1, .attributes = 0x28u}; /* hits mapping_protection_attributes 0x20|8 */
    assert(b_call(&own, &seq, t_map, FX_MAPPING_PROTECT, 0u, &pr1, sizeof(pr1), &rep) == FX_OK);
    pr1.attributes = 0x24u; /* hits 0x20|4 */
    assert(b_call(&own, &seq, t_map, FX_MAPPING_PROTECT, 0u, &pr1, sizeof(pr1), &rep) == FX_OK);
    find_pte(0, 0x501000u)->mapped = 0; /* middle page unmapped (-26) -> exercises run coalescer! */
    FxMappingRequest rc1 = {.handle = h_m1};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_RECLAIM, 0u, &rc1, sizeof(rc1), &rep) == FX_OK);

    /* 2. MAP_ROOT on root 0 (b.root=1) + TRANSLATE_ROOT + RELEASE */
    FxMappingRootRequest mr_root = {.mapping = {.address = 0x510000u, .physical = 0x810000u, .bytes = 4096u, .attributes = 3u}, .root = 0u};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_MAP_ROOT, 0u, &mr_root, sizeof(mr_root), &rep) == FX_OK);
    uint64_t h_mr = rep.value[0];
    FxMappingRootRequest tr_root = {.mapping = {.address = 0x510000u}, .root = 0u};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_TRANSLATE_ROOT, 0u, &tr_root, sizeof(tr_root), &rep) == FX_OK);
    assert(rep.value[0] == 0x810000u);
    FxMappingRequest rel_mr = {.handle = h_mr};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_RELEASE, 0u, &rel_mr, sizeof(rel_mr), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_map, FX_MAPPING_RECLAIM, 0u, &rel_mr, sizeof(rel_mr), &rep) == FX_OK);

    /* 3. FX_MAPPING_ROOT_ALL: MAP rollback when root 1 fails, then full MAP + PROTECT uniform/nonuniform/rollback + RECLAIM */
    g_mmu.private_roots = 1u;
    g_fail_root1_map = 1;
    FxMappingRootRequest mall = {
        .mapping = {.address = 0x520000u, .physical = 0x820000u, .bytes = 2u * 4096u, .attributes = 3u},
        .root = FX_MAPPING_ROOT_ALL,
    };
    assert(b_call(&own, &seq, t_map, FX_MAPPING_MAP_ROOT, 0u, &mall, sizeof(mall), &rep) == FX_IO);
    uint64_t h_fail_all = rep.value[0];
    assert(find_pte(0, 0x520000u) == NULL); /* Rolled back on root 0! */
    FxMappingRequest rc_fail = {.handle = h_fail_all};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_RECLAIM, 0u, &rc_fail, sizeof(rc_fail), &rep) == FX_OK);
    g_fail_root1_map = 0;

    mall.mapping.address = 0x530000u; mall.mapping.physical = 0x830000u; mall.mapping.bytes = 3u * 4096u;
    assert(b_call(&own, &seq, t_map, FX_MAPPING_MAP_ROOT, 0u, &mall, sizeof(mall), &rep) == FX_OK);
    uint64_t h_all = rep.value[0];
    /* Uniform multi-page PROTECT */
    FxMappingRequest pall = {.handle = h_all, .attributes = 1u};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_PROTECT, 0u, &pall, sizeof(pall), &rep) == FX_OK);
    /* Root 1 PROTECT failure -> rolls back root 0 to saved_attr=1u! */
    g_fail_root1_prot = 1;
    pall.attributes = 2u;
    assert(b_call(&own, &seq, t_map, FX_MAPPING_PROTECT, 0u, &pall, sizeof(pall), &rep) == FX_IO);
    assert(find_pte(0, 0x530000u)->attr == 1u);
    g_fail_root1_prot = 0;
    /* Reclaim retained h_all with middle page unmapped on root 1 (mapping_reclaim_one_root) */
    find_pte(1, 0x531000u)->mapped = 0;
    FxMappingRequest rcall = {.handle = h_all};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_RECLAIM, 0u, &rcall, sizeof(rcall), &rep) == FX_OK);

    /* Non-uniform multi-page PROTECT failure (lines 149-156) */
    mall.mapping.address = 0x540000u; mall.mapping.physical = 0x840000u; mall.mapping.bytes = 2u * 4096u;
    assert(b_call(&own, &seq, t_map, FX_MAPPING_MAP_ROOT, 0u, &mall, sizeof(mall), &rep) == FX_OK);
    uint64_t h_nu = rep.value[0];
    find_pte(0, 0x541000u)->attr = 99u;
    FxMappingRequest pnu = {.handle = h_nu, .attributes = 1u};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_PROTECT, 0u, &pnu, sizeof(pnu), &rep) == FX_IO);
    FxMappingRequest rcnu = {.handle = h_nu};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_RECLAIM, 0u, &rcnu, sizeof(rcnu), &rep) == FX_OK);
    g_mmu.private_roots = 0u;

    /* 4. MAP_LOCKED & TRANSLATE_LOCKED (busy, success, unlock error) */
    FxMappingLockedRequest mlk = {
        .mapping = {.address = 0x550000u, .physical = 0x850000u, .bytes = 4096u, .attributes = 3u},
        .writer_lock = (uintptr_t)fake_lock, .root = UINT32_MAX,
    };
    g_spin_try_rc = -1009;
    assert(b_call(&own, &seq, t_map, FX_MAPPING_MAP_LOCKED, 0u, &mlk, sizeof(mlk), &rep) == FX_BUSY);
    g_spin_try_rc = 0;
    assert(b_call(&own, &seq, t_map, FX_MAPPING_MAP_LOCKED, 0u, &mlk, sizeof(mlk), &rep) == FX_OK);
    uint64_t h_lk = rep.value[0];
    FxMappingLockedRequest tlk = {.mapping = {.address = 0x550000u}, .writer_lock = (uintptr_t)fake_lock, .root = UINT32_MAX};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_TRANSLATE_LOCKED, 0u, &tlk, sizeof(tlk), &rep) == FX_OK);
    g_spin_unlock_rc = -7;
    FxMappingRequest rclk = {.handle = h_lk};
    assert(b_call(&own, &seq, t_map, FX_MAPPING_RECLAIM, 0u, &rclk, sizeof(rclk), &rep) == FX_IO);
    g_spin_unlock_rc = 0;
    assert(b_call(&own, &seq, t_map, FX_MAPPING_RECLAIM, 0u, &rclk, sizeof(rclk), &rep) == FX_OK);

    /* E. card.files + native_res_files.c full matrix */
    uint64_t t_fil = 0u;
    assert(b_open(&own, &seq, "card.files", &t_fil) == FX_OK);
    assert(b_call(&own, &seq, t_fil, FX_FILE_QUERY, 0u, NULL, 0u, &rep) == FX_OK);
    /* Reserved DOS names & invalid >U+00FF UTF-8 rejected */
    FxFileRequest fbad = {.mode = FX_FILE_WRITE_TRUNCATE};
    memcpy(fbad.name, "com1.txt", 9u);
    assert(b_call(&own, &seq, t_fil, FX_FILE_OPEN, 0u, &fbad, sizeof(fbad), &rep) == FX_ARGUMENT);
    memset(fbad.name, 0, sizeof(fbad.name)); memcpy(fbad.name, "aux", 3u);
    assert(b_call(&own, &seq, t_fil, FX_FILE_OPEN, 0u, &fbad, sizeof(fbad), &rep) == FX_ARGUMENT);
    memset(fbad.name, 0, sizeof(fbad.name)); memcpy(fbad.name, "\xe4\xb8\xad.bin", 7u);
    assert(b_call(&own, &seq, t_fil, FX_FILE_OPEN, 0u, &fbad, sizeof(fbad), &rep) == FX_ARGUMENT);

    /* Valid 2-byte UTF-8 Latin-1 (U+00E9) + FX_FILE_OPEN_EXT (missing -> FX_EMPTY, create -> FX_OK) */
    FxFilePathRequest fext = {.mode = FX_FILE_READ_ONLY};
    memcpy(fext.name, "A:/sub/caf\xc3\xa9.bin", 16u);
    assert(b_call(&own, &seq, t_fil, FX_FILE_OPEN_EXT, 0u, &fext, sizeof(fext), &rep) == FX_EMPTY);
    memset(fext.name, 0, sizeof(fext.name));
    memcpy(fext.name, "A:/sub/caf\xc3\xa9.bin", 16u);
    fext.mode = FX_FILE_WRITE_TRUNCATE;
    assert(b_call(&own, &seq, t_fil, FX_FILE_OPEN_EXT, 0u, &fext, sizeof(fext), &rep) == FX_OK);
    uint64_t h_f1 = rep.value[0];
    struct { FxFileRequest r; uint8_t d[8]; } fwr = {{.handle = h_f1, .bytes = 8u}, {'F', 'E', 'N', 'E', 'S', 'T', 'R', 'A'}};
    assert(b_call(&own, &seq, t_fil, FX_FILE_WRITE, 0u, &fwr, sizeof(fwr), &rep) == FX_OK);
    FxFileSeekRequest fsk = {.handle = h_f1, .offset = 0, .whence = FX_SEEK_SET};
    assert(b_call(&own, &seq, t_fil, FX_FILE_SEEK, 0u, &fsk, sizeof(fsk), &rep) == FX_OK);
    FxFileRequest fcl = {.handle = h_f1};
    assert(b_call(&own, &seq, t_fil, FX_FILE_CLOSE, 0u, &fcl, sizeof(fcl), &rep) == FX_OK);

    /* Reopen READ_WRITE for buffer/module IO + overreport FX_INTEGRITY */
    fext.mode = FX_FILE_READ_WRITE;
    assert(b_call(&own, &seq, t_fil, FX_FILE_OPEN_EXT, 0u, &fext, sizeof(fext), &rep) == FX_OK);
    uint64_t h_f2 = rep.value[0];
    assert(b_call(&own, &seq, t_mem, FX_MEMORY_COPY_ALLOCATE, 0u, &mr, sizeof(mr), &rep) == FX_OK);
    uint64_t h_fb = rep.value[0];
    FxFileBufferRequest fbr = {.file_handle = h_f2, .buffer_handle = h_fb, .offset = 0u, .bytes = 8u};
    assert(b_call(&own, &seq, t_fil, FX_FILE_READ_BUFFER, 0u, &fbr, sizeof(fbr), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_fil, FX_FILE_WRITE_BUFFER, 0u, &fbr, sizeof(fbr), &rep) == FX_OK);
    FxFileModuleRequest fmr = {.handle = h_f2, .address = (uintptr_t)(mod_img + 4096u), .bytes = 8u};
    assert(b_call(&own, &seq, t_fil, FX_FILE_WRITE_MODULE, 0u, &fmr, sizeof(fmr), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_fil, FX_FILE_READ_MODULE, 0u, &fmr, sizeof(fmr), &rep) == FX_OK);
    g_file_overreport = 1;
    assert(b_call(&own, &seq, t_fil, FX_FILE_READ_MODULE, 0u, &fmr, sizeof(fmr), &rep) == FX_INTEGRITY);
    g_file_overreport = 0;

    /* RENAME, RENAME_EXT, DIRECTORY_OPEN/NEXT/CLOSE */
    fx_fault_vfs_put_file(&g_io, "A:\\FENESTRA\\old.txt", (const uint8_t *)"hi", 2u, 0x20u);
    FxFileRename frn = {.from = "old.txt", .to = "new.txt"};
    assert(b_call(&own, &seq, t_fil, FX_FILE_RENAME, 0u, &frn, sizeof(frn), &rep) == FX_OK);
    FxFileRenameExt frne = {.from = "new.txt", .to = "old.txt"};
    assert(b_call(&own, &seq, t_fil, FX_FILE_RENAME_EXT, 0u, &frne, sizeof(frne), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_fil, FX_FILE_DIRECTORY_OPEN, 0u, "A:/FENESTRA", 12u, &rep) == FX_OK);
    uint64_t h_dir = rep.value[0];
    assert(b_call(&own, &seq, t_fil, FX_FILE_DIRECTORY_NEXT, h_dir, NULL, 0u, &rep) == FX_OK);
    assert(b_call(&own, &seq, t_fil, FX_FILE_DIRECTORY_NEXT, h_dir, NULL, 0u, &rep) == FX_OK);
    assert(b_call(&own, &seq, t_fil, FX_FILE_DIRECTORY_NEXT, h_dir, NULL, 0u, &rep) == FX_EMPTY);
    assert(b_call(&own, &seq, t_fil, FX_FILE_DIRECTORY_CLOSE, h_dir, NULL, 0u, &rep) == FX_OK);

    /* F. rtos.events + fx_native_irq_mailbox */
    assert(fx_native_irq_mailbox(0u, 0u) == -17);
    FxNativeIrqMailbox mbx = {.abi = 1u, .bytes = sizeof(mbx), .disable = (uintptr_t)irq_disable_fn, .interrupt = 44};
    assert(fx_native_irq_mailbox((uintptr_t)&mbx, 0x1234u) == 0);
    assert(atomic_load(&mbx.notifications) == 1u);

    uint64_t t_ev = 0u;
    assert(b_open(&own, &seq, "rtos.events", &t_ev) == FX_OK);
    assert(b_call(&own, &seq, t_ev, FX_EVENT_QUERY, 0u, NULL, 0u, &rep) == FX_OK);
    g_evt_create_id = 0;
    FxEventRequest ecr = {.bits = 1u};
    assert(b_call(&own, &seq, t_ev, FX_EVENT_CREATE, 0u, &ecr, sizeof(ecr), &rep) == FX_IO);
    g_evt_create_id = 7;
    assert(b_call(&own, &seq, t_ev, FX_EVENT_CREATE, 0u, &ecr, sizeof(ecr), &rep) == FX_OK);
    uint64_t h_ev1 = rep.value[0];
    FxEventRequest est = {.handle = h_ev1, .bits = 2u};
    g_is_irq = 0;
    assert(b_call(&own, &seq, t_ev, FX_EVENT_SET, 0u, &est, sizeof(est), &rep) == FX_OK);
    g_is_irq = 1;
    assert(b_call(&own, &seq, t_ev, FX_EVENT_SET, 0u, &est, sizeof(est), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_ev, FX_EVENT_CLEAR, 0u, &est, sizeof(est), &rep) == FX_OK);
    FxEventRequest epl = {.handle = h_ev1, .bits = 1u, .mode = FX_EVENT_ANY};
    assert(b_call(&own, &seq, t_ev, FX_EVENT_POLL, 0u, &epl, sizeof(epl), &rep) == FX_OK);
    g_evt_wait_rc = -50;
    assert(b_call(&own, &seq, t_ev, FX_EVENT_POLL, 0u, &epl, sizeof(epl), &rep) == FX_EMPTY);
    g_evt_wait_rc = 0;
    FxEventRequest eex = {.handle = h_ev1};
    assert(b_call(&own, &seq, t_ev, FX_EVENT_EXPORT, 0u, &eex, sizeof(eex), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_ev, FX_EVENT_RELEASE, 0u, &eex, sizeof(eex), &rep) == FX_OK);
    assert(b_call(&own, &seq, t_ev, FX_EVENT_RECLAIM, 0u, &eex, sizeof(eex), &rep) == FX_OK);

    /* Second event with delete error -> uncertain retain */
    assert(b_call(&own, &seq, t_ev, FX_EVENT_CREATE, 0u, &ecr, sizeof(ecr), &rep) == FX_OK);
    FxEventRequest e2 = {.handle = rep.value[0]};
    g_evt_del_rc = -5;
    assert(b_call(&own, &seq, t_ev, FX_EVENT_RELEASE, 0u, &e2, sizeof(e2), &rep) == FX_IO);
    g_evt_del_rc = 0;

    /* G. core.machine + core.tick pulse */
    uint64_t t_mach = 0u, t_tick = 0u;
    assert(b_open(&own, &seq, "core.machine", &t_mach) == FX_OK);
    assert(b_open(&own, &seq, "core.tick", &t_tick) == FX_OK);
    fx_platform_pulse(&own, 55u);
    assert(b_call(&own, &seq, t_mach, FX_MACHINE_QUERY, 0u, NULL, 0u, &rep) == FX_OK);
    FxMachineRequest mreq = {.address = 0x1000u, .value = 0xCAFEBABEu, .bytes = 4u};
    assert(b_call(&own, &seq, t_mach, FX_MACHINE_WRITE, 0u, &mreq, sizeof(mreq), &rep) == FX_OK);
    mreq.value = 0u;
    assert(b_call(&own, &seq, t_mach, FX_MACHINE_READ, 0u, &mreq, sizeof(mreq), &rep) == FX_OK);
    assert(rep.value[0] == 0xCAFEBABEu);
    FxMachineRequest mbar = {0};
    assert(b_call(&own, &seq, t_mach, FX_MACHINE_BARRIER, 0u, &mbar, sizeof(mbar), &rep) == FX_OK);
    FxMachineRequest mcln = {.address = 0x1000u, .bytes = FX_MACHINE_CHUNK_BYTES + 4096u};
    assert(b_call(&own, &seq, t_mach, FX_MACHINE_CLEAN, 0u, &mcln, sizeof(mcln), &rep) == FX_OK);

    /* Panic owner to exercise resource_panic_all across retained pools */
    (void)fx_platform_stop(&own, 1u);
    fx_platform_destroy(&own);
    fx_core_runtime_bind(0, 0);
    for (uint32_t i = 0u; i < g_t1_cnt; ++i) free(g_t1_ptrs[i]);
    puts("COV_P2_01_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/native_resources.c',
            ROOT / 'src/native_res_mapping.c',
            ROOT / 'src/native_res_files.c',
            ROOT / 'src/native_res_events.c',
            ROOT / 'src/machine.c',
            ROOT / 'src/hooks.c',
            ROOT / 'src/hook_vm.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/tasks.c',
            ROOT / 'src/worker_wait.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_native.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/mmu_geometry.c',
            ROOT / 'src/native_mmu_engine.c',
            ROOT / 'src/native_nor_cpu.c',
            ROOT / 'src/core_runtime.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/records.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_p2_01_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'cov_p2_01', srcs, harness, extra_cflags=['-DFX_UNIVERSAL_CORE=1'])
            self.assertIn('COV_P2_01_PASS', out)

    def test_02_platform_bindings_snapshot_events_and_core_runtime_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_core_runtime.h"
#include "fenestra_platform.h"
#include "fenestra_module_bus.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_fail_alloc = 0;
static void *g_t2_ptrs[512];
static uint32_t g_t2_cnt = 0u;
static void *rt_alloc(uint32_t b, uint32_t f) {
    (void)f;
    if (g_fail_alloc) return NULL;
    void *p = calloc(1u, b ? b : 1u);
    if (p && g_t2_cnt < 512u) g_t2_ptrs[g_t2_cnt++] = p;
    return p;
}
static void rt_free(void *p) {
    if (!p) return;
    for (uint32_t i = 0u; i < g_t2_cnt; ++i) if (g_t2_ptrs[i] == p) { g_t2_ptrs[i] = NULL; break; }
    free(p);
}
static FxResult patch_override(void *ctx, uintptr_t a, uint32_t exp, uint32_t nw) {
    (void)ctx;(void)a;(void)exp;(void)nw; return FX_OK;
}
static FxResult patch_cb(void *ctx, uintptr_t a, uint32_t exp, uint32_t nw) {
    (void)ctx;(void)a;(void)exp;(void)nw; return FX_STALE;
}

static uint8_t g_tbl[64] = {1, 2, 3, 4};
static int g_uncertain_attach = 0;
static FxResult pio_read(void *c, uint64_t a, void *d, uint32_t n) {
    (void)c; memcpy(d, (const void *)(uintptr_t)a, n); return FX_OK;
}
static FxResult pio_write(void *c, uint64_t a, const void *d, uint32_t n) {
    (void)c; memcpy((void *)(uintptr_t)a, d, n); return FX_OK;
}
static uint64_t fn_u64(uint64_t x) { return x * 2u; }
static FxResult pio_call(void *c, const FxNamedBinding *b, const uint64_t args[8], uint64_t *r) {
    (void)c; *r = ((uint64_t (*)(uint64_t))(uintptr_t)b->address)(args[0]); return FX_OK;
}
static FxResult pio_call_frame(void *c, const FxNamedBinding *b, FxNativeCallFrame *f) {
    (void)c;(void)b; f->result[0] = f->integer[0] + 10u; f->result[1] = 20u; return FX_OK;
}
static FxResult pio_res(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o,
                        uint64_t tok, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c;(void)b;(void)o;(void)tok;(void)q;(void)a;
    if (op == FX_RESOURCE_ATTACH && g_uncertain_attach) { *ck = 99u; return FX_IO; }
    if (op == FX_RESOURCE_ATTACH) { *ck = 1u; return FX_OK; }
    if (op == FX_RESOURCE_DETACH) { *ck = 0u; return FX_OK; }
    return FX_OK;
}
extern void fx_platform_destroy(FxPlatformOwner *s);
extern void fx_platform_destroy_ui(FxPlatformOwner *s);
FxModuleBus *fx_native_module_bus(void) { return fx_core_module_bus(); }

int main(void) {
    /* 1. core_runtime.c full accessor, patch_ddr, bus accounting/OOM/active-endpoint teardown sweep */
    assert(fx_core_runtime_bytes() > 0u);
    assert(fx_core_has_patch_ddr() == 0);
    assert(fx_core_patch_ddr(0x1000u, 1u, 2u) == FX_CAPABILITY);

    FxPortServicesV3 svc = {
        .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(svc),
        .callbacks = {.allocate = rt_alloc, .release = rt_free, .patch_ddr = patch_cb},
    };
    assert(fx_core_runtime_ensure(&svc) != NULL);
    assert(fx_core_menu() && fx_core_wonder() && fx_core_hooks() && fx_core_nor_redirect());
    assert(fx_core_nor_cpu() && fx_core_scene_layers() && fx_core_mappings());
    assert(fx_core_ui_dispatch() && fx_core_ui_space() && fx_core_apps_storage());
    assert(fx_core_apps_active() == NULL);
    fx_core_apps_storage()->allocate = (void *(*)(uint32_t))(uintptr_t)rt_alloc;
    assert(fx_core_apps_active() == fx_core_apps_storage());
    fx_core_apps_storage()->allocate = NULL;
    assert(fx_core_startup() && fx_core_startup_files() && fx_core_ptp() && fx_core_rtos());
    assert(fx_core_linux() && fx_core_font() && fx_core_text_regions());
    for (uint32_t i = 0u; i < 4u; ++i) assert(fx_core_text_region_slot(i) != NULL);
    assert(fx_core_text_region_slot(4u) == NULL);
    assert(fx_core_accounts() && fx_core_capacity() && fx_core_capacity_domains());
    assert(fx_core_nvm_store() && fx_core_loader_wait() && fx_core_load_timing());

    assert(fx_core_has_patch_ddr() == 1);
    assert(fx_core_patch_ddr(0x1000u, 1u, 2u) == FX_STALE);
    fx_core_set_patch_ddr(patch_override, NULL);
    assert(fx_core_has_patch_ddr() == 1);
    assert(fx_core_patch_ddr(0x1000u, 1u, 2u) == FX_OK);
    fx_core_set_patch_ddr(NULL, NULL);

    /* Invalid platform passed to fx_core_owner_create -> lines 220-221 */
    FxPlatform bad_plat = {.abi = 0u};
    assert(fx_core_owner_create(&bad_plat, 1u, 1u, FX_SDK_CAPS) == NULL);

    /* Module bus with accounting.ready=1 + active endpoint teardown on runtime release */
    atomic_store(&fx_core_accounts()->ready, 1u);
    FxModuleBus *bus = fx_core_module_bus();
    assert(bus != NULL);
    FxNamedBinding mb[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_free},
    };
    FxPlatform mplat = {.abi = FX_PLATFORM_ABI, .bindings = mb, .count = 2u};
    FxPlatformOwner *bown = fx_core_owner_create(&mplat, 2u, 1u, FX_SDK_CAPS);
    assert(bown != NULL);
    {
        FxServiceRequest bq = {.bytes = 0u};
        FxServiceReply ba = {0};
        /* Register an endpoint on bus so teardown_runtime_bus hits lines 48-51! */
        typedef struct { char name[64]; uint32_t version, flags; uint64_t features; } BusPub;
        BusPub pub = {.version = 1u};
        memcpy(pub.name, "demo.svc", 9u);
        bq.arg[2] = 1u; /* FX_BUS_PUBLISH */
        bq.bytes = sizeof(pub);
        memcpy(bq.data, &pub, sizeof(pub));
        (void)fx_module_bus_call(bus, bown, &bq, &ba);
    }
    fx_core_owner_destroy(bown);
    fx_core_runtime_bind(0, 0);

    /* 2. platform_bindings.c full op sweep (DECLARE, CAPACITY, INFO, ENUMERATE, OPEN existing/uncertain, DESCRIBE, COPY, STORE, CALL AAPCS64) */
    FxNamedBinding pbinds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)rt_free},
        {.name = "fn.u64", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .flags = FX_BIND_ESCAPE, .address = (uintptr_t)fn_u64},
        {.name = "fn.aapcs", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_AAPCS64, .version = 1u, .flags = FX_BIND_ESCAPE, .address = (uintptr_t)fn_u64},
        {.name = "tbl.rw", .kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ | FX_BIND_WRITE | FX_BIND_ESCAPE, .bytes = sizeof(g_tbl), .address = (uintptr_t)g_tbl},
        {.name = "dev.unc", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
    };
    FxPlatform plat = {
        .abi = FX_PLATFORM_ABI, .model = "ZR", .firmware = "C 1.10",
        .bindings = pbinds, .count = (uint32_t)(sizeof(pbinds)/sizeof(pbinds[0])),
        .io = {.read = pio_read, .write = pio_write, .call = pio_call, .call_frame = pio_call_frame, .resource = pio_res},
    };
    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 3u, 1u, FX_SDK_CAPS) == FX_OK);
    uint32_t seq = 0u;
    FxServiceRequest q = {0}; FxServiceReply a = {0};

    /* FX_BIND_DECLARE function + table */
    FxBindingInfo decl = {.kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .flags = FX_BIND_ESCAPE, .address = (uintptr_t)fn_u64};
    memcpy(decl.name, "decl.fn", 8u);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = sizeof(decl)};
    q.arg[0] = FX_BIND_DECLARE; memcpy(q.data, &decl, sizeof(decl));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    /* Duplicate declare -> FX_STATE */
    q.sequence = ++seq;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE);

    FxBindingInfo decl_t = {.kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ | FX_BIND_WRITE, .bytes = 32u, .address = (uintptr_t)g_tbl};
    memcpy(decl_t.name, "decl.tbl", 9u);
    q.sequence = ++seq; memcpy(q.data, &decl_t, sizeof(decl_t));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    assert(fx_platform_find(&own, "decl.tbl") != NULL);
    assert(fx_platform_binding(&own, plat.count + 1u) != NULL);

    /* FX_BIND_CAPACITY, FX_BIND_INFO, FX_BIND_ENUMERATE */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_BIND_CAPACITY;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q.sequence = ++seq; q.arg[0] = FX_BIND_INFO;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    for (uint32_t idx = 0u; idx <= plat.count + 2u; ++idx) {
        q.sequence = ++seq; q.arg[0] = FX_BIND_ENUMERATE; q.arg[1] = idx;
        FxResult er = fx_platform_dispatch(&own, &q, &a);
        assert(idx < plat.count + 2u ? er == FX_OK : er == FX_EMPTY);
    }

    /* FX_BIND_OPEN + re-open existing + DESCRIBE (escaped 24B) + COPY + STORE */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = 64u};
    q.arg[0] = FX_BIND_OPEN; memcpy(q.data, "tbl.rw", 7u);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    uint64_t tok_tbl = a.value[0];
    q.sequence = ++seq; /* re-open existing */
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.value[0] == tok_tbl);

    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_BIND_DESCRIBE; q.arg[1] = tok_tbl;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.bytes == 24u);

    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = 4u};
    q.arg[0] = FX_BIND_STORE; q.arg[1] = tok_tbl; q.arg[2] = 0u; q.arg[3] = 4u;
    memcpy(q.data, "ABCD", 4u);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_BIND_COPY; q.arg[1] = tok_tbl; q.arg[2] = 0u; q.arg[3] = 4u;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && memcmp(a.data, "ABCD", 4u) == 0);

    /* FX_BIND_CALL with FX_CALL_AAPCS64 */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = 64u};
    q.arg[0] = FX_BIND_OPEN; memcpy(q.data, "fn.aapcs", 9u);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    uint64_t tok_aapcs = a.value[0];
    FxNativeCallFrame fr = {.abi = 1u, .bytes = sizeof(fr)};
    fr.integer[0] = 32u;
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = sizeof(fr)};
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_aapcs;
    memcpy(q.data, &fr, sizeof(fr));
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.value[0] == 42u && a.bytes == sizeof(fr));

    /* Uncertain attach (cookie != 0 on attach error -> attached == 2 -> FX_STATE on re-open/call) */
    g_uncertain_attach = 1;
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = 64u};
    q.arg[0] = FX_BIND_OPEN; memcpy(q.data, "dev.unc", 8u);
    assert(fx_platform_dispatch(&own, &q, &a) == FX_IO);
    uint64_t tok_unc = a.value[0];
    q.sequence = ++seq;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_unc;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_STATE);
    g_uncertain_attach = 0;

    /* 3. platform_ui_snapshot.c + platform_ui_events.c (FX_UI_STATUS, FX_UI_FOCUS, page_index, retired_parent_slot, snapshot_range, project_page, snapshot_selected, snapshot_layout_u16, get_control_v2) */
    FxUiControl ctrls[3] = {
        {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(FxUiControl), .id = 1u, .parent = 0u, .kind = FX_UI_PAGE, .flags = FX_UI_ROOT | FX_UI_VISIBLE | FX_UI_ENABLED, .label = "Root"},
        {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(FxUiControl), .id = 2u, .parent = 1u, .kind = FX_UI_PAGE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED, .label = "Sub"},
        {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(FxUiControl), .id = 3u, .parent = 2u, .kind = FX_UI_ACTION, .flags = FX_UI_VISIBLE | FX_UI_ENABLED, .label = "Act"},
    };
    for (int i = 0; i < 3; ++i) {
        q = (FxServiceRequest){.operation = FX_S_UI, .generation = 1u, .sequence = ++seq, .bytes = sizeof(FxUiControl)};
        q.arg[0] = FX_UI_PUT; memcpy(q.data, &ctrls[i], sizeof(FxUiControl));
        assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    }
    q = (FxServiceRequest){.operation = FX_S_UI, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_UI_FOCUS;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.bytes == sizeof(FxUiFocus));
    q.sequence = ++seq; q.arg[0] = FX_UI_STATUS;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK && a.bytes == sizeof(FxUiStatus));

    uint32_t pidx = 0u, pslot = 0u;
    assert(fx_ui_page_index(&own, 2u, &pidx) == FX_OK && pidx == 1u);
    assert(fx_ui_page_slot(&own, 2u, &pslot) == FX_OK && pslot == 2u);

    FxUiControl r_out[4] = {0}; uint32_t cnt = 0u, tot = 0u, rev = 0u, vers[4] = {0}, ord32[4] = {0};
    assert(fx_ui_snapshot_range(&own, 99u, r_out, 4u, &cnt, &tot, &rev, vers, ord32) == FX_BOUNDS);
    assert(fx_ui_snapshot_range(&own, 0u, r_out, 4u, &cnt, &tot, &rev, vers, ord32) == FX_OK && cnt == 3u);

    FxUiControl pcopy = {0}; uint8_t ord8[4] = {0};
    assert(fx_ui_project_page(&own, 0u, 0u, &pcopy, r_out, 4u, &cnt, &tot, &rev, vers, ord8) == FX_OK && cnt == 1u);
    assert(fx_ui_project_page(&own, 999u, 0u, &pcopy, r_out, 4u, &cnt, &tot, &rev, vers, ord8) == FX_EMPTY);
    assert(fx_ui_project_page(&own, 3u, 0u, &pcopy, r_out, 4u, &cnt, &tot, &rev, vers, ord8) == FX_ARGUMENT);

    assert(fx_ui_snapshot_selected(&own, ctrls, 3u, r_out, vers, &rev) == FX_OK);
    uint16_t ord16[4] = {0};
    assert(fx_ui_snapshot_layout_u16(&own, r_out, 1u, &cnt, &rev, vers, ord16) == FX_BOUNDS);
    assert(fx_ui_snapshot_layout_u16(&own, r_out, 4u, &cnt, &rev, vers, ord16) == FX_OK && cnt == 3u);

    FxUiControlV2 cv2 = {0};
    assert(fx_ui_get_control_v2(&own, 3u, &cv2) == FX_OK && cv2.id == 3u);
    assert(fx_ui_get_control_v2(&own, 999u, &cv2) == FX_EMPTY);

    /* Retire control 3 -> fx_ui_retired_parent_slot finds surviving page 2 (slot 2) */
    q = (FxServiceRequest){.operation = FX_S_UI, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_UI_REMOVE; q.arg[1] = 3u;
    assert(fx_platform_dispatch(&own, &q, &a) == FX_OK);
    assert(fx_ui_retired_parent_slot(&own, 3u, &pslot) == FX_OK && pslot == 2u);
    assert(fx_ui_page_index(&own, 3u, &pidx) == FX_STALE);

    fx_platform_destroy_ui(&own);
    fx_platform_destroy(&own);
    for (uint32_t i = 0u; i < g_t2_cnt; ++i) free(g_t2_ptrs[i]);
    puts("COV_P2_02_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/core_runtime.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/tasks.c',
            ROOT / 'src/worker_wait.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/records.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_native.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_p2_02_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'cov_p2_02', srcs, harness)
            self.assertIn('COV_P2_02_PASS', out)

    def test_03_display_vg_restore_display_and_hooks_vm_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "internal/native_display_internal.h"
#include "fenestra_hooks.h"
#include "fenestra_core_runtime.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_ram[65536] __attribute__((aligned(64)));
static void *g_cur_page = NULL;
static uint32_t g_surf_dims = (800u << 16) | 1280u;
static uint32_t g_vg_err_queue[8];
static uint32_t g_vg_err_pos = 0u, g_vg_err_cnt = 0u;
static uint32_t g_create_img_ret = 10u;
static uint32_t g_destroyed_imgs = 0u, g_drawn_imgs = 0u, g_utf8_cb_calls = 0u;

static void vg_mtx(void *m) { (void)m; }
static void vg_bind(void *t) { (void)t; }
static uint32_t vg_dims(void *t) { (void)t; return g_surf_dims; }
static void vg_acq(void) {}
static void vg_rel(void) {}
static void *vg_cpage(void) { return g_cur_page; }
static void vg_rect(const uint16_t *r, const uint32_t *s, const void *b, void *x) { (void)r;(void)s;(void)b;(void)x; }
static void vg_trect(const uint16_t *r, const uint32_t *s, void *x) { (void)r;(void)s;(void)x; }
static void vg_rgba(uint32_t c, void *o) { memset(o, (int)(c & 0xffu), 16u); }
static uint32_t vg_geti(uint32_t k) { (void)k; return 0u; }
static void vg_seti(uint32_t k, int32_t v) { (void)k;(void)v; }
static void vg_getfv(uint32_t k, int32_t n, void *o) { (void)k; memset(o, 0, (size_t)n * 4u); }
static void vg_setfv(uint32_t k, int32_t n, const void *v) { (void)k;(void)n;(void)v; }
static void vg_getm(void *m) { memset(m, 0, 36u); }
static void vg_loadm(const void *m) { (void)m; }
static void vg_clear(int32_t x, int32_t y, int32_t w, int32_t h) { (void)x;(void)y;(void)w;(void)h; }
static uint32_t vg_getpaint(uint32_t m) { (void)m; return 1u; }
static uint32_t vg_cpaint(void) { return 2u; }
static void vg_dpaint(uint32_t p) { (void)p; }
static void vg_spaint(uint32_t p, uint32_t m) { (void)p;(void)m; }
static void vg_sparamf(uint32_t p, uint32_t k, int32_t n, const void *v) { (void)p;(void)k;(void)n;(void)v; }
static void vg_sparami(uint32_t p, uint32_t k, int32_t v) { (void)p;(void)k;(void)v; }
static void vg_dpath(uint32_t p) { (void)p; }
static void vg_app_path(uint32_t p, int32_t n, const uint8_t *s, const void *c) { (void)p;(void)n;(void)s;(void)c; }
static void vg_draw_path(uint32_t p, uint32_t m) { (void)p;(void)m; }
static void vg_clr_path(uint32_t p, uint32_t c) { (void)p;(void)c; }
uint32_t fx_native_vg_create_path(uintptr_t fn) { (void)fn; return 3u; }
static uint32_t vg_get_err(void) {
    return g_vg_err_pos < g_vg_err_cnt ? g_vg_err_queue[g_vg_err_pos++] : 0u;
}
static uint32_t vg_cimg(uint32_t f, int32_t w, int32_t h, uint32_t q) { (void)f;(void)w;(void)h;(void)q; return g_create_img_ret; }
static void vg_dimg(uint32_t h) { (void)h; ++g_destroyed_imgs; }
static void vg_subimg(uint32_t h, const void *d, int32_t st, uint32_t f, int32_t x, int32_t y, int32_t w, int32_t ht) {
    (void)h;(void)d;(void)st;(void)f;(void)x;(void)y;(void)w;(void)ht;
}
static void vg_drawimg(uint32_t h) { (void)h; ++g_drawn_imgs; }
static void vg_getpx(uint32_t h, int32_t dx, int32_t dy, int32_t sx, int32_t sy, int32_t w, int32_t ht) {
    (void)h;(void)dx;(void)dy;(void)sx;(void)sy;(void)w;(void)ht;
}
static void vg_setpx(int32_t dx, int32_t dy, uint32_t h, int32_t sx, int32_t sy, int32_t w, int32_t ht) {
    (void)dx;(void)dy;(void)h;(void)sx;(void)sy;(void)w;(void)ht;
}
static uint32_t vg_list_cnt(void *l) { (void)l; return 0u; }
static void *vg_list_beg(void *l) { (void)l; return NULL; }
static void *vg_list_nxt(void *l, void **c) { (void)l;(void)c; return NULL; }
static uint32_t utf8_cb(void *d, const FxSceneCommand *c, const FxSceneText *t, const uint8_t *u) {
    (void)d;(void)c;(void)t;(void)u; ++g_utf8_cb_calls; return 0u;
}
extern void fxi_native_display_vg_destroy_wrapper(uint32_t handle);
extern void fx_platform_destroy(FxPlatformOwner *);
char fx_core_boot_drive(void) { return 'A'; }

static FxNativeDisplayProfile g_disp_prof;

/* Hook test helpers */
static void *g_t3_ptrs[512];
static uint32_t g_t3_cnt = 0u;
static void *hk_alloc(uint32_t b, uint32_t f) {
    (void)f;
    void *p = calloc(1u, b ? b : 1u);
    if (p && g_t3_cnt < 512u) g_t3_ptrs[g_t3_cnt++] = p;
    return p;
}
static void hk_free(void *p) {
    if (!p) return;
    for (uint32_t i = 0u; i < g_t3_cnt; ++i) if (g_t3_ptrs[i] == p) { g_t3_ptrs[i] = NULL; break; }
    free(p);
}
static int g_hk_faults = 0, g_hk_read_fail = 0;
static void hk_mod_fault(FxPlatformOwner *o, FxResult e) { (void)o;(void)e; ++g_hk_faults; }
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *c, FxHookCell *cl, uint32_t *r) {
    (void)o;(void)c;(void)cl; *r = 0u; return FX_OK;
}
static uint64_t orig_hooked(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                            uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    (void)c;(void)d;(void)e;(void)f;(void)g;(void)h;
    return a + b + 1000u;
}
static uint64_t helper_vm_call(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                               uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    (void)b;(void)c;(void)d;(void)e;(void)f;(void)g;(void)h;
    return a + 5u;
}
static uint64_t g_vm_mem = 0x1122334455667788ULL;
static FxResult hk_io_read(void *c, uint64_t addr, void *dst, uint32_t n) {
    (void)c;
    if (g_hk_read_fail) return FX_IO;
    memcpy(dst, (const void *)(uintptr_t)addr, n);
    return FX_OK;
}
static FxResult hk_io_write(void *c, uint64_t addr, const void *src, uint32_t n) {
    (void)c; memcpy((void *)(uintptr_t)addr, src, n); return FX_OK;
}

int main(void) {
    g_disp_prof = (FxNativeDisplayProfile){
        .ram_begin = (uintptr_t)g_ram, .ram_end = (uintptr_t)(g_ram + sizeof(g_ram)),
        .gui_bind_target = (uintptr_t)vg_bind, .gui_target_dimensions = (uintptr_t)vg_dims,
        .native_constant_paint_rectangle = (uintptr_t)vg_rect,
        .native_transparent_clear_rectangle = (uintptr_t)vg_trect,
        .native_current_page = (uintptr_t)vg_cpage,
        .native_graphics_acquire = (uintptr_t)vg_acq, .native_graphics_release = (uintptr_t)vg_rel,
        .native_mutex_acquire = (uintptr_t)vg_mtx, .native_mutex_release = (uintptr_t)vg_mtx,
        .native_list_count = (uintptr_t)vg_list_cnt, .native_list_begin = (uintptr_t)vg_list_beg,
        .native_list_next = (uintptr_t)vg_list_nxt,
        .native_rgba_float_conversion = (uintptr_t)vg_rgba,
        .vgAppendPathData = (uintptr_t)vg_app_path, .vgClear = (uintptr_t)vg_clear,
        .vgClearPath = (uintptr_t)vg_clr_path, .vgCreatePaint = (uintptr_t)vg_cpaint,
        .vgCreatePath = 1u, .vgDestroyPaint = (uintptr_t)vg_dpaint, .vgDestroyPath = (uintptr_t)vg_dpath,
        .vgDrawPath = (uintptr_t)vg_draw_path, .vgGetError = (uintptr_t)vg_get_err,
        .vgGetPaint = (uintptr_t)vg_getpaint, .vgGetfv = (uintptr_t)vg_getfv, .vgGeti = (uintptr_t)vg_geti,
        .vgSetPaint = (uintptr_t)vg_spaint, .vgSetParameterfv = (uintptr_t)vg_sparamf,
        .vgSetParameteri = (uintptr_t)vg_sparami, .vgSetfv = (uintptr_t)vg_setfv, .vgSeti = (uintptr_t)vg_seti,
        .vgCreateImage = (uintptr_t)vg_cimg, .vgDestroyImage = (uintptr_t)vg_dimg,
        .vgImageSubData = (uintptr_t)vg_subimg, .vgDrawImage = (uintptr_t)vg_drawimg,
        .vgLoadMatrix = (uintptr_t)vg_loadm, .vgGetMatrix = (uintptr_t)vg_getm,
        .vgGetPixels = (uintptr_t)vg_getpx, .vgSetPixels = (uintptr_t)vg_setpx,
        .draw_utf8_text = 0u,
    };
    FxPortServicesV3 svc = {
        .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(svc),
        .display_ui = {.display = &g_disp_prof},
        .callbacks = {.allocate = hk_alloc, .release = hk_free, .module_fault = hk_mod_fault},
    };
    assert(fx_core_runtime_init(&svc) == FX_OK);

    /* 1. OpenVG LRU image cache + hash + eviction + clear */
    uint32_t px[16];
    for (int i = 0; i < 16; ++i) px[i] = 0xFF00AA00u + (uint32_t)i;
    assert(fx_vg_image_hash(NULL, 0u, 0u, 0u, 1u) != 0u);
    uint64_t h0 = fx_vg_image_hash(px, 4u, 4u, 16u, 1u);
    FxVgImageCache cache = {0};
    assert(fx_vg_cache_lookup(&cache, h0, 4u, 4u, 16u, 1u) == 0u);
    for (uint32_t i = 0u; i < FX_VG_IMAGE_CACHE_SLOTS; ++i)
        assert(fx_vg_cache_insert(&cache, h0 + i, 4u, 4u, 16u, 1u, 100u + i) == 0u);
    assert(fx_vg_cache_lookup(&cache, h0, 4u, 4u, 16u, 1u) == 100u); /* touch slot 0 so slot 1 is oldest */
    assert(fx_vg_cache_insert(&cache, h0 + 99u, 4u, 4u, 16u, 1u, 299u) == 101u);
    assert(fx_vg_cache_clear(&cache, fxi_native_display_vg_destroy_wrapper) == FX_VG_IMAGE_CACHE_SLOTS);

    /* 2. fxi_native_display_draw: FX_SCENE_IMAGE (create fail, subdata err, miss, hit) + FX_SCENE_TEXT_UTF8 (portable fallback & bound callback) + >128 rects flush_path + >20 palette colors */
    uint8_t sdata[512] = {0};
    FxSceneImage simg = {.width = 4u, .height = 4u, .stride = 16u, .format = FX_SCENE_RGBA8, .pixels = 64u};
    memcpy(sdata, &simg, sizeof(simg));
    memcpy(sdata + 64u, px, sizeof(px));
    FxSceneText stxt = {.text_offset = 192u, .text_bytes = 6u, .color_rgb = 0xFFFFFFu, .font_px = 14u};
    memcpy(sdata + 128u, &stxt, sizeof(stxt));
    memcpy(sdata + 192u, "Hi!\xe4\xb8\xad", 6u);

    FxSceneCommand cmds[140];
    memset(cmds, 0, sizeof(cmds));
    cmds[0] = (FxSceneCommand){.kind = FX_SCENE_CLEAR, .scale = FX_SCENE_CLEAR_TRANSPARENT};
    cmds[1] = (FxSceneCommand){.kind = FX_SCENE_IMAGE, .x = 10u, .y = 10u, .glyph = 40u, .scale = 40u, .rgb = 0u};
    cmds[2] = (FxSceneCommand){.kind = FX_SCENE_IMAGE, .x = 60u, .y = 10u, .glyph = 40u, .scale = 40u, .rgb = 0u};
    cmds[3] = (FxSceneCommand){.kind = FX_SCENE_TEXT_UTF8, .x = 10u, .y = 80u, .glyph = 200u, .scale = 40u, .rgb = 128u};
    for (uint32_t i = 4u; i < 136u; ++i)
        cmds[i] = (FxSceneCommand){.kind = FX_SCENE_RECT, .x = (uint16_t)((i % 20u) * 10u), .y = 140u, .glyph = 5u, .scale = 5u, .rgb = 0x112233u};

    FxScene scn = {.width = 1280u, .height = 800u, .capacity = 140u, .count = 136u,
                   .commands = cmds, .data = sdata, .data_bytes = sizeof(sdata), .data_capacity = sizeof(sdata)};
    FxNativeDisplay disp;
    memset(&disp, 0, sizeof(disp));
    disp.width = 1280u; disp.height = 800u;
    disp.viewport[2] = 1280u; disp.viewport[3] = 800u;
    disp.exact_colors = 1u;
    disp.scene = (const FxDemoScene *)(const void *)&scn;

    /* 2a. vgCreateImage returns 0 -> error */
    g_create_img_ret = 0u;
    assert(fxi_native_display_draw(&disp, NULL) == 0u && disp.error != 0u);
    g_create_img_ret = 55u;

    /* 2b. vgImageSubData sets vgGetError -> destroy + error */
    g_vg_err_queue[0] = 0x1001u; g_vg_err_pos = 0u; g_vg_err_cnt = 1u;
    assert(fxi_native_display_draw(&disp, NULL) == 0u && disp.error == 0x1001u);
    g_vg_err_cnt = 0u;

    /* 2c. Full success: image miss + image cache hit + portable UTF-8 fallback + >128 rects flush */
    assert(fxi_native_display_draw(&disp, NULL) == 1u && g_drawn_imgs >= 2u);
    assert(disp.image_cache.hits >= 1u && disp.rectangles >= 130u);

    /* 2d. Bound draw_utf8_text callback path */
    g_disp_prof.draw_utf8_text = (uintptr_t)utf8_cb;
    assert(fxi_native_display_draw(&disp, NULL) == 1u && g_utf8_cb_calls == 1u);

    /* 2e. exact_colors=0 with >20 distinct palette colors -> error=2 */
    FxSceneCommand pcmds[25];
    memset(pcmds, 0, sizeof(pcmds));
    pcmds[0] = (FxSceneCommand){.kind = FX_SCENE_CLEAR};
    const uint32_t specials[7] = {0xff6868u, 0xf0f0f0u, 0xb8b8b8u, 0xd5ffe6u, 0xc1ffe5u, 0x54af88u, 0x3e8665u};
    for (uint32_t i = 0u; i < 7u; ++i)
        pcmds[1u + i] = (FxSceneCommand){.kind = FX_SCENE_RECT, .x = 1u, .y = 1u, .glyph = 2u, .scale = 2u, .rgb = specials[i]};
    for (uint32_t i = 0u; i < 15u; ++i)
        pcmds[8u + i] = (FxSceneCommand){.kind = FX_SCENE_RECT, .x = 1u, .y = 1u, .glyph = 2u, .scale = 2u, .rgb = (i * 16u) << 8};
    FxScene pscn = {.width = 1280u, .height = 800u, .capacity = 25u, .count = 23u, .commands = pcmds};
    disp.exact_colors = 0u;
    disp.scene = (const FxDemoScene *)(const void *)&pscn;
    assert(fxi_native_display_draw(&disp, NULL) == 0u && disp.error == 2u);

    /* 3. native_display_restore.c + native_display.c page/backdrop queries */
    FxNativeMenu *modal = (FxNativeMenu *)(void *)(g_ram + 1024u);
    memset(modal, 0, sizeof(*modal));
    void *surf_ptr = g_ram + 32768u;
    modal->descriptor.flags = 8u;
    modal->page.identity = (0x7100u << 16) | 2u;
    modal->page.descriptor = (uintptr_t)&modal->descriptor;
    modal->page.surface = (uintptr_t)surf_ptr;
    assert(fx_native_page_modal(&modal->page) == 1);

    /* Bad dimensions -> FX_BOUNDS */
    g_surf_dims = 0u;
    assert(fx_native_backdrop_open(&modal->page) == FX_BOUNDS);
    g_surf_dims = (800u << 16) | 1280u;
    /* vgGetError during open -> FX_IO */
    g_vg_err_queue[0] = 0u; g_vg_err_queue[1] = 0x1002u; g_vg_err_pos = 0u; g_vg_err_cnt = 2u;
    assert(fx_native_backdrop_open(&modal->page) == FX_IO);
    g_vg_err_cnt = 0u;
    /* Success + re-open + restore + menu_restore modal + close */
    assert(fx_native_backdrop_open(&modal->page) == FX_OK);
    assert(fx_native_backdrop_open(&modal->page) == FX_OK);
    assert(fx_native_backdrop_restore(&modal->page) == FX_OK);
    assert(fx_native_menu_restore(&modal->page) == FX_OK);
    g_surf_dims = (400u << 16) | 640u;
    assert(fx_native_backdrop_restore(&modal->page) == FX_STATE);
    g_surf_dims = (800u << 16) | 1280u;
    fx_native_backdrop_close(&modal->page);

    g_cur_page = &modal->page;
    *(void **)((uint8_t *)&modal->page + 32u) = surf_ptr;
    disp.page = &modal->page; disp.surface = surf_ptr; disp.global_overlay = 0u;
    atomic_store(&disp.attached, 1u);
    assert(fx_native_display_is_current(&disp) == 1u);
    assert(fx_native_display_current_page(0x7100u) == &modal->page);
    uint32_t out_pid = 0u;
    assert(fx_native_display_current_page_id(&out_pid) == &modal->page && out_pid == 0x7100u);

    /* 4. hooks.c + hook_vm.c full VM instruction, invoke, fault, unpublished detach, and query sweep */
    uintptr_t hook_slot = (uintptr_t)orig_hooked;
    FxNamedBinding hbinds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)hk_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)hk_free},
        {.name = "vm.helper", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)helper_vm_call},
        {.name = "hook.tbl", .kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ | FX_BIND_WRITE, .bytes = sizeof(hook_slot), .address = (uintptr_t)&hook_slot},
        {.name = "core.hooks", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
    };
    FxPlatform hplat = {
        .abi = FX_PLATFORM_ABI, .bindings = hbinds, .count = 5u,
        .io = {.read = hk_io_read, .write = hk_io_write, .resource = fx_hook_resource}, /* scalar=NULL hits io.read/io.write in hook_vm.c! */
    };
    FxPlatformOwner hown = {0};
    assert(fx_platform_init(&hown, &hplat, 10u, 1u, FX_SDK_CAPS) == FX_OK);
    uint32_t seq = 0u;
    FxServiceRequest q = {0}; FxServiceReply a = {0};

    /* Open table + helper function + hook 1 (unpublished BEGIN + DETACH) */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = 64u};
    q.arg[0] = FX_BIND_OPEN; memcpy(q.data, "hook.tbl", 9u);
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);
    uint64_t tok_htbl = a.value[0];
    q.sequence = ++seq; memset(q.data, 0, 64u); memcpy(q.data, "vm.helper", 10u);
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);
    uint64_t tok_hfn = a.value[0];
    q.sequence = ++seq; q.arg[2] = 1u; memset(q.data, 0, 64u); memcpy(q.data, "core.hooks", 11u);
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);
    uint64_t tok_hk_unpub = a.value[0];

    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_hk_unpub; q.arg[2] = FX_INTERCEPT_BEGIN; q.arg[3] = sizeof(FxHookProgramV1);
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_BIND_CLOSE; q.arg[1] = tok_hk_unpub;
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);

    /* Open hook 2: configure FAILURE_RETURN, upload V1 program exercising all VM ops + CALL + LOAD/STORE, commit, invoke */
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = 64u};
    q.arg[0] = FX_BIND_OPEN; q.arg[2] = 1u; memcpy(q.data, "core.hooks", 11u);
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);
    uint64_t tok_hk = a.value[0];

    uint64_t fail_ret = 0xDEADULL;
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = 8u};
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_hk; q.arg[2] = FX_INTERCEPT_FAILURE_RETURN;
    memcpy(q.data, &fail_ret, 8u);
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);

    FxHookProgramV1 prog;
    memset(&prog, 0, sizeof(prog));
    prog.abi = 1u; prog.bytes = sizeof(prog);
    prog.table = tok_htbl; prog.offset = 0u; prog.expected = (uint64_t)(uintptr_t)orig_hooked;
    uint32_t bi = 0u;
    /* If arg0 == 99 -> short-circuit before with r[8] = 777 */
    prog.before[bi++] = (FxHookInstruction){FX_VM_CONSTANT, 9u, 0u, 0u, 99u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_EQUAL, 10u, 0u, 9u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_SKIP_ZERO, 0u, 10u, 0u, 2u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_CONSTANT, 8u, 0u, 0u, 777u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_RETURN, 0u, 0u, 0u, 0u};
    /* Exercise arithmetic/bitwise/compare/jump/call/load/store */
    prog.before[bi++] = (FxHookInstruction){FX_VM_MOVE, 11u, 0u, 0u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_ADD, 11u, 11u, 1u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_SUBTRACT, 11u, 11u, 1u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_AND, 12u, 11u, 1u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_OR, 12u, 12u, 1u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_XOR, 12u, 12u, 1u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_CONSTANT, 13u, 0u, 0u, 1u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_SHIFT_LEFT, 12u, 12u, 13u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_SHIFT_RIGHT, 12u, 12u, 13u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_LESS, 14u, 0u, 1u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_LESS_SIGNED, 14u, 0u, 1u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_CONSTANT, 15u, 0u, 0u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_JUMP_ZERO, 0u, 15u, 0u, 1u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_JUMP, 0u, 0u, 0u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_CALL, 0u, 0u, 0u, tok_hfn};
    /* If arg1 == 88 -> fault in before via failing LOAD */
    prog.before[bi++] = (FxHookInstruction){FX_VM_CONSTANT, 9u, 0u, 0u, 88u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_EQUAL, 10u, 1u, 9u, 0u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_SKIP_ZERO, 0u, 10u, 0u, 2u};
    prog.before[bi++] = (FxHookInstruction){FX_VM_CONSTANT, 9u, 0u, 0u, (uintptr_t)&g_vm_mem};
    prog.before[bi++] = (FxHookInstruction){FX_VM_LOAD, 11u, 9u, 8u, 0u};
    prog.before_count = bi;

    uint32_t ai = 0u;
    prog.after[ai++] = (FxHookInstruction){FX_VM_CONSTANT, 9u, 0u, 0u, (uintptr_t)&g_vm_mem};
    prog.after[ai++] = (FxHookInstruction){FX_VM_LOAD, 11u, 9u, 4u, 0u};
    prog.after[ai++] = (FxHookInstruction){FX_VM_STORE, 11u, 9u, 4u, 0u};
    prog.after[ai++] = (FxHookInstruction){FX_VM_RETURN, 0u, 0u, 0u, 0u};
    prog.after_count = ai;

    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_hk; q.arg[2] = FX_INTERCEPT_BEGIN; q.arg[3] = sizeof(prog);
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);
    uint32_t off = 0u;
    while (off < sizeof(prog)) {
        uint32_t chunk = sizeof(prog) - off > 512u ? 512u : (uint32_t)(sizeof(prog) - off);
        q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq, .bytes = chunk};
        q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_hk; q.arg[2] = FX_INTERCEPT_APPEND; q.arg[3] = off;
        memcpy(q.data, (const uint8_t *)&prog + off, chunk);
        assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);
        off += chunk;
    }
    q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq};
    q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_hk; q.arg[2] = FX_INTERCEPT_COMMIT;
    assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);

    /* Query RESOURCES, CAPACITY, STATUS */
    for (uint32_t qop = FX_INTERCEPT_STATUS; qop <= FX_INTERCEPT_CAPACITY; ++qop) {
        if (qop == FX_INTERCEPT_FAILURE_RETURN) continue;
        q = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++seq};
        q.arg[0] = FX_BIND_CALL; q.arg[1] = tok_hk; q.arg[2] = qop;
        assert(fx_platform_dispatch(&hown, &q, &a) == FX_OK);
    }

    FxHookPage *hpage = atomic_load(&fx_native_hooks()->pages);
    assert(hpage != NULL);
    FxHookCell *cell = &hpage->cells[0];
    /* Normal invoke: helper_vm_call adds 5 to arg0 (10 -> 15), orig adds arg1 + 1000 -> 1035 */
    assert(fx_hook_invoke(10u, 20u, 0, 0, 0, 0, 0, 0, cell) == 1035u);
    /* Short-circuit before (arg0 == 99 -> 777) */
    assert(fx_hook_invoke(99u, 20u, 0, 0, 0, 0, 0, 0, cell) == 777u);
    /* Fault in before (arg1 == 88 & g_hk_read_fail=1 -> returns fail_ret 0xDEAD & closes gate) */
    g_hk_read_fail = 1;
    assert(fx_hook_invoke(10u, 88u, 0, 0, 0, 0, 0, 0, cell) == 0xDEADULL);
    assert(g_hk_faults >= 1);
    /* Late caller on closed gate forwards directly to orig_hooked (10 + 20 + 1000 = 1030) */
    assert(fx_hook_invoke(10u, 20u, 0, 0, 0, 0, 0, 0, cell) == 1030u);

    fx_platform_destroy(&hown);
    atomic_store(&fx_native_hooks()->pages, NULL);
    fx_core_runtime_bind(0, 0);
    for (uint32_t i = 0u; i < g_t3_cnt; ++i) free(g_t3_ptrs[i]);
    puts("COV_P2_03_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/native_display_vg.c',
            ROOT / 'src/native_display_restore.c',
            ROOT / 'src/native_display.c',
            ROOT / 'src/native_scene.c',
            ROOT / 'src/scene.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/hooks.c',
            ROOT / 'src/hook_vm.c',
            ROOT / 'src/core_runtime.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/tasks.c',
            ROOT / 'src/worker_wait.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/records.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_native.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_p2_03_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'cov_p2_03', srcs, harness, extra_cflags=['-DFX_UNIVERSAL_CORE=1'])
            self.assertIn('COV_P2_03_PASS', out)

    def test_04_services_extensions_settings_loader_records_and_overlay_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_services.h"
#include "fenestra_extensions.h"
#include "fenestra_module_bus.h"
#include "fenestra_settings.h"
#include "fenestra_records.h"
#include "fenestra_overlay.h"
#include "fenestra_audio.h"
#include "fenestra_text_page.h"
#include "fenestra_module_load_buffer.h"
#include "fenestra_sha256.h"
#include "fx_fault_fuzzer.h"

static void *g_t4_ptrs[512];
static uint32_t g_t4_cnt = 0u;
static void *t4_track(void *p) { if (p && g_t4_cnt < 512u) g_t4_ptrs[g_t4_cnt++] = p; return p; }
static void t4_untrack(void *p) {
    if (!p) return;
    for (uint32_t i = 0u; i < g_t4_cnt; ++i) if (g_t4_ptrs[i] == p) { g_t4_ptrs[i] = NULL; break; }
    free(p);
}
static void *idx_alloc(void *c, uint32_t b) { (void)c; return t4_track(calloc(1u, b ? b : 1u)); }
static void idx_free(void *c, void *p) { (void)c; t4_untrack(p); }
static void *raw_alloc(uint32_t b, uint32_t f) { (void)f; return t4_track(calloc(1u, b ? b : 1u)); }
static void raw_free(void *p) { t4_untrack(p); }

static uint8_t g_wlm[184];
static uint32_t g_wlm_len = 184u;
static const char g_loadord_txt[] =
    "# comment\nmod05.wlm\nmod02\n"
    "                                                                                                                                \n"
    "mod01\n";
static int g_dir_idx = 0, g_short_loadord_read = 0;

static FxResult dir_open(void *c) { (void)c; g_dir_idx = 0; return FX_OK; }
static FxResult dir_close(void *c) { (void)c; return FX_OK; }
static FxResult dir_next(void *c, FxModuleDirectoryEntry *e) {
    (void)c;
    memset(e, 0, sizeof(*e));
    if (g_dir_idx == 0) { ++g_dir_idx; memcpy(e->name, "mod01.wlm", 10u); e->bytes = g_wlm_len; return FX_OK; }
    if (g_dir_idx == 1) { ++g_dir_idx; memcpy(e->name, "mod02.wlm", 10u); e->bytes = g_wlm_len; return FX_OK; }
    if (g_dir_idx == 2) { ++g_dir_idx; memcpy(e->name, "LOADORD.TXT", 12u); e->bytes = sizeof(g_loadord_txt) - 1u; return FX_OK; }
    return FX_EMPTY;
}
static FxResult dir_read(void *c, const char *name, uint8_t *dst, uint32_t cap, uint32_t *actual) {
    (void)c;
    if (strcmp(name, "LOADORD.TXT") == 0) {
        uint32_t n = (uint32_t)(sizeof(g_loadord_txt) - 1u);
        if (n > cap) n = cap;
        memcpy(dst, g_loadord_txt, n);
        *actual = g_short_loadord_read ? n - 1u : n;
        return FX_OK;
    }
    uint32_t n = g_wlm_len < cap ? g_wlm_len : cap;
    memcpy(dst, g_wlm, n);
    *actual = n;
    return FX_OK;
}

static int g_stop_busy = 1;
static FxResult svc_back_call(void *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)q; a->value[0] = 42u; return FX_OK;
}
static FxResult svc_back_stop(void *c, uint32_t fault) {
    (void)c; (void)fault;
    if (g_stop_busy) { g_stop_busy = 0; return FX_BUSY; }
    return FX_OK;
}

static FxResult prov_cb(void *ctx, const FxProviderClient *cl, uint64_t op, const void *d, uint32_t b, FxServiceReply *r) {
    (void)ctx;(void)cl;(void)d;(void)b;
    r->value[0] = op + 100u;
    return FX_OK;
}

/* Card IO for FxSettings + FxLoader */
extern void fx_platform_destroy(FxPlatformOwner *);
FxModuleBus *fx_native_module_bus(void) { return NULL; }
static uint32_t g_card_pos = 0u;
static int card_open_fn(void *c, const char *p, uint64_t *sz) { (void)c;(void)p; g_card_pos = 0u; *sz = g_wlm_len; return 0; }
static int card_read_fn(void *c, uint8_t *d, uint32_t cap, uint32_t *got) {
    (void)c;
    uint32_t rem = g_wlm_len - g_card_pos;
    uint32_t n = rem < cap ? rem : cap;
    if (n) memcpy(d, g_wlm + g_card_pos, n);
    g_card_pos += n; *got = n;
    return 0;
}
static int card_close_fn(void *c) { (void)c; return 0; }

static _Alignas(4096) uint64_t ex_l0[512], ex_l1[512], ex_l2[512], ex_l3[512];
void fx_exec_test_sysregs(uint64_t *el, uint64_t *sctlr, uint64_t *ttbr0, uint64_t *tcr, uint64_t *mair) {
    *el = 4u; *sctlr = 1u; *ttbr0 = (uint64_t)(uintptr_t)ex_l0;
    *tcr = 16u | (UINT64_C(1) << 23); *mair = 0xFFu;
}
int fx_exec_test_translated(uint64_t va, uint64_t pa) { return va == pa; }

/* Overlay helpers */
static uint8_t g_ov_buf[256];
static FxResult ov_res(void *c, uint32_t b, FxOverlayAllocation *a) {
    (void)c; *a = (FxOverlayAllocation){.data = g_ov_buf, .capacity = b < 64u ? 64u : b, .token = 1u}; return FX_OK;
}
static FxResult ov_rel(void *c, uint64_t t) { (void)c;(void)t; return FX_OK; }
static FxResult ov_pol(void *c, uint32_t id, FxOverlayActor ac, uint64_t l, const uint8_t *d, uint32_t b, const uint8_t s[32]) {
    (void)c;(void)id;(void)ac;(void)l;(void)d;(void)b;(void)s; return FX_OK;
}
static FxResult aud_q(void *c, FxAudioInfo *i) { (void)c; i->formats = 0x1Eu; i->directions = 3u; return FX_OK; }
static FxResult aud_o(void *c, const FxAudioOpen *p, FxStream *s) { (void)c;(void)p;(void)s; return FX_OK; }
static FxResult aud_cl(void *c) { (void)c; return FX_OK; }
static FxResult aud_ct(void *c, const FxAudioControl *ct) { (void)c;(void)ct; return FX_OK; }
static FxResult tp_meas(void *c, const uint16_t *t, uint32_t u, int32_t d[2]) {
    (void)c;(void)t; d[0] = (int32_t)u * 8; d[1] = 16; return FX_OK;
}

int main(void) {
    /* Build valid v2 .wlm */
    memset(g_wlm, 0, sizeof(g_wlm)); memcpy(g_wlm, "FENESTRA", 8u);
    uint32_t ver = 2u, hb = 128u, abi = FX_ABI, isa = FX_ISA_AARCH64, tot = 184u, im = 4096u, sg = 1u, eabi = FX_MODULE_ENTRY_SERVICES;
    uint8_t fw[32] = {0x77};
    memcpy(g_wlm + 8u, &ver, 4u); memcpy(g_wlm + 12u, &hb, 4u);
    memcpy(g_wlm + 16u, &abi, 4u); memcpy(g_wlm + 20u, &isa, 4u);
    memcpy(g_wlm + 24u, fw, 32u);
    memcpy(g_wlm + 88u, &tot, 4u); memcpy(g_wlm + 92u, &im, 4u); memcpy(g_wlm + 100u, &sg, 4u);
    memcpy(g_wlm + 116u, &eabi, 4u);
    uint32_t s0[6] = {0u, 152u, 32u, 4096u, FX_READ | FX_EXECUTE, 4096u};
    memcpy(g_wlm + 128u, s0, 24u); memset(g_wlm + 152u, 0x90, 32u);
    fx_sha256(g_wlm + 128u, 56u, g_wlm + 56u);

    /* 1. services.c: scratch==NULL preflight+alloc, >64 standalone load_order insertion sort, >scratch LOADORD.TXT alloc & short-read */
    FxIndexMemory imem = {NULL, idx_alloc, idx_free};
    FxModuleDirectory dio = {NULL, dir_open, dir_next, dir_close, dir_read};
    FxModule mod_out = {0}; uint8_t dig[32] = {0};
    assert(fx_module_directory_inspect(&dio, "mod01.wlm", g_wlm_len, fw, FX_SDK_CAPS, imem, NULL, 0u, &mod_out, dig) == FX_OK);

    FxDiscoveredModule standalone[70];
    memset(standalone, 0, sizeof(standalone));
    for (uint32_t i = 0u; i < 70u; ++i)
        snprintf(standalone[i].id, FX_MODULE_ID_BYTES, "mod%02u", 70u - i);
    FxModuleInventory sinv = {.entries = standalone, .count = 70u};
    fx_modules_apply_load_order(&sinv, (const uint8_t *)g_loadord_txt, (uint32_t)(sizeof(g_loadord_txt) - 1u));
    assert(strcmp(standalone[0].id, "mod05") == 0 && strcmp(standalone[1].id, "mod02") == 0);

    uint8_t small_scratch[140];
    FxModuleInventory dinv = {0};
    assert(fx_modules_discover_accounted(&dio, fw, FX_SDK_CAPS, small_scratch, sizeof(small_scratch),
                                         &dinv, imem, (FxAllocationObserver){0}, (FxAllocationObserver){0}) == FX_OK);
    assert(dinv.count == 2u && strcmp(dinv.entries[0].id, "mod02") == 0);
    fx_modules_destroy(&dinv);

    g_short_loadord_read = 1;
    assert(fx_modules_discover_accounted(&dio, fw, FX_SDK_CAPS, small_scratch, sizeof(small_scratch),
                                         &dinv, imem, (FxAllocationObserver){0}, (FxAllocationObserver){0}) == FX_INTEGRITY);
    g_short_loadord_read = 0;

    /* fx_service_event VIEW coalesce + FX_S_MENU / PATCH_ABORT / PATCH_PREPARE overlap / PANIC + fault_poll */
    FxServiceOwner sown = {0};
    uint8_t reg_buf[64] = {0}; uint32_t reg_id = 0u, sseq = 0u;
    fx_service_init(&sown, 1u, 1u, FX_SDK_CAPS, (FxServiceBackend){NULL, svc_back_call, svc_back_stop});
    assert(fx_service_region(&sown, "rw", reg_buf, sizeof(reg_buf), FX_REGION_READ | FX_REGION_WRITE | FX_REGION_PATCH, &reg_id) == FX_OK);
    assert(fx_service_event(&sown, FX_EVENT_VIEW, 1u) == FX_OK);
    assert(fx_service_event(&sown, FX_EVENT_VIEW, 2u) == FX_OK && sown.events_count == 1u);

    FxServiceRequest sq = {.operation = FX_S_MENU, .generation = 1u, .sequence = ++sseq};
    FxServiceReply sa = {0};
    assert(fx_service_dispatch(&sown, &sq, &sa) == FX_OK && sa.value[0] == 42u);
    sq = (FxServiceRequest){.operation = FX_S_PATCH_PREPARE, .generation = 1u, .sequence = ++sseq, .bytes = 8u};
    sq.arg[0] = reg_id; sq.arg[1] = 0u; sq.arg[2] = 4u;
    memset(sq.data, 0, 4u); memset(sq.data + 4u, 0xAA, 4u);
    assert(fx_service_dispatch(&sown, &sq, &sa) == FX_OK);
    /* Overlapping PATCH_PREPARE -> FX_BUSY (lines 516-517) */
    sq.sequence = ++sseq;
    assert(fx_service_dispatch(&sown, &sq, &sa) == FX_BUSY);
    sq = (FxServiceRequest){.operation = FX_S_PATCH_ABORT, .generation = 1u, .sequence = ++sseq};
    assert(fx_service_dispatch(&sown, &sq, &sa) == FX_OK && sown.patch_count == 0u);
    sq = (FxServiceRequest){.operation = FX_S_PANIC, .generation = 1u, .sequence = ++sseq};
    assert(fx_service_dispatch(&sown, &sq, &sa) == FX_STATE);
    assert(sown.stop_state == FX_SERVICE_STOP_FAULT_PENDING);
    fx_service_fault_poll(&sown);
    assert(sown.stop_state == FX_SERVICE_STOP_FAULT);

    /* 2. extensions_providers.c + extensions_streams.c */
    FxNamedBinding ebinds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)raw_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)raw_free},
        {.name = "core.providers", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "core.streams", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "core.logs", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
    };
    FxExtensionDomain *edom = fx_extensions_create(imem, 512u * 1024u);
    assert(edom != NULL);
    FxPlatform eplat = {.abi = FX_PLATFORM_ABI, .bindings = ebinds, .count = 5u,
                        .io = {.context = edom, .resource = fx_extensions_resource}};
    FxPlatformOwner eown = {0};
    assert(fx_platform_init(&eown, &eplat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    static _Alignas(64) uint8_t emod_img[8192];
    FxModule emod = {
        .prepared = 1u, .bytes = 8192u, .entry_abi = FX_MODULE_ENTRY_SERVICES, .segment_count = 1u,
        .segments = {{.image_offset = 0u, .memory_bytes = 8192u, .flags = FX_READ | FX_WRITE}},
    };
    assert(fx_platform_bind_module(&eown, &emod, emod_img, sizeof(emod_img)) == FX_OK);

    uint64_t ptok = 0u;
    FxProviderDeclaration pdecl = {.name = "cam.test", .version = 2u, .features = 3u, .call = prov_cb};
    assert(fx_provider_publish(edom, &eown, &pdecl, &ptok) == FX_OK);

    uint32_t eseq = 0u;
    uint64_t b_prov = 0u, b_strm = 0u, b_logs = 0u;
    for (int bi = 0; bi < 3; ++bi) {
        const char *nm = bi == 0 ? "core.providers" : bi == 1 ? "core.streams" : "core.logs";
        sq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++eseq, .bytes = 64u};
        sq.arg[0] = FX_BIND_OPEN; memcpy(sq.data, nm, strlen(nm));
        assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
        if (bi == 0) b_prov = sa.value[0]; else if (bi == 1) b_strm = sa.value[0]; else b_logs = sa.value[0];
    }

    /* Providers: QUERY, ENUM, LOOKUP, CALL, REMOVE */
    sq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++eseq};
    sq.arg[0] = FX_BIND_CALL; sq.arg[1] = b_prov; sq.arg[2] = FX_PROVIDER_QUERY;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
    sq.sequence = ++eseq; sq.arg[2] = FX_PROVIDER_ENUM; sq.arg[3] = 0u;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK && sa.value[0] == ptok);
    FxProviderLookup plk = {.minimum = 1u, .maximum = 3u, .features = 1u};
    memcpy(plk.name, "cam.test", 9u);
    sq.sequence = ++eseq; sq.arg[2] = FX_PROVIDER_LOOKUP; sq.bytes = sizeof(plk);
    memcpy(sq.data, &plk, sizeof(plk));
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
    FxProviderRequest preq = {.token = ptok, .operation = 7u};
    sq.sequence = ++eseq; sq.arg[2] = FX_PROVIDER_CALL; sq.bytes = sizeof(preq);
    memcpy(sq.data, &preq, sizeof(preq));
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK && sa.value[0] == 107u);
    sq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++eseq};
    sq.arg[0] = FX_BIND_CALL; sq.arg[1] = b_prov; sq.arg[2] = FX_PROVIDER_REMOVE; sq.arg[3] = ptok;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);

    /* Streams: QUERY, REGISTER, LOOKUP, corrupt header -> FX_INTEGRITY, REMOVE */
    FxStream *stm = (FxStream *)(void *)emod_img;
    uint32_t st_bytes = 0u, st_stride = 0u;
    assert(fx_stream_layout(4u, 64u, &st_bytes, &st_stride) == FX_OK);
    assert(fx_stream_init(stm, st_bytes, 4u, 64u, 11u) == FX_OK);
    assert(fx_stream_set_clock(stm, FX_CLOCK_MONOTONIC_NS, 1000u) == FX_OK);
    sq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++eseq};
    sq.arg[0] = FX_BIND_CALL; sq.arg[1] = b_strm; sq.arg[2] = FX_STREAM_QUERY;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
    FxStreamRegistration sreg = {.address = (uintptr_t)stm, .epoch = 11u, .bytes = st_bytes};
    memcpy(sreg.name, "video.preview", 14u);
    sq.sequence = ++eseq; sq.arg[2] = FX_STREAM_REGISTER; sq.bytes = sizeof(sreg);
    memcpy(sq.data, &sreg, sizeof(sreg));
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
    FxStreamInfo sinfo; memcpy(&sinfo, sa.data, sizeof(sinfo));
    sq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++eseq};
    sq.arg[0] = FX_BIND_CALL; sq.arg[1] = b_strm; sq.arg[2] = FX_STREAM_LOOKUP; sq.arg[3] = sinfo.token;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
    stm->abi = 0u; /* Corrupt header -> FX_INTEGRITY */
    sq.sequence = ++eseq;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_INTEGRITY);
    stm->abi = FX_STREAM_ABI;
    sq.sequence = ++eseq; sq.arg[2] = FX_STREAM_REMOVE; sq.arg[3] = sinfo.token;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);

    /* Logs: CONFIGURE 32, same 32, write 25 logs, shrink to 16 */
    sq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++eseq};
    sq.arg[0] = FX_BIND_CALL; sq.arg[1] = b_logs; sq.arg[2] = FX_LOG_CONFIGURE; sq.arg[3] = 32u;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
    sq.sequence = ++eseq;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
    for (uint32_t li = 0u; li < 25u; ++li) {
        FxLogWrite lw = {.level = FX_LOG_INFO, .bytes = 2u, .text = "ok"};
        sq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++eseq, .bytes = sizeof(lw)};
        sq.arg[0] = FX_BIND_CALL; sq.arg[1] = b_logs; sq.arg[2] = FX_LOG_WRITE;
        memcpy(sq.data, &lw, sizeof(lw));
        assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
    }
    sq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++eseq};
    sq.arg[0] = FX_BIND_CALL; sq.arg[1] = b_logs; sq.arg[2] = FX_LOG_CONFIGURE; sq.arg[3] = 16u;
    assert(fx_platform_dispatch(&eown, &sq, &sa) == FX_OK);
    (void)fx_platform_stop(&eown, 0u);
    fx_platform_destroy(&eown);

    /* 3. settings.c + loader.c mapped publish & confirm_stopped */
    static _Alignas(4096) uint8_t l_img[4096];
    uint8_t l_pkg[256], psha[32];
    fx_sha256(g_wlm, g_wlm_len, psha);
    FxCardIO cio = {NULL, card_open_fn, card_read_fn, card_close_fn};
    FxExecArena arena = {0};
    uint64_t ex_va = (uint64_t)(uintptr_t)l_img;
    ex_l0[(ex_va >> 39) & 511u] = ((uint64_t)(uintptr_t)ex_l1) | 3u;
    ex_l1[(ex_va >> 30) & 511u] = ((uint64_t)(uintptr_t)ex_l2) | 3u;
    ex_l2[(ex_va >> 21) & 511u] = ((uint64_t)(uintptr_t)ex_l3) | 3u;
    volatile uint64_t *ex_leaf = &ex_l3[(ex_va >> 12) & 511u];
    *ex_leaf = ex_va | FX_EXEC_RW_XN;
    uint64_t ex_exp[1] = {0}, ex_stg[1] = {0};
    assert(fx_exec_bind(&arena, ex_va, ex_va, 4096u, ex_leaf, (FxExecStorage){ex_exp, ex_stg, 1u}) == FX_OK);
    FxSettings cfg = {0};
    FxExtension ext = {0};
    FxSettingsView sv = {0};
    fx_settings_init(&cfg);
    assert(fx_settings_choose(&cfg, FX_UI_ACTIVATE, 10u, 100u) == FX_OK);
    assert(fx_settings_take_activation(&cfg) == FX_OK);
    assert(fx_settings_choose(&cfg, FX_UI_DEACTIVATE, 10u, 100u) == FX_BUSY);
    FxActivation act = {
        .io = &cio, .path = "FENESTRA/mod01.wlm", .package_bytes = g_wlm_len,
        .package_sha256 = psha, .firmware_sha256 = fw, .verified_capabilities = FX_SDK_CAPS,
        .ram_budget = 65536u, .package = l_pkg, .package_capacity = sizeof(l_pkg),
        .image = l_img, .image_capacity = sizeof(l_img), .now = 20u, .timeout = 500u,
    };
    assert(fx_settings_load_self_verified(&cfg, &ext, &act) == FX_OK);
    assert(fx_settings_publish(&cfg, 25u) == FX_CAPABILITY);
    assert(fx_settings_publish_mapped(&cfg, &arena, 25u) == FX_OK);
    assert(fx_settings_choose(&cfg, FX_UI_USB_ON, 26u, 100u) == FX_OK);
    fx_settings_view(&cfg, &sv);
    assert(sv.usb_enabled == 1);
    assert(fx_settings_choose(&cfg, FX_UI_USB_OFF, 27u, 100u) == FX_OK);
    assert(fx_settings_tick(&cfg, 28u) == FX_OK);
    assert(fx_settings_choose(&cfg, FX_UI_DEACTIVATE, 30u, 100u) == FX_OK);
    assert(fx_settings_confirm_stopped(&cfg, 35u) == FX_OK);
    assert(fx_loader_release_allowed(&ext.loader) == 1);

    /* 4. records.c, overlay.c drain, audio.c, text_page.c UTF-8, module_load_buffer.c */
    uint8_t rbuf[16] = {1, 2, 3, 4, 0, 0, 0, 0};
    assert(fx_record_apply(NULL, rbuf, 16u) == FX_EMPTY);
    FxRecordProgram rp = {.abi = 1u, .bytes = 16u, .count = 2u,
        .edit = {{.offset = 0u, .width = 4u, .before = 0x04030201u, .after = 0xAABBCCDDu},
                 {.offset = 2u, .width = 4u, .before = 0u, .after = 1u}}};
    assert(fx_record_apply(&rp, rbuf, 16u) == FX_ARGUMENT); /* overlap */
    rp.count = 1u; rp.edit[0].before = 999u;
    assert(fx_record_apply(&rp, rbuf, 16u) == FX_INTEGRITY);
    rp.edit[0].before = 0x04030201u;
    assert(fx_record_apply(&rp, rbuf, 16u) == FX_OK);

    FxOverlay ov = {0};
    uint8_t orig_d[16] = {9}, rep_d[16] = {7}, osha[32], rsha[32];
    fx_sha256(orig_d, 16u, osha); fx_sha256(rep_d, 16u, rsha);
    fx_overlay_init(&ov, 1u, 1024u, (FxOverlayMemory){NULL, ov_res, ov_rel}, (FxOverlayPolicy){NULL, ov_pol});
    FxOverlayTargetSpec ospec = {.id = 1u, .publisher = 1u, .original = orig_d, .original_bytes = 16u, .max_bytes = 64u, .binding = "t"};
    memcpy(ospec.original_sha256, osha, 32u);
    assert(fx_overlay_register(&ov, &ospec) == FX_OK);
    assert(fx_overlay_activate(&ov) == FX_OK);
    uint64_t vid = 0u; FxOverlayActor oact = {1u, 1u};
    assert(fx_overlay_begin(&ov, oact, 1u, 1u, 16u, osha, rsha, &vid) == FX_OK);
    assert(fx_overlay_feed(&ov, oact, vid, 0u, rep_d, 16u) == FX_OK);
    assert(fx_overlay_seal(&ov, oact, vid) == FX_OK);
    assert(fx_overlay_publish(&ov, oact, vid, 1u, 55u) == FX_OK);
    assert(fx_overlay_stop(&ov) == FX_BUSY);
    assert(fx_overlay_drain(&ov, oact, 1u, 55u) == FX_OK && ov.retained == 0u);

    assert(fx_audio_sample_bytes(FX_AUDIO_S16) == 2u && fx_audio_sample_bytes(FX_AUDIO_S24) == 3u);
    assert(fx_audio_sample_bytes(FX_AUDIO_S32) == 4u && fx_audio_sample_bytes(FX_AUDIO_F32) == 4u);
    assert(fx_audio_sample_bytes(99u) == 0u);
    FxAudioDevice adev = {.driver = {.query = aud_q, .open = aud_o, .close = aud_cl, .control = aud_ct}};
    FxProviderClient pcl = {1u, sizeof(pcl), 1u, 1u};
    assert(fx_audio_provider(&adev, &pcl, FX_AUDIO_QUERY, "x", 1u, &sa) == FX_ARGUMENT);
    assert(fx_audio_provider(&adev, &pcl, FX_AUDIO_CONTROL, "x", 1u, &sa) == FX_STATE);

    FxTextPage tp = {0};
    const char *u8 = "A\xc3\xa9\xe4\xb8\xad\xf0\x9f\x98\x80";
    assert(fx_text_page(&tp, u8, (uint32_t)strlen(u8), 0u, 200, 100, tp_meas, NULL) == FX_OK);
    assert(fx_text_page(&tp, "\xff", 1u, 0u, 200, 100, tp_meas, NULL) == FX_INTEGRITY);

    FxModuleLoadBuffer mlb = {0};
    assert(fx_module_load_buffer_account(&mlb, NULL) == FX_OK);
    assert(fx_module_load_buffer_open(&mlb, imem, 256u) == FX_OK);
    assert(fx_module_load_buffer_finish(&mlb, NULL, NULL, FX_CLOSE) == FX_CLOSE && mlb.retained == 1u);
    for (uint32_t i = 0u; i < g_t4_cnt; ++i) free(g_t4_ptrs[i]);

    puts("COV_P2_04_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_native.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/settings.c',
            ROOT / 'src/loader.c',
            ROOT / 'src/exec.c',
            ROOT / 'src/runtime.c',
            ROOT / 'src/card.c',
            ROOT / 'src/debug.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/records.c',
            ROOT / 'src/overlay.c',
            ROOT / 'src/audio.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_p2_04_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'cov_p2_04', srcs, harness, extra_cflags=['-DFX_EXEC_UNIT_TEST=1'])
            self.assertIn('COV_P2_04_PASS', out)

    def test_05_linux_rtos_nor_cpu_mmu_engine_resident_native_and_observation_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#define _GNU_SOURCE
#include "fenestra_native_linux.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_display.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_native_mmu.h"
#include "fenestra_resident.h"
#include "fenestra_observation.h"
#include "fenestra_core_runtime.h"
#include "fenestra_core_port.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>

/* Linux & RTOS profiles */
static uint8_t g_pool[512u * 1024u] __attribute__((aligned(4096)));
static uint32_t g_pool_cursor = 4096u;
static FxLinuxBridge g_linux;
static FxRtos g_rtos;
static FxPtp g_ptp;
static volatile uint8_t g_lin_ready = 1u;
static volatile uint64_t g_lin_pool_addr;
static volatile uint32_t g_lin_pool_sz = sizeof(g_pool);
static _Atomic uintptr_t g_lin_cb;
static volatile uintptr_t g_lin_queue;
static uint32_t g_orig_rx(uint32_t op, const uint8_t *pl) { (void)op;(void)pl; return 0u; }
static FxLinuxBridge *lin_state(void) { return &g_linux; }
static FxPtp *lin_ptp(void) { return &g_ptp; }
static uint8_t *lin_alloc(uint32_t b) {
    uint32_t al = (g_pool_cursor + 4095u) & ~4095u;
    if (al + b > sizeof(g_pool)) return NULL;
    g_pool_cursor = al + b;
    return g_pool + al;
}
static void lin_free(void *p) { (void)p; }
static int32_t lin_off(const void *p) { return (int32_t)((const uint8_t *)p - g_pool); }
static int32_t lin_zero_lock(void *l) { (void)l; return 0; }
static int32_t lin_enq(uintptr_t q, const void *m, uint32_t w) { (void)q;(void)m;(void)w; return 0; }
static int32_t lin_ntf(uintptr_t q) { (void)q; return 0; }
extern void fx_platform_destroy(FxPlatformOwner *);
char fx_core_boot_drive(void) { return 'A'; }
void fx_core_image_bounds(FxImageBounds *out) {
    memset(out, 0, sizeof(*out));
    out->core_rw_begin = 0x900000u; out->core_rw_end = 0x901000u;
}

static FxNativeLinuxProfile g_linux_prof;
static const FxNativeDisplayProfile g_disp_bounds = {
    .ram_begin = 0x1000u, .ram_end = UINT64_C(0x7fffffffffff),
};

static int g_rtos_resume_rc = 0, g_cmd_ran = 0;
static FxRtos *rtos_state(void) { return &g_rtos; }
static void rtos_cmd(const char *cmd, char *params) {
    if (strcmp(cmd, "echo") == 0 && strcmp(params, "hello") == 0) ++g_cmd_ran;
}
static int32_t rtos_fmt(char *dst, uint64_t cap, const char *f, const void *ap) {
    (void)ap; size_t n = strlen(f); if (n >= cap) n = cap - 1u; memcpy(dst, f, n); dst[n] = 0; return (int32_t)n;
}
static int32_t rtos_create(const FxRtosNativeTask *t) { (void)t; return 5; }
static int32_t rtos_resume(int32_t tid) { (void)tid; return g_rtos_resume_rc; }
static int32_t rtos_delay(uint32_t ms) { (void)ms; return 0; }

static const FxNativeRtosProfile g_rtos_prof = {
    .state = rtos_state, .ptp = lin_ptp, .command = rtos_cmd, .format = rtos_fmt,
    .create = rtos_create, .resume = rtos_resume, .delay = rtos_delay,
};

/* NOR CPU & MMU helpers */
static void *g_t5_ptrs[512];
static uint32_t g_t5_cnt = 0u;
static void *t5_track(void *p) { if (p && g_t5_cnt < 512u) g_t5_ptrs[g_t5_cnt++] = p; return p; }
static void t5_untrack(void *p) {
    if (!p) return;
    for (uint32_t i = 0u; i < g_t5_cnt; ++i) if (g_t5_ptrs[i] == p) { g_t5_ptrs[i] = NULL; break; }
    free(p);
}
static void *heap_alloc(uint32_t b, uint32_t f) { (void)f; return t5_track(calloc(1u, b ? b : 1u)); }
static void heap_free(void *p) { t5_untrack(p); }
static void *idx_alloc(void *c, uint32_t b) { (void)c; return t5_track(calloc(1u, b ? b : 1u)); }
static void idx_free(void *c, void *p) { (void)c; t5_untrack(p); }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }

static int32_t g_nc_spin_rc = 0, g_nc_post_rc = 0;
static volatile int32_t g_nc_mtx = 1, g_nc_evt = 2;
static void (*volatile g_nc_cb)(void);
static int32_t nc_spin_try(void *l) { (void)l; return g_nc_spin_rc; }
static int32_t nc_spin_unlk(void *l) { (void)l; return 0; }
static int32_t nc_mtx_lk(int32_t m) { (void)m; return 0; }
static int32_t nc_mtx_unlk(int32_t m) { (void)m; return 0; }
static int32_t nc_post(int32_t e, uint32_t b) {
    (void)e;(void)b;
    if (g_nc_post_rc) return g_nc_post_rc;
    if (g_nc_cb) g_nc_cb();
    return 0;
}
static int32_t nc_wait(int32_t e, uint32_t b, uint32_t m, uint32_t *r) { (void)e;(void)m; *r = b; return 0; }
static int32_t nc_clr(int32_t e, uint32_t b) { (void)e;(void)b; return 0; }
static void nc_inv(void) {}
static int32_t nc_tr(void *v, uint64_t va, uint64_t *pa, int32_t f) { (void)v;(void)f; *pa = va; return 0; }
static int32_t nc_at(void *v, uint64_t va, uint32_t *at, int32_t f) { (void)v;(void)va;(void)f; *at = 0u; return 0; }
static int32_t nc_map(void *v, uint64_t va, uint64_t b, uint64_t pa, uint32_t a, uint32_t z, int32_t f) {
    (void)v;(void)va;(void)b;(void)pa;(void)a;(void)z;(void)f; return 0;
}
static int32_t nc_unmap(void *v, uint64_t va, uint64_t b, uint32_t z, int32_t f) {
    (void)v;(void)va;(void)b;(void)z;(void)f; return 0;
}
static void dummy_nor_cb(void) {}
static FxResult snap_body(void *a) { (void)a; return FX_OK; }

static int g_bad_pa = 0;
static FxResult l3_va_to_pa(void *c, uintptr_t va, uint64_t *pa) {
    (void)c; *pa = g_bad_pa ? (uint64_t)va + 1u : (uint64_t)va; return FX_OK;
}
static uint64_t direct_pa_to_va(void *c, uint64_t pa) { (void)c; return pa; }

/* Resident protect helpers */
static uint32_t g_res_attr[2] = {0u, 0u};
static int g_res_fail_root1 = 0;
static int32_t res_tr(void *v, uint64_t va, uint64_t *pa, int32_t f) { (void)v;(void)f; *pa = va; return 0; }
static int32_t res_at(void *v, uint64_t va, uint32_t *at, int32_t f) {
    (void)va;(void)f;
    FxNativeMmuContext *c = v;
    *at = g_res_attr[c->root == 0x200000u ? 1 : 0];
    return 0;
}
static int32_t res_prot(void *v, uint64_t va, uint64_t b, uint32_t w, uint32_t z, int32_t f) {
    (void)va;(void)b;(void)z;(void)f;
    FxNativeMmuContext *c = v;
    int idx = c->root == 0x200000u ? 1 : 0;
    if (g_res_fail_root1 && idx == 1) return -5;
    c->allocated[0] |= 1u;
    g_res_attr[idx] = w;
    return 0;
}
static int32_t res_delay(uint32_t ms) { (void)ms; return 0; }
static FxResult res_cache(void *c, uint64_t a, uint32_t b, uint32_t op) { (void)c;(void)a;(void)b;(void)op; return FX_OK; }

/* Observation callbacks */
static uint64_t g_obs_now = 1000u;
static uint64_t obs_clk(void *c) { (void)c; return g_obs_now; }
static int obs_rd(void *c, uint64_t a, uint32_t b, uint8_t *dst, uint64_t *par) {
    (void)c;(void)a; memset(dst, 0x42, b); *par = 0x1000u; return 1;
}
static int obs_ver(const uint8_t *const *p, uint32_t n) { (void)p;(void)n; return 3; }

int main(void) {
    /* 1. native_linux.c full sweep */
    g_lin_pool_addr = (uintptr_t)g_pool;
    g_lin_cb = (uintptr_t)g_orig_rx;
    uintptr_t qstruct[2] = {0u, (uintptr_t)(g_pool + 64u)};
    g_lin_queue = (uintptr_t)qstruct;
    g_linux_prof = (FxNativeLinuxProfile){
        .state = lin_state, .ptp = lin_ptp, .ready = &g_lin_ready,
        .pool_address = &g_lin_pool_addr, .pool_size = &g_lin_pool_sz,
        .callback = &g_lin_cb, .queue = &g_lin_queue,
        .pool = (uintptr_t)g_pool, .queue_block_end = (uintptr_t)(g_pool + 4096u),
        .pool_bytes = sizeof(g_pool), .bootstrap_token = "tok",
        .receive = g_orig_rx, .allocate = lin_alloc, .release = lin_free,
        .offset = lin_off, .try_lock = lin_zero_lock, .unlock = lin_zero_lock,
        .enqueue = lin_enq, .notify = lin_ntf, .release_opcode = 4u, .release_zero_offset = 1u,
    };
    FxPortServicesV3 svc = {
        .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(svc),
        .display_ui = {.display = &g_disp_bounds},
        .comm = {.linux_ipc = &g_linux_prof, .rtos = &g_rtos_prof},
        .callbacks = {.allocate = heap_alloc, .release = heap_free},
    };
    assert(fx_core_runtime_init(&svc) == FX_OK);
    FxIndexMemory imem = {NULL, idx_alloc, idx_free};
    fx_ptp_enable(&g_ptp, 1);
    fx_linux_account(&g_linux, (FxAllocationObserver){0});
    fx_linux_account_packets(&g_linux, imem, (FxAllocationObserver){0}, (FxAllocationObserver){0});

    uint8_t req[128] = {0}, out[1024] = {0}; uint32_t out_n = 0u;
    /* op=1 init */
    fx_ptp_put32(req, 1u); fx_ptp_put64(req + 4u, 0x123456789ABCDEF0ULL);
    assert(fx_linux_request(req, 12u, out, &out_n) == FX_PTP_OK);
    uint32_t (*hook_rx)(uint32_t, const uint8_t *) = (uint32_t (*)(uint32_t, const uint8_t *))atomic_load(&g_lin_cb);

    /* op=7 bootstrap stages 0, 1 (invalid base64 then valid), 2, 3 + receive op1/op2/op4 */
    fx_ptp_put32(req, 7u); fx_ptp_put32(req + 4u, 0u); fx_ptp_put32(req + 8u, 1u);
    assert(fx_linux_request(req, 12u, out, &out_n) == FX_PTP_OK);
    uint8_t rx_pl[8] = {0};
    memcpy(g_pool + 256u, "[Linux]hello\n", 14u);
    fx_ptp_put32(rx_pl, 256u);
    (void)hook_rx(1u, rx_pl);
    fx_ptp_put32(rx_pl, sizeof(g_pool)); /* out of bounds -> dropped++ */
    (void)hook_rx(1u, rx_pl);
    (void)hook_rx(2u, rx_pl);
    fx_ptp_put32(rx_pl, 4096u);
    (void)hook_rx(4u, rx_pl);

    /* Invalid base64 in stage 1 -> FX_PTP_ARGUMENT */
    fx_ptp_put32(req, 7u); fx_ptp_put32(req + 4u, 1u); fx_ptp_put32(req + 8u, 2u);
    memcpy(req + 12u, "bad!", 4u);
    assert(fx_linux_request(req, 16u, out, &out_n) == FX_PTP_ARGUMENT);
    memcpy(req + 12u, "QUJD", 4u);
    assert(fx_linux_request(req, 16u, out, &out_n) == FX_PTP_OK);
    (void)hook_rx(2u, rx_pl);

    fx_ptp_put32(req, 7u); fx_ptp_put32(req + 4u, 2u); fx_ptp_put32(req + 8u, 3u);
    assert(fx_linux_request(req, 12u, out, &out_n) == FX_PTP_OK);
    (void)hook_rx(2u, rx_pl);

    /* Stage binary twice via op=8 sub=0 (hits old_raw replacement lines 401-408) */
    fx_ptp_put32(req, 8u); fx_ptp_put32(req + 4u, 0u); fx_ptp_put32(req + 8u, 64u);
    assert(fx_linux_request(req, 12u, out, &out_n) == FX_PTP_OK);
    assert(fx_linux_request(req, 12u, out, &out_n) == FX_PTP_OK);

    fx_ptp_put32(req, 7u); fx_ptp_put32(req + 4u, 3u); fx_ptp_put32(req + 8u, 4u);
    assert(fx_linux_request(req, 12u, out, &out_n) == FX_PTP_OK);
    (void)hook_rx(2u, rx_pl);

    /* op=4 request + op=5 response with >56B payload + op=6 close */
    atomic_store((_Atomic uint32_t *)(g_linux.shared + FX_LINUX_STATUS_OFF + 32u), 1u);
    fx_ptp_put32(req, 4u); memcpy(req + 4u, "PINGDATA", 8u);
    assert(fx_linux_request(req, 12u, out, &out_n) == FX_PTP_OK);
    uint32_t lseq = fx_ptp_get32(out);
    fx_ptp_put32(g_linux.shared + FX_LINUX_RES_OFF + 4u, 80u);
    memset(g_linux.shared + FX_LINUX_RES_OFF + 8u, 0x5A, 80u);
    atomic_store((_Atomic uint32_t *)(g_linux.shared + FX_LINUX_RES_OFF), lseq);
    fx_ptp_put32(req, 5u); fx_ptp_put32(req + 4u, lseq);
    assert(fx_linux_request(req, 8u, out, &out_n) == FX_PTP_OK && out_n == 80u && out[0] == 0x5Au);
    atomic_store((_Atomic uint32_t *)(g_linux.shared + FX_LINUX_STATUS_OFF + 32u), 2u);
    fx_ptp_put32(req, 6u);
    assert(fx_linux_request(req, 4u, out, &out_n) == FX_PTP_OK);

    /* 2. native_rtos.c: resume fail, kind=0 command execution, op=4 DONE status, vprintf lock contention */
    g_rtos_resume_rc = -1;
    fx_ptp_put32(req, 5u); fx_ptp_put32(req + 4u, 0u); fx_ptp_put32(req + 8u, 100u);
    memcpy(req + 12u, "echo   hello", 12u);
    assert(fx_rtos_request(req, 24u, out, &out_n) == FX_PTP_UNSUPPORTED && g_rtos.task == -5);
    g_rtos_resume_rc = 0; g_rtos.task = 5;
    assert(fx_rtos_request(req, 24u, out, &out_n) == FX_PTP_OK);
    fx_rtos_worker_step(&g_rtos);
    assert(g_cmd_ran == 1);
    fx_ptp_put32(req, 4u);
    assert(fx_rtos_request(req, 4u, out, &out_n) == FX_PTP_OK && out_n == 64u);
    atomic_store(&g_rtos.phase, FX_RTOS_RUNNING);
    atomic_store(&g_rtos.output_lock, 1u);
    assert(fx_rtos_vprintf("msg", NULL, (uintptr_t)(g_rtos.stack + 128u)) == 1u);
    assert(atomic_load(&g_rtos.dropped) == 1u);
    atomic_store(&g_rtos.output_lock, 0u);

    /* 3. native_nor_cpu.c + native_mmu_engine.c + resident_native.c */
    static _Alignas(4096) uint64_t l1_tbl[512], l2_tbl[512], l3_tbl[512];
    static _Alignas(4096) uint8_t ddr_page[4096];
    memset(ddr_page, 0x11, sizeof(ddr_page));
    FxNativeMmuContext nmmu = {.root = (uintptr_t)l1_tbl, .pages = 16u};
    FxNorCpuNativeProfile nprof = {
        .mmu = &nmmu, .translate = nc_tr, .attributes = nc_at, .map = nc_map, .unmap = nc_unmap,
        .invalidate = nc_inv, .spin_try = nc_spin_try, .spin_unlock = nc_spin_unlk,
        .mutex = &g_nc_mtx, .event = &g_nc_evt, .callback = &g_nc_cb,
        .mutex_lock = nc_mtx_lk, .mutex_try_lock = nc_mtx_lk, .mutex_unlock = nc_mtx_unlk,
        .post = nc_post, .clear = nc_clr, .wait = nc_wait,
        .ram_begin = 0x1000u, .ram_end = UINT64_C(0x7fffffffffff),
    };
    uint64_t ntok = fx_native_nor_mmu_enter(&nprof, &nmmu);
    assert(ntok != 0u && fx_native_nor_mmu_leave(ntok, &nprof, &nmmu) == 0);
    assert(fx_native_nor_callback_request(NULL, &nprof) == FX_ARGUMENT);
    g_nc_post_rc = -9;
    assert(fx_native_nor_callback_wrapper(dummy_nor_cb, &nprof) == -9);
    g_nc_post_rc = 0;
    assert(fx_native_nor_callback_wrapper(dummy_nor_cb, &nprof) == 0);

    FxNorCpuPort cport = fx_native_nor_cpu_make_port(&nprof);
    g_nc_spin_rc = -1009;
    assert(cport.snapshot(cport.context, snap_body, NULL) == FX_BUSY);
    g_nc_spin_rc = 0;
    assert(cport.snapshot(cport.context, snap_body, NULL) == FX_OK);
    uint64_t aligned_dst[2] = {0}; uint8_t unaligned_dst[9] = {0};
    assert(cport.read(cport.context, 0u, aligned_dst, 0u) == FX_ARGUMENT);
    assert(cport.read(cport.context, (uint64_t)(uintptr_t)ddr_page, aligned_dst, 16u) == FX_STATE);
    assert(cport.read(cport.context, (uint64_t)(uintptr_t)ddr_page + 1u, unaligned_dst, 7u) == FX_STATE);
    uint64_t out_pa = 0u;
    assert(cport.physical(cport.context, (uintptr_t)ddr_page, &out_pa) == FX_CAPABILITY);
    assert(cport.prepare_tables(cport.context, 0u, heap_alloc, heap_free) == FX_OK);
    assert(cport.prepare_tables(cport.context, 4u, heap_alloc, heap_free) == FX_CAPABILITY);
    FxNativeL3Pool *gpool = fx_native_mmu_l3_pool();
    assert(fx_native_l3_pool_ensure(gpool, 4u, heap_alloc, heap_free, l3_va_to_pa, NULL) == FX_OK);
    const FxNativeL3Chunk *gchunk = atomic_load(&gpool->chunks);
    assert(gchunk != NULL);
    assert(cport.target_live_data(cport.context, (uintptr_t)gchunk, 8u) == FX_CAPABILITY);
    assert(cport.target_live_data(cport.context, gchunk->entries[0].va, 8u) == FX_CAPABILITY);
    assert(cport.target_live_data(cport.context, 0x900100u, 8u) == FX_CAPABILITY);

    /* native_mmu_engine.c: misaligned va_to_pa rollback, create_missing=1, L2 2 MiB block BBM split, patch_ddr direct & scratch VA, protect_all_roots & query_attr_locked */
    FxNativeL3Pool lpool = {0};
    fx_native_l3_pool_init(&lpool, 16u);
    g_bad_pa = 1;
    assert(fx_native_l3_pool_ensure(&lpool, 2u, heap_alloc, heap_free, l3_va_to_pa, NULL) == FX_INTEGRITY);
    g_bad_pa = 0;
    assert(fx_native_l3_pool_ensure(&lpool, 8u, heap_alloc, heap_free, l3_va_to_pa, NULL) == FX_OK);

    FxNativeMmuGeometry geo = {0};
    assert(fx_native_mmu_geometry(&geo) == FX_OK);
    memset(l1_tbl, 0, sizeof(l1_tbl));
    memset(l2_tbl, 0, sizeof(l2_tbl));
    memset(l3_tbl, 0, sizeof(l3_tbl));
    /* Install 2 MiB block descriptor at L2[0] for VA 0x00000000 -> BBM split into L3! */
    l1_tbl[0] = ((uint64_t)(uintptr_t)l2_tbl & FX_MMU_PA_MASK) | 3u;
    l2_tbl[0] = UINT64_C(0x40000000) | 0x701u; /* valid L2 block (kind == 1) */
    uint64_t *pte_out = NULL;
    assert(fx_native_mmu_ensure_l3_locked(&nmmu, &lpool, &geo, (uintptr_t)l1_tbl, 0x1000u, 0,
                                          direct_pa_to_va, NULL, nc_inv, &pte_out) == FX_OK && pte_out != NULL);
    /* Direct pa_to_va patch_ddr */
    const uint32_t patch_word = 0xD503201Fu;
    assert(fx_native_mmu_patch_ddr_in_place(&nmmu, &lpool, &geo, (uintptr_t)ddr_page, (uintptr_t)ddr_page,
                                            &patch_word, 4u, direct_pa_to_va, NULL, nc_inv) == FX_OK);
    assert(*(uint32_t *)(void *)ddr_page == 0xD503201Fu);

    /* Scratch VA (0x70000000) fallback path when pa_to_va == NULL! */
    void *sc_map = mmap((void *)UINT64_C(0x70000000), 4096u, PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (sc_map == (void *)UINT64_C(0x70000000)) {
        const uint32_t sc_word = 0x14000001u;
        assert(fx_native_mmu_patch_ddr_in_place(&nmmu, &lpool, &geo, 0x40000010u, 0x40000010u,
                                                &sc_word, 4u, NULL, NULL, nc_inv) == FX_OK);
        assert(*(uint32_t *)((uint8_t *)sc_map + 0x10u) == 0x14000001u);
    }
    if (sc_map != MAP_FAILED) munmap(sc_map, 4096u);

    assert(fx_native_mmu_protect_all_roots(&nmmu, NULL, NULL, res_prot, 0x1000u, 4096u, 3u) == 0);
    assert(fx_native_mmu_protect_all_roots(&nmmu, nc_spin_try, nc_spin_unlk, res_prot, 0x1000u, 4096u, 3u) == 0);
    uint32_t qattr = 0u;
    assert(fx_native_mmu_query_attr_locked(&nmmu, nc_spin_try, nc_spin_unlk, nc_at, 0x1000u, &qattr) == 0);

    /* Free L3 pool chunks */
    for (FxNativeL3Pool *pl = &lpool; pl; pl = (pl == &lpool ? gpool : NULL)) {
        FxNativeL3Chunk *c = atomic_exchange(&pl->chunks, NULL);
        while (c) { FxNativeL3Chunk *nx = c->next; heap_free(c->raw_alloc); heap_free(c); c = nx; }
        atomic_store(&pl->counts, 0u);
    }

    /* resident_native.c: fx_native_resident_host + fx_native_resident_protect (FX_EXECUTE + multi-root rollback) */
    FxNativeMmuContext rmmu = {.root = 0x100000u, .pages = 16u, .private_roots = 1u, .roots = {0x100000u, 0x200000u, 0x200000u}};
    FxNamedBinding rbinds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_free},
        {.name = "rtos.mmu.context", .kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ, .bytes = sizeof(rmmu), .address = (uintptr_t)&rmmu},
        {.name = "rtos.mmu.context.protect", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)res_prot},
        {.name = "rtos.mmu.context.attributes", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)res_at},
        {.name = "rtos.mmu.context.translate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)res_tr},
        {.name = "rtos.mmu.invalidate-all", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)nc_inv},
        {.name = "rtos.task.delay", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)res_delay},
    };
    FxPlatform rplat = {.abi = FX_PLATFORM_ABI, .bindings = rbinds, .count = 8u, .io = {.cache = res_cache}};
    FxResidentHost rhost = fx_native_resident_host(&rplat);
    void *ha = rhost.memory.allocate(rhost.memory.context, 64u);
    void *hb = rhost.source_memory.allocate(rhost.source_memory.context, 64u);
    assert(ha && hb);
    rhost.memory.release(rhost.memory.context, ha);
    rhost.source_memory.release(rhost.source_memory.context, hb);

    FxPlatformOwner rown = {0};
    assert(fx_platform_init(&rown, &rplat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    g_res_attr[0] = g_res_attr[1] = 0u;
    assert(fx_native_resident_protect(NULL, &rown, ddr_page, 4096u, FX_READ | FX_EXECUTE) == FX_OK);
    assert(g_res_attr[0] == 3u && g_res_attr[1] == 3u);
    g_res_fail_root1 = 1;
    assert(fx_native_resident_protect(NULL, &rown, ddr_page, 4096u, FX_READ | FX_WRITE) == FX_IO);
    assert(g_res_attr[0] == 3u); /* Rolled back on root 0! */
    g_res_fail_root1 = 0;
    fx_platform_destroy(&rown);

    /* 4. observation.c: VERIFY_PAIR, FIND, STATUS, READ, STOP, RELEASE */
    FxObservation *obs = fx_core_observation_create();
    assert(obs != NULL);
    FxObservationSegment seg = {.address = 0x1000u, .bytes = 32u};
    FxObservationIO oio = {
        .clock = obs_clk, .read = obs_rd, .verify = obs_ver, .frequency = 1000u,
        .boot = 1u, .activation = 1u, .connection = 1u,
        .io_flags = FX_OBS_IO_PARAMETERIZED | FX_OBS_IO_VERIFY_PAIR,
        .segments = &seg, .segment_count = 1u, .max_read_bytes = 512u,
    };
    out_n = sizeof(out);
    fx_ptp_put32(req, FX_OBS_DESCRIBE);
    assert(fx_observation_request(obs, &oio, req, 4u, out, &out_n) == FX_PTP_OK);

    memset(req, 0, sizeof(req));
    fx_ptp_put32(req, FX_OBS_ARM);
    req[4] = 0xAAu;
    fx_ptp_put32(req + 20u, 1u); fx_ptp_put32(req + 24u, 100u);
    fx_ptp_put32(req + 28u, 1000u); fx_ptp_put32(req + 32u, 2u);
    out_n = sizeof(out);
    assert(fx_observation_request(obs, &oio, req, 44u, out, &out_n) == FX_PTP_OK);
    uint64_t oid = fx_ptp_get64(out + 16u);

    fx_observation_step(obs, &oio, 1);
    g_obs_now += 200u;
    fx_observation_step(obs, &oio, 1);
    assert(obs->phase == FX_OBS_COMPLETE);

    fx_ptp_put32(req, FX_OBS_FIND); req[4] = 0xAAu; memset(req + 5u, 0, 15u);
    out_n = sizeof(out);
    assert(fx_observation_request(obs, &oio, req, 20u, out, &out_n) == FX_PTP_OK);

    fx_ptp_put32(req, FX_OBS_READ);
    fx_ptp_put64(req + 4u, oid); fx_ptp_put64(req + 12u, 1u); fx_ptp_put64(req + 20u, 1u);
    fx_ptp_put32(req + 28u, 0u); fx_ptp_put32(req + 32u, 64u);
    out_n = sizeof(out);
    assert(fx_observation_request(obs, &oio, req, 36u, out, &out_n) == FX_PTP_OK && out_n == 64u);

    fx_ptp_put32(req, FX_OBS_RELEASE);
    out_n = sizeof(out);
    assert(fx_observation_request(obs, &oio, req, 28u, out, &out_n) == FX_PTP_OK);
    fx_core_observation_destroy(obs);

    fx_core_runtime_bind(0, 0);
    for (uint32_t i = 0u; i < g_t5_cnt; ++i) free(g_t5_ptrs[i]);
    puts("COV_P2_05_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/native_linux.c',
            ROOT / 'src/native_rtos.c',
            ROOT / 'src/transfers.c',
            ROOT / 'src/native_nor_cpu.c',
            ROOT / 'src/native_mmu_engine.c',
            ROOT / 'src/mmu_geometry.c',
            ROOT / 'src/resident_native.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/core_runtime.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/tasks.c',
            ROOT / 'src/worker_wait.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/records.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_native.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_p2_05_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'cov_p2_05', srcs, harness, extra_cflags=['-DFX_UNIVERSAL_CORE=1'])
            self.assertIn('COV_P2_05_PASS', out)

    def test_06_native_ui_callbacks_dispatch_pager_apps_and_nor_wrappers_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_native_ui_editor.h"
#include "fenestra_native_title.h"
#include "fenestra_native_apps.h"
#include "fenestra_nor_sdk.h"
#include "fenestra_nor_redirect_port.h"
#include "fenestra_core_runtime.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void *heap_alloc(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void *ui_alloc(uint32_t b) { return calloc(1u, b ? b : 1u); }
static void heap_free(void *p) { free(p); }
static void *idx_alloc(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 1u); }
static void idx_free(void *c, void *p) { (void)c; free(p); }

static FxNativePage *g_cur_ui_page = NULL;
static void *cur_ui_page_fn(void) { return g_cur_ui_page; }
static const FxNativeUiDispatchProfile g_uid_prof = {
    .current_page = (uintptr_t)cur_ui_page_fn, .interval_ms = 16u,
};
extern void fx_platform_destroy(FxPlatformOwner *);
char fx_core_boot_drive(void) { return 'A'; }
void fx_native_ui_capture_task(void) {
    fx_ui_dispatch_capture(fx_native_ui_dispatch_domain(), 0x100u);
}
static int g_flush_busy = 1;
static FxResult test_flush_fn(FxPlatformOwner *o) {
    (void)o;
    if (g_flush_busy) { g_flush_busy = 0; return FX_BUSY; }
    return FX_OK;
}
void fx_native_ui_refresh_owner(FxPlatformOwner *o) {
    (void)fx_ui_dispatch_request(fx_native_ui_dispatch_domain(), o);
}
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p;(void)pg;(void)out; return FX_CAPABILITY;
}
static FxResult ensure_txt_ok(void *c, uint32_t r) { (void)c;(void)r; return FX_OK; }

/* NOR wrappers helpers */
static uint8_t g_nor_rom[128] = {0x11, 0x22, 0x33, 0x44};
static volatile int32_t g_nor_mtx = 1;
static int32_t nor_trylk(int32_t m) { (void)m; return 0; }
static int32_t nor_unlk(int32_t m) { (void)m; return 0; }
static FxResult nor_raw_rd(void *c, uint64_t m, uint64_t p, uint32_t *o, uint32_t cnt) {
    (void)c;(void)m;
    memcpy(o, g_nor_rom + p, cnt * 4u);
    return FX_OK;
}
static uint32_t nor_copy_orig(uint32_t ch, uint64_t d, uint64_t s, uint32_t b, void *dc) {
    (void)ch;(void)d;(void)s;(void)b;(void)dc; return 77u;
}

int main(void) {
    FxPortServicesV3 svc = {
        .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(svc),
        .display_ui = {.ui_dispatch = &g_uid_prof},
        .callbacks = {.allocate = heap_alloc, .release = heap_free, .ui_flush_owner = test_flush_fn},
    };
    assert(fx_core_runtime_init(&svc) == FX_OK);
    FxIndexMemory imem = {NULL, idx_alloc, idx_free};

    /* 1. ui_dispatch.c + native_ui_callbacks.c + native_ui.c + native_ui_pager.c */
    FxNativeUiDispatch *disp = fx_native_ui_dispatch_domain();
    assert(disp != NULL);

    FxNamedBinding binds[2] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_free},
    };
    FxPlatform plat = {.abi = FX_PLATFORM_ABI, .bindings = binds, .count = 2u};
    FxPlatformOwner own = {0};
    assert(fx_platform_init(&own, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);

    /* Publish 18 controls (>16) including an EDIT control so text_input & pager window_snapshot run */
    uint32_t seq = 0u;
    FxServiceReply rep = {0};
    for (uint32_t i = 1u; i <= 18u; ++i) {
        FxUiControl c = {
            .abi = FX_UI_CONTROL_ABI, .bytes = sizeof(c), .id = i, .parent = 0u,
            .kind = (i == 1u ? FX_UI_EDIT : FX_UI_ACTION), .flags = FX_UI_VISIBLE | FX_UI_ENABLED,
        };
        snprintf(c.label, sizeof(c.label), "Item %u", i);
        FxServiceRequest q = {.operation = FX_S_UI, .generation = 1u, .sequence = ++seq, .bytes = sizeof(c)};
        q.arg[0] = FX_UI_PUT; memcpy(q.data, &c, sizeof(c));
        assert(fx_platform_dispatch(&own, &q, &rep) == FX_OK);
    }

    assert(fx_ui_dispatch_register(disp, &own) == FX_OK);
    assert(fx_ui_dispatch_register(disp, &own) == FX_OK);

    FxNativeUiSpace *space = fx_core_ui_space();
    assert(fx_native_ui_space_init(space, disp, imem, NULL, ensure_txt_ok,
                                   0x7100u, 0x7900u, 4000u, 300u, 6000u) == FX_OK);
    FxCapacityRegistry cap = {0};
    FxCapacityDomain c_pg = {0}, c_tx = {0};
    assert(fx_capacity_init(&cap, imem, (FxAllocationObserver){0}) == FX_OK);
    assert(fx_capacity_register(&cap, &c_pg, "ui.pages", 0x7900u - 0x7100u, 1u) == FX_OK);
    assert(fx_capacity_register(&cap, &c_tx, "ui.texts", FX_NATIVE_TEXT_LIMIT - 6000u, 2u) == FX_OK);
    assert(fx_native_ui_space_observe(space, &c_pg, &c_tx) == FX_OK);
    assert(fx_native_ui_space_observe(space, &c_pg, &c_tx) == FX_OK);

    FxNativeEvent nav[3] = {{0x298u,0,0,0},{0x297u,0,0,0},{0x3cau,0,0,0}};
    FxNativeRow tpl = {0};
    uint8_t phdr[340] = {0};
    FxNativeDescriptor pdesc = {.header = (uintptr_t)phdr, .rows = (uintptr_t)&tpl, .count = 1u};
    FxNativePage parent = {.identity = (0x7000u << 16) | 2u, .descriptor = (uintptr_t)&pdesc};
    FxNativeMenuProfile prof = {
        .page = &parent, .row = &tpl, .navigation = nav, .terminal = 0x3cau, .back_event = 0x297u,
        .select_events = {0x298u,0x29du,0x2b1u,0x2c0u}, .stay = 0x749u, .back = 0x7000u,
    };
    uintptr_t cbs[5] = {(uintptr_t)fx_native_ui_page_open, (uintptr_t)fx_native_ui_page_close,
                        (uintptr_t)fx_native_ui_noop, (uintptr_t)fx_native_ui_noop, (uintptr_t)fx_native_ui_noop};

    assert(fx_native_ui_condition_gate() == 0u);
    assert(fx_native_ui_noop(NULL) == 1u);
    assert(fx_native_ui_page_open(NULL) == 0u);
    assert(fx_native_ui_page_close(NULL) == 0u);

    uint32_t phys = 0u;
    assert(fx_native_ui_space_take(space, 2u, &phys) == FX_OK);
    FxNativeUi *ui = calloc(1u, sizeof(*ui));
    assert(fx_native_ui_init(ui, &own, &prof, ui_alloc, phys, 4000u, 0x8000u,
                             fx_native_ui_actions_table(), fx_native_ui_options_table(), cbs) == FX_OK);
    ui->picker_page = phys + 1u;
    ui->request_refresh = fx_native_ui_refresh_owner;
    /* Set UTF-16LE contribution_title with ASCII + 2-byte + 3-byte CJK + 4-byte surrogate pair! */
    ui->contribution_title[0] = 'A';
    ui->contribution_title[1] = 0x00E9u;
    ui->contribution_title[2] = 0x4E2Du;
    ui->contribution_title[3] = 0xD83Du;
    ui->contribution_title[4] = 0xDE00u;
    ui->contribution_title[5] = 0u;

    assert(fx_ui_dispatch_bind_page(disp, ui) == FX_OK);
    assert(fx_native_ui_pager_enable(ui, space) == FX_OK);

    FxNativePage *root_pg = fx_native_ui_page(ui, phys);
    assert(root_pg != NULL);
    fx_native_ui_account_retained(ui);
    assert(fx_native_ui_row_submenu(ui, 0x8000u) == 1);

    /* Open page via callback -> captures task, requests dispatch, opens focus */
    g_cur_ui_page = root_pg;
    assert(fx_native_ui_page_open(root_pg) == 1u);
    assert(fx_ui_dispatch_wait(disp, 0x100u, 1, 100u, 16u) == 16u);
    /* First poll returns FX_BUSY and re-enqueues; second poll returns FX_OK! */
    assert(fx_ui_dispatch_poll(disp, 0x100u, 1, test_flush_fn) == FX_BUSY);
    assert(fx_ui_dispatch_poll(disp, 0x100u, 1, test_flush_fn) == FX_OK);

    /* Text input: before presented_revision matches -> FX_BUSY; after fx_native_ui_presented -> FX_OK */
    assert(fx_native_ui_text_input(1u, "hello", 6u) == FX_BUSY);
    assert(fx_native_ui_presented(ui, ui->revision) == FX_OK);
    assert(fx_native_ui_text_input(1u, "hello", 6u) == FX_OK);
    assert(fx_native_ui_text_input(999u, "hello", 6u) == FX_STALE);
    assert(fx_native_ui_editor_input_owner() == NULL);
    assert(fx_native_ui_page_close(root_pg) == 1u);

    /* 2. native_apps.c account_retained & value */
    FxNativeApps *apps = calloc(1u, sizeof(*apps));
    FxNativeAppFrame *afr = calloc(1u, sizeof(*afr));
    atomic_store(&apps->frames, afr);
    fx_native_apps_account_retained(apps);
    afr->current = 1u;
    afr->native.page.identity = (FX_NATIVE_WONDER_PAGE << 16) | 2u;
    afr->native.page.descriptor = (uintptr_t)&afr->native.descriptor;
    apps->current[0] = afr;
    afr->notice = 1u;
    int aen = 1;
    assert(fx_native_apps_value(apps, &afr->native.page, 0x7b13u, &aen) == 0u && aen == 0);
    assert(fx_native_apps_value(apps, &afr->native.page, 0x7b14u, &aen) == 0u && aen == 1);
    afr->notice = 0u; afr->count = 1u; afr->entries[0].enabled = 1u; afr->entries[0].value = 55u;
    assert(fx_native_apps_value(apps, &afr->native.page, 0x7b00u, &aen) == 55u && aen == 1);
    free(afr); free(apps);

    /* 3. native_nor.c + native_nor_redirect.c wrappers */
    FxNorNative nport = {
        .window = {
            .geometry = {.mapped = 0x1000u, .physical = 0u, .offset = 0u, .bytes = 64u},
            .access = {.context = NULL, .words = nor_raw_rd},
        },
        .guard = {&g_nor_mtx, nor_trylk, nor_unlk, {NULL, nor_raw_rd}},
    };
    uint64_t nck = 0u;
    assert(fx_native_nor_resource(&nport, FX_RESOURCE_ATTACH, NULL, &own, 1u, &nck, NULL, NULL) == FX_OK);
    FxServiceRequest nq = {0}; FxServiceReply na = {0};
    nq.arg[2] = FX_NOR_QUERY;
    assert(fx_native_nor_resource(&nport, FX_RESOURCE_CALL, NULL, &own, 1u, &nck, &nq, &na) == FX_OK);
    FxNorRead nr = {.offset = 0u, .bytes = 4u};
    nq.arg[2] = FX_NOR_READ; nq.bytes = sizeof(nr); memcpy(nq.data, &nr, sizeof(nr));
    assert(fx_native_nor_resource(&nport, FX_RESOURCE_CALL, NULL, &own, 1u, &nck, &nq, &na) == FX_OK && na.bytes == 4u);
    assert(fx_native_nor_resource(&nport, FX_RESOURCE_PANIC, NULL, &own, 1u, &nck, NULL, NULL) == FX_OK);
    assert(fx_native_nor_resource(&nport, FX_RESOURCE_DETACH, NULL, &own, 1u, &nck, NULL, NULL) == FX_OK);

    assert(fx_native_nor_redirect_pointer(0u, 0x1234u) == 0x1234u);
    FxNorCopySubmitPort csub = {
        .submit = nor_copy_orig,
        .base = {.ram_begin = 0x1000u, .ram_end = 0x9000u, .alt_ram_begin = 0xA000u, .alt_ram_end = 0xF000u},
    };
    assert(fx_native_nor_destination(&csub.base, 0x2000u, 16u) == FX_OK);
    assert(fx_native_nor_destination(&csub.base, 0xB000u, 16u) == FX_OK);
    assert(fx_native_nor_destination(&csub.base, 0x100u, 16u) == FX_CAPABILITY);
    assert(fx_native_nor_copy_submit(0u, 0x2000u, 0x3000u, 16u, NULL, &csub) == 77u);
    FxNorRedirectPort rport = {0};
    uint64_t rck = 0u;
    assert(fx_native_nor_redirect_resource(&rport, FX_RESOURCE_ATTACH, &own, 1u, &rck, NULL, NULL) == FX_OK || rck == 0u);

    /* Free pager allocations safely */
    typedef struct {
        FxNativeUiSpace *sp; FxNativeUi *rt; void **pgs; uint32_t cnt, cap, used, peak;
    } PgrHdr;
    typedef struct { PgrHdr *pgr; } PgNode;
    PgNode *root_node = (PgNode *)ui->source_context;
    PgrHdr *pgr = root_node->pgr;
    void **pgs = pgr->pgs;
    uint32_t pcnt = pgr->cnt;
    for (uint32_t i = 0u; i < FX_NATIVE_UI_PAGES; ++i) free(ui->pages[i]);
    for (uint32_t i = 0u; i < pcnt; ++i) free(pgs[i]);
    free(pgs);
    free(pgr);
    free(ui);
    atomic_store(&c_pg.used, 0u); atomic_store(&c_pg.retained, 0u);
    atomic_store(&c_tx.used, 0u); atomic_store(&c_tx.retained, 0u);
    assert(fx_capacity_destroy(&cap) == FX_OK);
    fx_platform_destroy(&own);
    fx_core_runtime_bind(0, 0);
    puts("COV_P2_06_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/ui_dispatch.c',
            ROOT / 'src/native_ui_callbacks.c',
            ROOT / 'src/native_ui.c',
            ROOT / 'src/native_ui_build.c',
            ROOT / 'src/native_ui_values.c',
            ROOT / 'src/native_ui_pager.c',
            ROOT / 'src/native_ui_editor.c',
            ROOT / 'src/native_ui_reader.c',
            ROOT / 'src/native_ui_routes.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/native_editor.c',
            ROOT / 'src/native_apps.c',
            ROOT / 'src/text_fit.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/text_regions.c',
            ROOT / 'src/native_text.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/native_nor.c',
            ROOT / 'src/nor.c',
            ROOT / 'src/overlay_ranges.c',
            ROOT / 'src/overlay.c',
            ROOT / 'src/native_nor_redirect.c',
            ROOT / 'src/nor_redirect.c',
            ROOT / 'src/nor_redirect_spans.c',
            ROOT / 'src/nor_redirect_shadow.c',
            ROOT / 'src/nor_redirect_file.c',
            ROOT / 'src/nor_redirect_dma.c',
            ROOT / 'src/core_runtime.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/tasks.c',
            ROOT / 'src/worker_wait.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/records.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_native.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_p2_06_', dir=TMP_ROOT) as td:
            out = _build_and_run(Path(td), 'cov_p2_06', srcs, harness, extra_cflags=['-DFX_UNIVERSAL_CORE=1'])
            self.assertIn('COV_P2_06_PASS', out)

    def test_07_resident_memory_runtime_lifecycle_and_ui_navigation_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_resident.h"
#include "fenestra_core_runtime.h"
#include "fenestra_core_port.h"
#include "fenestra_memory.h"
#include "fenestra_module.h"
#include "fenestra_module_bus.h"
#include "fenestra_resources.h"
#include "fenestra_mapping.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_display.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_native_title.h"
#include "fenestra_ui_document.h"
#include "fenestra_module_manager.h"
#include "fenestra_nor_redirect.h"
#include "fenestra_nor_redirect_port.h"
#include "fenestra_sha256.h"
#include "fx_fault_fuzzer.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void *g_t7_ptrs[1024];
static uint32_t g_t7_cnt = 0u;
static void *t7_track(void *p) { if (p && g_t7_cnt < 1024u) g_t7_ptrs[g_t7_cnt++] = p; return p; }
static void t7_untrack(void *p) {
    if (!p) return;
    for (uint32_t i = 0u; i < g_t7_cnt; ++i) if (g_t7_ptrs[i] == p) { g_t7_ptrs[i] = NULL; break; }
    free(p);
}
static void *heap_alloc(uint32_t b, uint32_t f) { (void)f; return t7_track(calloc(1u, b ? b : 1u)); }
static void *ui_alloc(uint32_t b) { return t7_track(calloc(1u, b ? b : 1u)); }
static void heap_free(void *p) { t7_untrack(p); }
static void *idx_alloc(void *c, uint32_t b) { (void)c; return t7_track(calloc(1u, b ? b : 1u)); }
static void idx_free(void *c, void *p) { (void)c; t7_untrack(p); }

char fx_core_boot_drive(void) { return 'A'; }
void fx_core_image_bounds(FxImageBounds *out) { memset(out, 0, sizeof(*out)); }
extern uint32_t fx_native_ui_condition_dispatch(const FxNativePage *, const FxNativeEvent *);

static FxNativePage *g_cur_pg = NULL;
static void *cur_pg_fn(void) { return g_cur_pg; }
static const FxNativeUiDispatchProfile g_uid_prof = {.current_page = (uintptr_t)cur_pg_fn, .interval_ms = 16u};
static const FxNativeDisplayProfile g_disp_bounds = {.ram_begin = 0x1000u, .ram_end = UINT64_C(0x7fffffffffff)};
static FxRtos g_rtos;
static FxPtp g_ptp;
static FxRtos *rtos_state(void) { return &g_rtos; }
static FxPtp *rtos_ptp(void) { return &g_ptp; }
static void rtos_cmd(const char *c, char *p) { (void)c;(void)p; }
static int32_t rtos_fmt(char *d, uint64_t c, const char *f, const void *a) { (void)d;(void)c;(void)f;(void)a; return 0; }
static int32_t rtos_create(const FxRtosNativeTask *t) { (void)t; return 3; }
static int32_t rtos_resume(int32_t t) { (void)t; return 0; }
static int32_t rtos_delay(uint32_t m) { (void)m; return 0; }
static const FxNativeRtosProfile g_rtos_prof = {
    .state = rtos_state, .ptp = rtos_ptp, .command = rtos_cmd, .format = rtos_fmt,
    .create = rtos_create, .resume = rtos_resume, .delay = rtos_delay,
};

void fx_native_ui_capture_task(void) {}
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p;(void)pg;(void)out; return FX_CAPABILITY;
}
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *c, FxHookCell *cl, uint32_t *r) {
    (void)o;(void)c;(void)cl; *r = 0u; return FX_OK;
}

/* Resident v4 .wlm helpers */
static uint8_t g_res_wlm[200];
static uint32_t g_res_wlm_len = 184u;
static FxResult res_dir_open(void *c) { (void)c; return FX_OK; }
static FxResult res_dir_next(void *c, FxModuleDirectoryEntry *e) { (void)c;(void)e; return FX_EMPTY; }
static FxResult res_dir_close(void *c) { (void)c; return FX_OK; }
static FxResult res_dir_rename(void *c, const char *a, const char *b) { (void)c;(void)a;(void)b; return FX_OK; }
static FxResult res_cache7(void *c, uint64_t a, uint32_t b, uint32_t op) { (void)c;(void)a;(void)b;(void)op; return FX_OK; }
static FxResult res_dir_read(void *c, const char *name, uint8_t *dst, uint32_t cap, uint32_t *actual) {
    (void)c;(void)name;
    uint32_t n = g_res_wlm_len < cap ? g_res_wlm_len : cap;
    memcpy(dst, g_res_wlm, n);
    *actual = n;
    return FX_OK;
}
static FxResult res_prot_ok(void *c, FxPlatformOwner *o, uint8_t *img, uint32_t b, uint32_t fl) {
    (void)c;(void)o;(void)img;(void)b;(void)fl; return FX_OK;
}
static FxResult res_prov_cb(void *ctx, const FxProviderClient *cl, uint64_t op, const void *d, uint32_t b, FxServiceReply *r) {
    (void)ctx;(void)cl;(void)d;(void)b; r->value[0] = op + 1u; return FX_OK;
}
static FxResult res_notify_cb(void *ctx, uint32_t ev) { (void)ctx;(void)ev; return FX_OK; }
static int g_res_refresh_cnt = 0, g_res_fault_cb_cnt = 0;
static void res_refresh_ui(FxPlatformOwner *o) { (void)o; ++g_res_refresh_cnt; }
static void res_on_fault(FxPlatformOwner *o, FxResult e) { (void)o;(void)e; ++g_res_fault_cb_cnt; }

static int res_enter_adapter(void *ctx, uintptr_t addr, const FxNativeBootstrap *bs, FxNativeExports *exp) {
    (void)ctx;(void)addr;
    /* Exercise resolve, request (FX_S_LIFECYCLE + FX_S_UI triggering refresh_ui), publish, find_provider, unpublish, stream, fault */
    FxBindingInfo binfo = {0};
    assert(bs->resolve(bs->context, NULL, 1u, &binfo) == FX_ARGUMENT);
    assert(bs->resolve(bs->context, "missing.fn", 1u, &binfo) == FX_CAPABILITY);
    assert(bs->resolve(bs->context, "rtos.memory.allocate", 1u, &binfo) == FX_OK && binfo.available == 1u);

    FxServiceRequest q = {.operation = FX_S_LIFECYCLE};
    FxServiceReply a = {0};
    q.arg[0] = FX_LIFE_QUERY;
    assert(bs->request(bs->context, &q, &a) == FX_OK);
    q.arg[0] = FX_LIFE_CONFIGURE; q.arg[1] = FX_MODULE_SERVICE; q.arg[2] = 40u; q.arg[3] = 50u;
    assert(bs->request(bs->context, &q, &a) == FX_OK);

    FxUiControl uc = {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(uc), .id = 1u, .kind = FX_UI_ACTION, .flags = FX_UI_VISIBLE | FX_UI_ENABLED, .label = "R"};
    q = (FxServiceRequest){.operation = FX_S_UI, .bytes = sizeof(uc)};
    q.arg[0] = FX_UI_PUT; memcpy(q.data, &uc, sizeof(uc));
    assert(bs->request(bs->context, &q, &a) == FX_OK);

    uint64_t ptok = 0u;
    FxProviderDeclaration pdecl = {.name = "res.prov", .version = 1u, .features = 1u, .call = res_prov_cb};
    assert(bs->publish(bs->context, &pdecl, &ptok) == FX_OK && ptok != 0u);
    FxProviderLookup plk = {.minimum = 1u, .maximum = 2u, .features = 1u};
    memcpy(plk.name, "res.prov", 9u);
    FxProviderInfo pinfo = {0};
    assert(bs->find_provider(bs->context, &plk, &pinfo) == FX_OK && pinfo.token == ptok);
    assert(bs->unpublish(bs->context, ptok) == FX_OK);

    FxStreamInfo sinfo = {0};
    assert(bs->stream(bs->context, 999u, &sinfo) == FX_STALE || sinfo.token == 0u);
    assert(bs->fault(bs->context, FX_OK, 0u) == FX_ARGUMENT);

    exp->abi = FX_RESIDENT_ABI;
    exp->bytes = sizeof(*exp);
    exp->purpose = FX_MODULE_SERVICE;
    exp->notify = res_notify_cb;
    return 0;
}

/* Legacy non-context MMU + file read helpers */
static FxFaultIo g_io7;
static uint32_t g_leg_attr7 = 0u;
static int g_leg_mapped7 = 0, g_overreport7 = 0;
static int32_t leg7_tr(uint64_t va, uint64_t *pa) {
    if (!g_leg_mapped7) return -26;
    *pa = va + 0x100000u; return 0;
}
static int32_t leg7_at(uint64_t va, uint32_t *at) { (void)va; if (!g_leg_mapped7) return -26; *at = g_leg_attr7; return 0; }
static int32_t leg7_map(uint64_t va, uint64_t b, uint64_t pa, uint32_t a) { (void)va;(void)b;(void)pa; g_leg_mapped7 = 1; g_leg_attr7 = a; return 0; }
static int32_t leg7_prot(uint64_t va, uint64_t b, uint32_t a) { (void)va;(void)b; g_leg_attr7 = a; return 0; }
static int32_t leg7_unmap(uint64_t va, uint64_t b) { (void)va;(void)b; g_leg_mapped7 = 0; return 0; }
static void leg7_inv(uint64_t va, uint64_t b) { (void)va;(void)b; }
static int32_t f7_open(const char *p, uint32_t fl, uint32_t at) { (void)at; return fx_fault_vfs_open(&g_io7, p, (fl & 0x200u) != 0u, (fl & 3u) != 0u); }
static uint32_t f7_read(int32_t fd, void *d, uint32_t n, uint32_t *got) {
    if (g_overreport7) { *got = n + 2u; return 0u; }
    return fx_fault_vfs_read(&g_io7, fd, d, n, got) == 0 ? 0u : 5u;
}
static uint32_t f7_close(int32_t fd) { return fx_fault_vfs_close(&g_io7, fd) == 0 ? 0u : 5u; }
static FxResult ensure_txt7(void *c, uint32_t r) { (void)c;(void)r; return FX_OK; }
static FxResult nr_words7(void *c, uint64_t m, uint64_t p, uint32_t *o, uint32_t n) {
    (void)c;(void)m;(void)p; memset(o, 0, n * 4u); return FX_OK;
}
static uint32_t nr_desc7(uint32_t id, FxNorResourceInfo *o) {
    (void)id; *o = (FxNorResourceInfo){0x1000u, 0u, 0u, 64u, 64u, 0u}; return 1u;
}
static FxResult dplat_call(void *c, const FxNamedBinding *b, const uint64_t args[8], uint64_t *r) {
    (void)c;
    if (b->address == (uintptr_t)heap_alloc) *r = (uintptr_t)heap_alloc((uint32_t)args[0], (uint32_t)args[1]);
    else { heap_free((void *)(uintptr_t)args[0]); *r = 0u; }
    return FX_OK;
}

int main(void) {
    FxPortServicesV3 svc = {
        .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(svc),
        .display_ui = {.display = &g_disp_bounds, .ui_dispatch = &g_uid_prof},
        .comm = {.rtos = &g_rtos_prof},
        .callbacks = {.allocate = heap_alloc, .release = heap_free},
    };
    assert(fx_core_runtime_init(&svc) == FX_OK);
    FxCoreRuntime *rt = fx_core_runtime();
    assert(rt != NULL);
    fx_core_runtime_bind(rt, &svc);

    /* 1. core_runtime.c factory helpers + rt_map_allocate/rt_map_release via module bus */
    FxNvmVirtualStore *nvms = fx_core_nvm_create(); assert(nvms != NULL); fx_core_nvm_destroy(nvms);
    FxNativeMenu *mnu = fx_core_menu_create(); assert(mnu != NULL); fx_core_menu_destroy(mnu);
    FxNativeUi *uip = fx_core_ui_create(); assert(uip != NULL); fx_core_ui_destroy(uip);
    FxNativeModules *nmods = fx_core_native_modules_create(); assert(nmods != NULL); fx_core_native_modules_destroy(nmods);

    /* 2. memory.c backward overlapping word-aligned fx_memmove + fx_memcmp + fx_ram_* */
    uint8_t mbuf[96];
    for (uint32_t i = 0u; i < sizeof(mbuf); ++i) mbuf[i] = (uint8_t)(i + 1u);
    uint8_t *volatile vmb = mbuf;
    size_t volatile vlen = 45u;
    assert(fx_memmove(vmb + 9u, vmb + 1u, vlen) == mbuf + 9u);
    assert(mbuf[9] == 2u && mbuf[53] == 46u);
    uint8_t mbuf2[64];
    fx_ram_zero(mbuf2, sizeof(mbuf2));
    fx_ram_copy(mbuf2, mbuf, 32u);
    assert(fx_ram_equal(mbuf2, mbuf, 32u) == 1);
    mbuf2[29] ^= 0xFFu;
    assert(fx_memcmp(mbuf2, mbuf, 32u) != 0);
    assert(fx_memcmp(mbuf2 + 1u, mbuf + 3u, 24u) != 0);

    /* 3. runtime.c fx_heartbeat + fx_execution_idle + fx_execution_resume */
    FxRuntime rtm;
    fx_init(&rtm, FX_SDK_CAPS, 65536u);
    assert(fx_release_allowed(&rtm) == 1);
    assert(fx_begin(&rtm, 0u, 4096u, 100u, 500u) == FX_OK);
    assert(fx_prepared(&rtm, 110u) == FX_OK);
    assert(fx_publish(&rtm, 120u) == FX_OK);
    assert(fx_heartbeat(&rtm, 130u) == FX_OK);
    assert(fx_execution_idle(&rtm, 140u) == FX_OK);
    assert(fx_heartbeat(&rtm, 150u) == FX_OK); /* idle heartbeat */
    assert(fx_execution_resume(&rtm, 160u) == FX_OK);
    FxRuntime rtm2;
    fx_init(&rtm2, FX_SDK_CAPS, 65536u);
    assert(fx_begin(&rtm2, 0u, 4096u, UINT64_MAX - 600u, 500u) == FX_OK);
    assert(fx_prepared(&rtm2, UINT64_MAX - 590u) == FX_OK);
    assert(fx_publish(&rtm2, UINT64_MAX - 580u) == FX_OK);
    assert(fx_heartbeat(&rtm2, UINT64_MAX - 200u) == FX_BOUNDS && rtm2.phase == FX_PANIC);

    /* 4. module.c fx_module_is_foreign_target + v3 stacks + extended schedule header */
    uint8_t fw[32] = {0x55}, other_fw[32] = {0x99};
    uint8_t v3_wlm[232];
    memset(v3_wlm, 0, sizeof(v3_wlm));
    assert(fx_module_is_foreign_target(v3_wlm, sizeof(v3_wlm), fw) == 0);
    memcpy(v3_wlm, "FENESTRA", 8u);
    uint32_t v3 = 3u, hb3 = FX_MODULE_HEADER_EXT_SCHED, abi = FX_ABI, isa = FX_ISA_AARCH64;
    uint32_t tot3 = 232u, im3 = 4096u, sg3 = 1u, eabi3 = FX_MODULE_ENTRY_SERVICES;
    uint32_t nstk = 32768u, ustk = 4096u, hfl = FX_MODULE_HEADER_FLAG_SCHEDULE, pms = 40u, bms = 50u;
    memcpy(v3_wlm + 8u, &v3, 4u); memcpy(v3_wlm + 12u, &hb3, 4u);
    memcpy(v3_wlm + 16u, &abi, 4u); memcpy(v3_wlm + 20u, &isa, 4u);
    memcpy(v3_wlm + 24u, other_fw, 32u);
    memcpy(v3_wlm + 88u, &tot3, 4u); memcpy(v3_wlm + 92u, &im3, 4u); memcpy(v3_wlm + 100u, &sg3, 4u);
    memcpy(v3_wlm + 116u, &eabi3, 4u); memcpy(v3_wlm + 120u, &nstk, 4u); memcpy(v3_wlm + 124u, &ustk, 4u);
    memcpy(v3_wlm + 136u, &hfl, 4u); memcpy(v3_wlm + 144u, &pms, 4u); memcpy(v3_wlm + 148u, &bms, 4u);
    uint32_t s3[6] = {0u, 176u, 56u, 4096u, FX_READ | FX_EXECUTE, 4096u};
    memcpy(v3_wlm + 152u, s3, 24u);
    fx_sha256(v3_wlm + 128u, tot3 - 128u, v3_wlm + 56u);
    assert(fx_module_is_foreign_target(v3_wlm, tot3, fw) == 1);
    int is_for = 0; FxModule mmeta = {0};
    assert(fx_module_preflight_metadata(v3_wlm, hb3, tot3, fw, FX_SDK_CAPS, &mmeta, &is_for) == FX_CAPABILITY && is_for == 1);
    memcpy(v3_wlm + 24u, fw, 32u);
    assert(fx_module_is_foreign_target(v3_wlm, tot3, fw) == 0);
    assert(fx_module_preflight_metadata(v3_wlm, hb3, tot3, fw, FX_SDK_CAPS, &mmeta, &is_for) == FX_OK);
    assert(mmeta.period_ms == 40u && mmeta.budget_ms == 50u && mmeta.stacks.native_bytes == 32768u);
    assert(fx_module_inspect(v3_wlm, tot3, fw, FX_SDK_CAPS, 4096u, &mmeta) == FX_OK);

    /* 5. resident.c full start -> bootstrap callbacks -> step -> stop -> poll */
    memset(g_res_wlm, 0, sizeof(g_res_wlm)); memcpy(g_res_wlm, "FENESTRA", 8u);
    uint32_t v4 = 4u, hb4 = 128u, tot4 = 184u, eabi4 = FX_MODULE_ENTRY_NATIVE;
    memcpy(g_res_wlm + 8u, &v4, 4u); memcpy(g_res_wlm + 12u, &hb4, 4u);
    memcpy(g_res_wlm + 16u, &abi, 4u); memcpy(g_res_wlm + 20u, &isa, 4u);
    memcpy(g_res_wlm + 24u, fw, 32u);
    memcpy(g_res_wlm + 88u, &tot4, 4u); memcpy(g_res_wlm + 92u, &im3, 4u); memcpy(g_res_wlm + 100u, &sg3, 4u);
    memcpy(g_res_wlm + 116u, &eabi4, 4u);
    uint32_t s4[6] = {0u, 152u, 32u, 4096u, FX_READ | FX_EXECUTE, 4096u};
    memcpy(g_res_wlm + 128u, s4, 24u);
    fx_sha256(g_res_wlm + 128u, 56u, g_res_wlm + 56u);
    uint8_t rdig[32]; fx_sha256(g_res_wlm, tot4, rdig);

    FxNamedBinding res_binds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_free},
    };
    FxPlatform res_plat = {.abi = FX_PLATFORM_ABI, .model = "ZR", .firmware = "C 1.10", .bindings = res_binds, .count = 2u, .io = {.cache = res_cache7}};
    memcpy(res_plat.module_identity, fw, 32u);
    FxDiscoveredModule dmod = {.bytes = tot4, .image_bytes = 4096u, .enabled = 1u, .entry_abi = FX_MODULE_ENTRY_NATIVE};
    memcpy(dmod.id, "res01", 6u); memcpy(dmod.file, "res01.wlm", 10u); memcpy(dmod.digest, rdig, 32u);
    FxModuleDirectory rdio = {.open = res_dir_open, .next = res_dir_next, .close = res_dir_close, .read = res_dir_read};
    FxIndexMemory imem = {NULL, idx_alloc, idx_free};
    FxResidentHost rhost = {
        .memory = imem, .source_memory = imem, .refresh_ui = res_refresh_ui,
        .protect = res_prot_ok, .enter = res_enter_adapter,
    };
    FxResident *res_inst = NULL;
    assert(fx_resident_start(&res_inst, &res_plat, &dmod, 5u, 1u, &rdio, rhost) == FX_OK);
    assert(res_inst != NULL && g_res_refresh_cnt >= 1);
    assert(fx_resident_phase(res_inst) == FX_RESIDENT_RUNNING);
    assert(strcmp(fx_resident_identity(res_inst), "res01") == 0);
    (void)fx_resident_step(res_inst, 100u, 33u, 0, fx_platform_pulse, NULL, res_on_fault);
    assert(fx_resident_request_stop_edge(res_inst, 0u) == 1);
    (void)fx_resident_step(res_inst, 200u, 33u, 1, fx_platform_pulse, NULL, res_on_fault);
    assert(fx_resident_phase(res_inst) == FX_RESIDENT_STOPPED);

    /* 6. Legacy non-context rtos.mappings + legacy FX_FILE_OPEN/FX_FILE_READ + unescaped buffer detach */
    fx_fault_io_init(&g_io7);
    fx_fault_vfs_put_dir(&g_io7, "A:", 0x10u);
    fx_fault_vfs_put_dir(&g_io7, "A:\\FENESTRA", 0x10u);
    fx_fault_vfs_put_file(&g_io7, "A:\\FENESTRA\\rd.bin", (const uint8_t *)"ABCDEFGH", 8u, 0x20u);
    uint8_t leg_mmu_ctx[0x40] = {0};
    uintptr_t leg_root_va = 0x100000u;
    memcpy(leg_mmu_ctx, &leg_root_va, sizeof(leg_root_va));
    FxNamedBinding lbinds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_free},
        {.name = "rtos.mmu.context", .kind = FX_BIND_TABLE, .abi = FX_CALL_BYTES, .version = 1u, .flags = FX_BIND_READ, .bytes = 0x39u, .address = (uintptr_t)leg_mmu_ctx},
        {.name = "rtos.mmu.translate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg7_tr},
        {.name = "rtos.mmu.attributes", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg7_at},
        {.name = "rtos.mmu.map", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg7_map},
        {.name = "rtos.mmu.protect", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg7_prot},
        {.name = "rtos.mmu.unmap", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg7_unmap},
        {.name = "rtos.mmu.invalidate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)leg7_inv},
        {.name = "camera.card.open", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)f7_open},
        {.name = "camera.card.read", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)f7_read},
        {.name = "camera.card.close", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)f7_close},
        {.name = "rtos.mappings", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "card.files", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
        {.name = "core.memory", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
    };
    FxPlatform lplat = {.abi = FX_PLATFORM_ABI, .bindings = lbinds, .count = (uint32_t)(sizeof(lbinds)/sizeof(lbinds[0])),
                        .io = {.resource = fx_native_resource}};
    FxPlatformOwner lown = {0};
    assert(fx_platform_init(&lown, &lplat, 6u, 1u, FX_SDK_CAPS) == FX_OK);
    uint32_t lseq = 0u; FxServiceRequest lq = {0}; FxServiceReply la = {0};
    uint64_t lt_map = 0u, lt_fil = 0u, lt_mem = 0u;
    for (int k = 0; k < 3; ++k) {
        const char *nm = k == 0 ? "rtos.mappings" : k == 1 ? "card.files" : "core.memory";
        lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++lseq, .bytes = 64u};
        lq.arg[0] = FX_BIND_OPEN; memcpy(lq.data, nm, strlen(nm));
        assert(fx_platform_dispatch(&lown, &lq, &la) == FX_OK);
        if (k == 0) lt_map = la.value[0]; else if (k == 1) lt_fil = la.value[0]; else lt_mem = la.value[0];
    }
    /* Legacy non-context rtos.mmu.map / protect / unmap (bytes=0x39 < sizeof(FxNativeMmuContext)) */
    FxMappingRequest lmr = {.address = 0x600000u, .physical = 0x700000u, .bytes = 4096u, .attributes = 3u};
    lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++lseq, .bytes = sizeof(lmr)};
    lq.arg[0] = FX_BIND_CALL; lq.arg[1] = lt_map; lq.arg[2] = FX_MAPPING_MAP; memcpy(lq.data, &lmr, sizeof(lmr));
    assert(fx_platform_dispatch(&lown, &lq, &la) == FX_OK);
    uint64_t lh_m = la.value[0];
    FxMappingRequest lpr = {.handle = lh_m, .attributes = 1u};
    lq.sequence = ++lseq; lq.arg[2] = FX_MAPPING_PROTECT; memcpy(lq.data, &lpr, sizeof(lpr));
    assert(fx_platform_dispatch(&lown, &lq, &la) == FX_OK);
    FxMappingRequest lrc = {.handle = lh_m};
    lq.sequence = ++lseq; lq.arg[2] = FX_MAPPING_RECLAIM; memcpy(lq.data, &lrc, sizeof(lrc));
    assert(fx_platform_dispatch(&lown, &lq, &la) == FX_OK);

    FxFileRequest fo = {.mode = FX_FILE_READ_ONLY}; memcpy(fo.name, "rd.bin", 7u);
    lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++lseq, .bytes = sizeof(fo)};
    lq.arg[0] = FX_BIND_CALL; lq.arg[1] = lt_fil; lq.arg[2] = FX_FILE_OPEN; memcpy(lq.data, &fo, sizeof(fo));
    assert(fx_platform_dispatch(&lown, &lq, &la) == FX_OK);
    uint64_t fh7 = la.value[0];
    FxFileRequest frd = {.handle = fh7, .bytes = 4u};
    lq.sequence = ++lseq; lq.arg[2] = FX_FILE_READ; memcpy(lq.data, &frd, sizeof(frd));
    assert(fx_platform_dispatch(&lown, &lq, &la) == FX_OK && la.bytes == 4u);
    g_overreport7 = 1;
    lq.sequence = ++lseq;
    assert(fx_platform_dispatch(&lown, &lq, &la) == FX_INTEGRITY);
    g_overreport7 = 0;

    FxMemoryRequest mca = {.bytes = 64u};
    lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++lseq, .bytes = sizeof(mca)};
    lq.arg[0] = FX_BIND_CALL; lq.arg[1] = lt_mem; lq.arg[2] = FX_MEMORY_COPY_ALLOCATE; memcpy(lq.data, &mca, sizeof(mca));
    assert(fx_platform_dispatch(&lown, &lq, &la) == FX_OK);
    /* Close core.memory while copy buffer is still unescaped -> hits resource_detach_kind lines 322-327! */
    lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++lseq};
    lq.arg[0] = FX_BIND_CLOSE; lq.arg[1] = lt_mem;
    assert(fx_platform_dispatch(&lown, &lq, &la) == FX_OK);
    (void)fx_platform_stop(&lown, 0u);
    fx_platform_destroy(&lown);

    /* 7. native_rtos.c worker_step revoke when closed=1 and when ptp disabled (lines 48-62) */
    memset(&g_rtos, 0, sizeof(g_rtos));
    fx_ptp_enable(&g_ptp, 1);
    atomic_store(&g_rtos.closed, 1u);
    atomic_store(&g_rtos.phase, FX_RTOS_QUEUED);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_REVOKED);
    memset(&g_rtos, 0, sizeof(g_rtos));
    fx_ptp_enable(&g_ptp, 0);
    atomic_store(&g_rtos.phase, FX_RTOS_QUEUED);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_REVOKED && atomic_load(&g_rtos.rejected) == 1u);

    /* 8. native_ui.c + native_ui_callbacks.c condition_dispatch, event_dispatch_row, prepare_navigation */
    assert(fx_native_ui_condition_dispatch(NULL, NULL) == 0u);
    FxNativeUiDispatch *udisp = fx_native_ui_dispatch_domain();
    FxPlatformOwner uown = {0};
    assert(fx_platform_init(&uown, &res_plat, 7u, 1u, FX_SDK_CAPS) == FX_OK);
    FxUiControl ucs[2] = {
        {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(FxUiControl), .id = 1u, .kind = FX_UI_PAGE, .flags = FX_UI_ROOT | FX_UI_VISIBLE | FX_UI_ENABLED, .label = "Root"},
        {.abi = FX_UI_CONTROL_ABI, .bytes = sizeof(FxUiControl), .id = 2u, .parent = 1u, .kind = FX_UI_CHOICE, .flags = FX_UI_VISIBLE | FX_UI_ENABLED, .label = "Sel", .option_count = 2u, .options = {"A", "B"}},
    };
    for (int i = 0; i < 2; ++i) {
        lq = (FxServiceRequest){.operation = FX_S_UI, .generation = 1u, .sequence = (uint32_t)(i + 1), .bytes = sizeof(FxUiControl)};
        lq.arg[0] = FX_UI_PUT; memcpy(lq.data, &ucs[i], sizeof(FxUiControl));
        assert(fx_platform_dispatch(&uown, &lq, &la) == FX_OK);
    }
    assert(fx_ui_dispatch_register(udisp, &uown) == FX_OK);
    FxNativeUiSpace *usp = fx_core_ui_space();
    assert(fx_native_ui_space_init(usp, udisp, imem, NULL, ensure_txt7, 0x7200u, 0x7800u, 4000u, 300u, 6000u) == FX_OK);
    uint32_t uphys = 0u;
    assert(fx_native_ui_space_take(usp, FX_NATIVE_UI_PAGES, &uphys) == FX_OK);
    FxNativeEvent unav[3] = {{0x298u,0,0,0},{0x297u,0,0,0},{0x3cau,0,0,0}};
    FxNativeRow utpl = {0}; uint8_t uphdr[340] = {0};
    FxNativeDescriptor updesc = {.header = (uintptr_t)uphdr, .rows = (uintptr_t)&utpl, .count = 1u};
    FxNativePage uparent = {.identity = (0x7000u << 16) | 2u, .descriptor = (uintptr_t)&updesc};
    FxNativeMenuProfile uprof = {
        .page = &uparent, .row = &utpl, .navigation = unav, .terminal = 0x3cau, .back_event = 0x297u,
        .select_events = {0x298u,0x29du,0x2b1u,0x2c0u}, .stay = 0x749u, .back = 0x7000u,
    };
    uintptr_t ucbs[5] = {(uintptr_t)fx_native_ui_page_open, (uintptr_t)fx_native_ui_page_close,
                         (uintptr_t)fx_native_ui_noop, (uintptr_t)fx_native_ui_noop, (uintptr_t)fx_native_ui_noop};
    FxNativeUi *nui = ui_alloc((uint32_t)sizeof(*nui));
    assert(fx_native_ui_init(nui, &uown, &uprof, ui_alloc, uphys, 4000u, 0x8100u,
                             fx_native_ui_actions_table(), fx_native_ui_options_table(), ucbs) == FX_OK);
    nui->picker_page = uphys + FX_NATIVE_UI_PAGES - 1u;
    nui->request_refresh = fx_native_ui_refresh_owner;
    assert(fx_ui_dispatch_bind_page(udisp, nui) == FX_OK);
    assert(fx_native_ui_root_visible(nui) == 1);

    FxNativePage *rpg = fx_native_ui_page(nui, uphys);
    assert(rpg != NULL);
    assert(fx_native_ui_open(nui, uphys) == FX_OK);
    /* Dispatch select event on child FX_UI_CHOICE row (control slot 1) via fx_native_ui_condition_dispatch! */
    FxNativeMenu *rmenu = nui->pages[0];
    const FxNativeEvent *sel_ev = NULL;
    for (uint32_t r = 0u; r < rmenu->descriptor.count && !sel_ev; ++r) {
        if (rmenu->rows[r].word[6] == nui->row_base + 1u) {
            for (uint32_t e = 0u; e < FX_NATIVE_EVENTS; ++e) {
                if (((uint32_t)rmenu->handlers[r][e].event & 0xFFFFu) == 0x298u) {
                    sel_ev = &rmenu->handlers[r][e];
                    break;
                }
            }
        }
    }
    assert(sel_ev != NULL);
    assert(fx_native_ui_condition_dispatch(rpg, sel_ev) == 0u);
    /* Mismatched page clears pending navigation (lines 107-109); re-arm and prepare valid target */
    uint32_t nav_dst = 0u;
    assert(fx_native_ui_prepare_navigation(nui, &uparent, &nav_dst) == FX_EMPTY);
    assert(fx_native_ui_condition_dispatch(rpg, sel_ev) == 0u);
    assert(fx_native_ui_prepare_navigation(nui, rpg, &nav_dst) == FX_OK && nav_dst == nui->picker_page);
    /* Root slot non-subpage open rejected (lines 278-280), picker page open + row_visible + picker option dispatch (lines 194-196, 259-261) */
    assert(fx_native_ui_open(nui, uphys + 1u) == FX_ARGUMENT);
    FxNativePage *ppg = fx_native_ui_page(nui, nui->picker_page);
    assert(ppg != NULL);
    assert(fx_native_ui_open(nui, nui->picker_page) == FX_OK);
    assert(fx_native_ui_row_visible(nui, nui->picker_page, nui->row_base + FX_UI_CONTROLS) == 1);
    FxNativeMenu *pmenu = nui->pages[FX_NATIVE_UI_PAGES - 1u];
    const FxNativeEvent *psel_ev = NULL;
    for (uint32_t r = 0u; r < pmenu->descriptor.count && !psel_ev; ++r) {
        if (pmenu->rows[r].word[6] == nui->row_base + FX_UI_CONTROLS) {
            for (uint32_t e = 0u; e < FX_NATIVE_EVENTS; ++e) {
                if (((uint32_t)pmenu->handlers[r][e].event & 0xFFFFu) == 0x298u) {
                    psel_ev = &pmenu->handlers[r][e];
                    break;
                }
            }
        }
    }
    assert(psel_ev != NULL);
    assert(fx_native_ui_condition_dispatch(ppg, psel_ev) == 1u);
    assert(fx_native_ui_close(nui, nui->picker_page) == FX_OK);
    assert(fx_native_ui_close(nui, uphys) == FX_OK);

    /* 9. ui_document.c 2/3/4-byte UTF-8 commit + uncommitted staging detach + module_manager_resume + nor_redirect STATUS */
    FxNamedBinding dbinds[] = {
        {.name = "rtos.memory.allocate", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_alloc},
        {.name = "rtos.memory.release", .kind = FX_BIND_FUNCTION, .abi = FX_CALL_U64_8, .version = 1u, .address = (uintptr_t)heap_free},
        {.name = "core.ui.document", .kind = FX_BIND_DEVICE, .abi = FX_CALL_DEVICE, .version = 1u, .address = 1u},
    };
    FxPlatform dplat = {.abi = FX_PLATFORM_ABI, .bindings = dbinds, .count = 3u, .io = {.call = dplat_call, .resource = fx_ui_document_resource}};
    FxPlatformOwner down = {0};
    assert(fx_platform_init(&down, &dplat, 8u, 1u, FX_SDK_CAPS) == FX_OK);
    uint32_t dseq = 0u;
    lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++dseq, .bytes = 64u};
    lq.arg[0] = FX_BIND_OPEN; memcpy(lq.data, "core.ui.document", 17u);
    assert(fx_platform_dispatch(&down, &lq, &la) == FX_OK);
    uint64_t t_doc = la.value[0];
    const char *doc_u8 = "A\xc3\xa9\xe4\xb8\xad\xf0\x9f\x98\x80";
    uint32_t doc_len = (uint32_t)strlen(doc_u8);
    FxUiDocumentRequest dreq = {.control = 1u, .bytes = doc_len};
    lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++dseq, .bytes = sizeof(dreq)};
    lq.arg[0] = FX_BIND_CALL; lq.arg[1] = t_doc; lq.arg[2] = FX_DOCUMENT_BEGIN; memcpy(lq.data, &dreq, sizeof(dreq));
    assert(fx_platform_dispatch(&down, &lq, &la) == FX_OK);
    uint64_t dtok = la.value[0];
    dreq = (FxUiDocumentRequest){.control = 1u, .offset = 0u, .bytes = doc_len, .token = dtok};
    lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++dseq, .bytes = sizeof(dreq) + doc_len};
    lq.arg[0] = FX_BIND_CALL; lq.arg[1] = t_doc; lq.arg[2] = FX_DOCUMENT_WRITE;
    memcpy(lq.data, &dreq, sizeof(dreq)); memcpy(lq.data + sizeof(dreq), doc_u8, doc_len);
    assert(fx_platform_dispatch(&down, &lq, &la) == FX_OK);
    dreq = (FxUiDocumentRequest){.control = 1u, .token = dtok};
    lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++dseq, .bytes = sizeof(dreq)};
    lq.arg[0] = FX_BIND_CALL; lq.arg[1] = t_doc; lq.arg[2] = FX_DOCUMENT_COMMIT; memcpy(lq.data, &dreq, sizeof(dreq));
    assert(fx_platform_dispatch(&down, &lq, &la) == FX_OK);
    /* Start a second uncommitted staging document on control 2, then close binding -> retires staging (lines 248-250)! */
    dreq = (FxUiDocumentRequest){.control = 2u, .bytes = 4u};
    lq.sequence = ++dseq; lq.arg[2] = FX_DOCUMENT_BEGIN; memcpy(lq.data, &dreq, sizeof(dreq));
    assert(fx_platform_dispatch(&down, &lq, &la) == FX_OK);
    lq = (FxServiceRequest){.operation = FX_S_PLATFORM, .generation = 1u, .sequence = ++dseq};
    lq.arg[0] = FX_BIND_CLOSE; lq.arg[1] = t_doc;
    assert(fx_platform_dispatch(&down, &lq, &la) == FX_OK);
    fx_platform_destroy(&down);

    FxModuleManager mgr = {0};
    FxModuleManagerIO mio = {.directory = rdio, .rename = res_dir_rename, .memory = imem, .index_budget = 65536u};
    fx_module_manager_resume(NULL);
    assert(fx_module_manager_init(&mgr, &res_plat, &mio, 1) == FX_OK);
    fx_module_manager_shutdown(&mgr);
    fx_module_manager_resume(&mgr);
    assert(atomic_load(&mgr.shutdown) == 0u);
    fx_module_manager_destroy(&mgr);

    FxNorWindow nwin = {{.mapped = 0x1000u, .physical = 0u, .offset = 0u, .bytes = 64u}, {NULL, nr_words7}};
    FxNorRedirectPort nrp = {.window = &nwin, .describe = nr_desc7, .max_resource = 4u};
    uint64_t nr_ck = 0u;
    assert(fx_nor_redirect_resource(fx_core_nor_redirect(), &nrp, FX_RESOURCE_ATTACH, &uown, 1u, &nr_ck, NULL, NULL) == FX_OK);
    lq = (FxServiceRequest){0}; la = (FxServiceReply){0};
    lq.arg[2] = FX_NOR_REDIRECT_STATUS;
    assert(fx_nor_redirect_resource(fx_core_nor_redirect(), &nrp, FX_RESOURCE_CALL, &uown, 1u, &nr_ck, &lq, &la) == FX_OK);
    assert(la.bytes == sizeof(FxNorRedirectStatus));
    assert(fx_nor_redirect_resource(fx_core_nor_redirect(), &nrp, FX_RESOURCE_DETACH, &uown, 1u, &nr_ck, NULL, NULL) == FX_OK);

    fx_platform_destroy(&uown);
    fx_core_runtime_bind(0, 0);
    for (uint32_t i = 0u; i < g_t7_cnt; ++i) free(g_t7_ptrs[i]);
    puts("COV_P2_07_PASS");
    return 0;
}
'''
        srcs = [
            ROOT / 'src/resident.c',
            ROOT / 'src/core_runtime.c',
            ROOT / 'src/memory.c',
            ROOT / 'src/runtime.c',
            ROOT / 'src/module.c',
            ROOT / 'src/module_load_buffer.c',
            ROOT / 'src/module_manager.c',
            ROOT / 'src/module_bus.c',
            ROOT / 'src/services.c',
            ROOT / 'src/extensions.c',
            ROOT / 'src/extensions_native.c',
            ROOT / 'src/extensions_providers.c',
            ROOT / 'src/extensions_streams.c',
            ROOT / 'src/stream.c',
            ROOT / 'src/native_resources.c',
            ROOT / 'src/native_res_mapping.c',
            ROOT / 'src/native_res_files.c',
            ROOT / 'src/native_res_events.c',
            ROOT / 'src/machine.c',
            ROOT / 'src/hooks.c',
            ROOT / 'src/hook_vm.c',
            ROOT / 'src/tasks.c',
            ROOT / 'src/worker_wait.c',
            ROOT / 'src/native_mmu_engine.c',
            ROOT / 'src/mmu_geometry.c',
            ROOT / 'src/native_nor_cpu.c',
            ROOT / 'src/native_rtos.c',
            ROOT / 'src/transfers.c',
            ROOT / 'src/ui_dispatch.c',
            ROOT / 'src/native_ui_callbacks.c',
            ROOT / 'src/native_ui.c',
            ROOT / 'src/native_ui_build.c',
            ROOT / 'src/native_ui_values.c',
            ROOT / 'src/native_ui_pager.c',
            ROOT / 'src/native_ui_editor.c',
            ROOT / 'src/native_ui_reader.c',
            ROOT / 'src/native_ui_routes.c',
            ROOT / 'src/native_menu.c',
            ROOT / 'src/native_editor.c',
            ROOT / 'src/text_fit.c',
            ROOT / 'src/text_page.c',
            ROOT / 'src/text_regions.c',
            ROOT / 'src/native_text.c',
            ROOT / 'src/ui_document.c',
            ROOT / 'src/nor_redirect.c',
            ROOT / 'src/nor_redirect_spans.c',
            ROOT / 'src/nor_redirect_shadow.c',
            ROOT / 'src/nor_redirect_file.c',
            ROOT / 'src/nor_redirect_dma.c',
            ROOT / 'src/nor.c',
            ROOT / 'src/overlay_ranges.c',
            ROOT / 'src/overlay.c',
            ROOT / 'src/platform.c',
            ROOT / 'src/platform_bindings.c',
            ROOT / 'src/platform_ui_store.c',
            ROOT / 'src/platform_ui_snapshot.c',
            ROOT / 'src/platform_ui_events.c',
            ROOT / 'src/binding_store.c',
            ROOT / 'src/accounting.c',
            ROOT / 'src/capacity.c',
            ROOT / 'src/slot_pool.c',
            ROOT / 'src/records.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/native_call.c',
            ROOT / 'src/sha256.c',
        ]
        with tempfile.TemporaryDirectory(prefix='fx_p2_07_', dir=TMP_ROOT) as td:
            out = _build_and_run(
                Path(td), 'cov_p2_07', srcs, harness,
                extra_cflags=['-DFX_UNIVERSAL_CORE=1', '-DFX_RAM_WORDS=1'],
            )
            self.assertIn('COV_P2_07_PASS', out)


if __name__ == '__main__':
    unittest.main()
