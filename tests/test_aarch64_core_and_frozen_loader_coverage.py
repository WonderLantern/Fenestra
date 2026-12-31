#!/usr/bin/env python3
"""AArch64 Unicorn llvm-cov closure for `core_aarch64_asm` (4 files) and `frozen_boot_el1` (3 files).

Compiles unmodified production AArch64 sources:
  1. `core_aarch64_asm`:
     - `src/native_ui_dispatch.c`
     - `src/native_rtos_monitor.c`
     - `src/platform_native.c`
     - `src/native_hook_pages.c`
  2. `frozen_boot_el1`:
     - `src/card_boot_native.c`
     - `src/card_boot_entry.c`
     - `src/card_port_install.c`
with `clang --target=aarch64-none-elf` + `ld.lld`, executes every reachable branch inside
AArch64 Unicorn EL1 with realistic system-register / AT S1E1R / AT S1E1W / D-cache / MMU
alias simulation, and verifies strict behavioral contracts (automatically harvested by
`host/run_coverage_ledger.py` via `__llvm_prf_cnts`).
"""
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
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT / 'host'))

from _native_runner import default_tmp_root  # noqa: E402


def _find_llvm_tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    clang = shutil.which('clang')
    if clang:
        cp = Path(clang).resolve()
        sib = cp.with_name(name + cp.suffix)
        if sib.is_file():
            return str(sib)
    return ''


def _require_a64_unicorn(tc: unittest.TestCase):
    clang = _find_llvm_tool('clang')
    lld = _find_llvm_tool('ld.lld')
    objcopy = _find_llvm_tool('llvm-objcopy')
    nm = _find_llvm_tool('llvm-nm')
    strict = os.environ.get('FENESTRA_STRICT_TESTS') == '1'
    if not all((clang, lld, objcopy, nm)):
        if strict or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('LLVM AArch64 tools (clang, ld.lld, llvm-objcopy, llvm-nm) required')
        tc.skipTest('LLVM AArch64 tools not available')
    try:
        import unicorn as uc_mod
        import unicorn.arm64_const as a64
    except ImportError:
        if strict or os.environ.get('FENESTRA_REQUIRE_UNICORN') == '1':
            tc.fail('Unicorn engine required')
        tc.skipTest('Unicorn engine not available')
    return clang, lld, objcopy, nm, uc_mod, a64


def _parse_nm_symbols(nm: str, elf: Path) -> dict[str, int]:
    r = subprocess.run([nm, '-n', str(elf)], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f'llvm-nm failed:\n{r.stderr}')
    syms: dict[str, int] = {}
    for ln in r.stdout.splitlines():
        parts = ln.split()
        if len(parts) >= 3:
            try:
                syms[parts[2]] = int(parts[0], 16)
            except ValueError:
                pass
    return syms


class AArch64CoreAndFrozenLoaderCoverageTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        self._td = tempfile.TemporaryDirectory(prefix='fx_a64_95_', dir=tmp_root)
        self.td = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_01_core_aarch64_asm_4files_unicorn_closure(self) -> None:
        """Executes REAL compiled AArch64 native_ui_dispatch.c, native_rtos_monitor.c,
        platform_native.c, and native_hook_pages.c in Unicorn EL1."""
        clang, lld, objcopy, nm, uc_mod, a64 = _require_a64_unicorn(self)
        from profile_registry import load_raw_profiles
        from platform_profiles import PROFILES

        inc_dir = self.td / 'inc_core'
        inc_dir.mkdir()
        p = PROFILES['zr-c110']
        sha_bytes = bytes.fromhex(p['sha256'])
        mod_bytes = bytes.fromhex(p['module_identity'])
        (inc_dir / 'platform_bindings.h').write_text(
            '#include "fenestra_platform.h"\n'
            '#define FX_TARGET_MODEL "Z R"\n'
            '#define FX_TARGET_VERSION "C 1.10"\n'
            '#define FX_TARGET_IDENTITY {' + ','.join(map(str, sha_bytes)) + '}\n'
            '#define FX_TARGET_MODULE_IDENTITY {' + ','.join(map(str, mod_bytes)) + '}\n'
            '#define FX_TARGET_CARD_STREAM_LIMIT 30u\n'
            '#define FX_TARGET_CARD_STREAM_EXHAUSTED UINT32_C(0x80000901)\n'
            'static const FxNamedBinding fx_target_bindings[] = {\n'
            '  {"rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1, FX_BIND_ESCAPE, FX_SDK_NATIVE, 0, 0x50001000u, {0}},\n'
            '};\n',
            encoding='utf-8',
            newline='\n',
        )
        # Keep load_raw_profiles referenced so registry sanity is verified
        self.assertIn('zr-c110', load_raw_profiles(ROOT))

        code_base = 0x50000000
        code_sz = 0x00200000
        halt_addr = 0x501FF000
        stack_base = 0x51000000
        stack_sz = 0x00040000
        scratch_base = 0x52000000
        scratch_sz = 0x00040000

        ld_script = f'''
SECTIONS {{
  . = {code_base:#x};
  .text : {{ *(.text .text.*) }}
  .rodata : {{ *(.rodata .rodata.*) }}
  .data : {{ *(.data .data.*) }}
  . = ALIGN(64);
  .bss : {{ *(.bss .bss.* COMMON) }}
}}
'''
        (self.td / 'core_a64.ld').write_text(ld_script, encoding='utf-8', newline='\n')

        drv_c = r'''
#include <stdint.h>
#include <stddef.h>
#include <stdatomic.h>
#include "fenestra_memory.h"
#include "fenestra_platform_native.h"
#include "fenestra_native_context.h"
#include "fenestra_machine.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_native_apps.h"
#include "fenestra_tasks.h"
#include "fenestra_translation.h"
#include "fenestra_native_rtos.h"
#include "fenestra_hooks.h"
#include "fenestra_native_mapping.h"
#include "fenestra_mmu_context.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_capacity.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_ptp.h"

extern uint64_t fx_native_translation(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);

/* Controls inspected by Python Unicorn system-register / AT hooks */
volatile uint64_t g_at_fault_va = 0u;
volatile uint64_t g_cpacr_val = (UINT64_C(3) << 20);
volatile uint64_t g_tpidr_val = 0u;

/* ---- 1. Mocks for native_ui_dispatch.c ---- */
static FxNativeUiDispatch g_uid;
static FxNativeUiDispatch *g_uid_ptr = &g_uid;
static FxNativeApps g_apps;
static FxNativePage g_cur_page;
static const FxNativePage *g_cur_page_ptr = &g_cur_page;
static uint32_t g_ui_find_hit = 1u, g_apps_flushes = 0u;
static uint32_t g_poll_ret = 0x11u, g_wait_ret = 500u;
static uint32_t g_disp_polls = 0u, g_disp_waits = 0u, g_disp_reqs = 0u, g_disp_caps = 0u;
static uint32_t g_tasks_pend = 0u, g_tasks_polled = 0u, g_tasks_cap_rc = FX_OK;
static uintptr_t g_task_slot_word = 0x12345678u;

static const FxNativePage *ui_cur_page(void) { return g_cur_page_ptr; }
static uint32_t ui_poll_fn(void *fl) { (void)fl; return g_poll_ret; }
static uint32_t ui_next_wait_fn(void) { return g_wait_ret; }
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {
    .current_page = (uintptr_t)ui_cur_page,
    .poll = (uintptr_t)ui_poll_fn,
    .next_wait = (uintptr_t)ui_next_wait_fn,
    .interval_ms = 50u,
};
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return g_uid_ptr; }
FxNativeApps *fx_native_apps_domain(void) { return &g_apps; }
FxNativeUi *fx_native_ui_find_page(uint32_t id) { (void)id; return g_ui_find_hit ? (FxNativeUi *)(uintptr_t)0x52001000u : 0; }
FxResult fx_native_apps_flush_native(void) { ++g_apps_flushes; return FX_OK; }
FxResult fx_native_ui_flush_owner(FxPlatformOwner *o) { (void)o; return FX_OK; }
void fx_ui_dispatch_capture(FxNativeUiDispatch *d, uintptr_t t) { atomic_store(&d->task, t); ++g_disp_caps; }
FxResult fx_ui_dispatch_request(FxNativeUiDispatch *d, FxPlatformOwner *o) { (void)d; (void)o; ++g_disp_reqs; return FX_OK; }
FxResult fx_ui_dispatch_poll(FxNativeUiDispatch *d, uintptr_t t, int mp, FxResult (*fl)(FxPlatformOwner *)) {
    (void)d; (void)t; (void)mp; (void)fl; ++g_disp_polls; return FX_OK;
}
uint32_t fx_ui_dispatch_wait(const FxNativeUiDispatch *d, uintptr_t t, int mp, uint32_t w, uint32_t iv) {
    (void)d; (void)t; (void)mp; (void)iv; ++g_disp_waits; return w;
}
int fx_tasks_pending(const FxTaskDomain *t) { (void)t; return (int)g_tasks_pend; }
FxResult fx_tasks_capture(FxTaskDomain *t, uintptr_t task) { (void)t; (void)task; return (FxResult)g_tasks_cap_rc; }
FxResult fx_tasks_poll(FxTaskDomain *t, uintptr_t task) { (void)t; (void)task; ++g_tasks_polled; return FX_OK; }

/* ---- 2. Mocks for native_rtos_monitor.c ---- */
static FxPtp g_mon_ptp;
static int g_mon_ptp_enabled = 1;
static FxPtp *mon_ptp_cb(void) { return g_mon_ptp_enabled ? &g_mon_ptp : 0; }
static void *mon_alloc_cb(uint32_t b, uint32_t f) { (void)b; (void)f; return (void *)0x52002000u; }
static void mon_free_cb(void *p) { (void)p; }
static int32_t mon_mmu_attr_cb(uintptr_t a, uint32_t *out) { (void)a; if (out) *out = 0u; return 0; }
static int32_t mon_mmu_prot_cb(uintptr_t a, uint64_t l, uint32_t fl) { (void)a; (void)l; (void)fl; return 0; }
static void mon_mmu_inv_cb(void) {}
const FxNativeRtosProfile fx_native_rtos_profile = {
    .ptp = mon_ptp_cb,
    .allocate = mon_alloc_cb,
    .release = mon_free_cb,
    .mmu_attributes = mon_mmu_attr_cb,
    .mmu_protect = mon_mmu_prot_cb,
    .mmu_invalidate = mon_mmu_inv_cb,
};
static uint32_t g_rtos_req_calls = 0u;
uint32_t fx_rtos_request(const uint8_t *in, uint32_t bytes, uint8_t *out, uint32_t *n) {
    (void)in; (void)bytes; (void)out; *n = 4u; ++g_rtos_req_calls; return FX_PTP_OK;
}
uint32_t fx_ptp_payload_limit(const FxPtp *p) { (void)p; return 4096u; }

/* ---- 3. Mocks for platform_native.c ---- */
static uint64_t g_call_sum = 0u;
static uint64_t sample_fn8(uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                           uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    g_call_sum = a0 + a1 + a2 + a3 + a4 + a5 + a6 + a7;
    return g_call_sum;
}
static uint32_t g_prov_calls = 0u, g_nat_res_calls = 0u, g_aapcs_calls = 0u;
static FxResult sample_provider(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *ow,
                                uint64_t tok, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)op; (void)b; (void)ow; (void)tok; (void)ck; (void)q; (void)a;
    ++g_prov_calls;
    return FX_OK;
}
FxResult fx_native_resource(void *c, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *ow,
                            uint64_t tok, uint64_t *ck, const FxServiceRequest *q, FxServiceReply *a) {
    (void)c; (void)op; (void)b; (void)ow; (void)tok; (void)ck; (void)q; (void)a;
    ++g_nat_res_calls;
    return FX_OK;
}
void fx_native_aapcs64(FxNativeCallFrame *f, uintptr_t fn) { (void)f; (void)fn; ++g_aapcs_calls; }
FxResult fx_native_ui_space_observe(FxNativeUiSpace *s, FxCapacityDomain *p, FxCapacityDomain *t) {
    (void)s; (void)p; (void)t; return FX_OK;
}

uint32_t fx_ptp_get32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
uint64_t fx_ptp_get64(const uint8_t *p) {
    return (uint64_t)fx_ptp_get32(p) | ((uint64_t)fx_ptp_get32(p + 4u) << 32);
}
void fx_ptp_put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
void fx_ptp_put64(uint8_t *p, uint64_t v) {
    fx_ptp_put32(p, (uint32_t)v); fx_ptp_put32(p + 4u, (uint32_t)(v >> 32));
}
const FxNamedBinding *fx_platform_find(const FxPlatformOwner *o, const char *name) {
    if (!o || !o->platform || !name) return 0;
    for (uint32_t i = 0u; i < o->platform->count; ++i) {
        const char *a = o->platform->bindings[i].name, *b = name;
        while (*a && *a == *b) { ++a; ++b; }
        if (*a == 0 && *b == 0) return &o->platform->bindings[i];
    }
    return 0;
}
FxResult fx_capacity_init(FxCapacityRegistry *r, FxIndexMemory m, FxAllocationObserver o) {
    (void)m; (void)o;
    if (!r) return FX_ARGUMENT;
    memset(r, 0, sizeof(*r));
    return FX_OK;
}
FxResult fx_capacity_register(FxCapacityRegistry *r, FxCapacityDomain *d, const char *name, uint64_t lim, uint32_t exh) {
    (void)name; (void)lim; (void)exh;
    if (!r || !d) return FX_ARGUMENT;
    memset(d, 0, sizeof(*d));
    return FX_OK;
}
void fx_capacity_publish(FxCapacityRegistry *r) {
    if (r) atomic_store(&r->ready, 1u);
}
void fx_capacity_card_domain_name(char out[32]) {
    const char *s = "camera.card.streams.a";
    for (uint32_t i = 0u; i < 32u; ++i) { out[i] = s[i]; if (!s[i]) break; }
}
uint64_t fx_native_mmu_lock_enter(int32_t (*spin_try)(void *), FxNativeMmuContext *source, FxNativeMmuContext *view) {
    (void)view;
    if (spin_try && spin_try(source)) return (UINT64_C(1) << 63);
    return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t token, int32_t (*spin_unlock)(void *), FxNativeMmuContext *source, const FxNativeMmuContext *view) {
    (void)token;
    if (view && source) memcpy(source->allocated, view->allocated, sizeof(source->allocated));
    return spin_unlock ? (int64_t)spin_unlock(source) : 0;
}
FxResult fx_native_mmu_collect_roots_locked(const FxNativeMmuContext *src, uint64_t out[FX_NOR_CPU_MAX_ROOTS], uint32_t *count) {
    if (!src || !src->root || (src->root & 4095u)) return FX_STATE;
    uint32_t n = 0u;
    out[n++] = src->root;
    if (src->private_roots) {
        for (uint32_t i = 0u; i < 3u; ++i) {
            uint64_t r = src->roots[i];
            if (!r) continue;
            if (r & 4095u) return FX_STATE;
            int dup = 0;
            for (uint32_t j = 0u; j < n; ++j) if (out[j] == r) dup = 1;
            if (!dup) out[n++] = r;
        }
    }
    *count = n;
    return FX_OK;
}

/* ---- 4. Mocks for native_hook_pages.c ---- */
static FxNativeMappingRegistry g_map_reg;
static FxNativeMappingRegistry *g_map_reg_ptr = &g_map_reg;
FxNativeMappingRegistry *fx_native_mappings(void) { return g_map_reg_ptr; }
void fx_hook_page_encode(uint8_t *code, FxHookCell *cells) { (void)code; (void)cells; }

static FxNativeMmuContext g_hk_mmu;
static uint32_t g_hk_attr = 4u;
static int g_hk_prot_fail = 0, g_hk_attr_fail = 0, g_hk_trans_fail = 0;
static int g_hk_spin_try_rc = 0, g_hk_spin_unlock_rc = 0;
static int g_hk_bump_alloc = 0, g_hk_mutate_roots = 0, g_hk_cache_fail = 0;
static uint32_t g_hk_prot_calls = 0u, g_hk_inv_calls = 0u;
static int g_hk_prot_fail_at = 0, g_hk_attr_mismatch_at = 0;

static int32_t hk_translate(void *v, uint64_t va, uint64_t *pa, int32_t lv) {
    (void)v; (void)lv;
    if (g_hk_trans_fail) return -1;
    *pa = va;
    return 0;
}
static int32_t hk_attributes(void *v, uint64_t va, uint32_t *a, int32_t lv) {
    (void)v; (void)va; (void)lv;
    if (g_hk_attr_fail) return -1;
    *a = g_hk_attr;
    if (g_hk_attr_mismatch_at && (int)g_hk_prot_calls == g_hk_attr_mismatch_at) *a ^= 0x10u;
    return 0;
}
static int32_t hk_protect(void *v, uint64_t va, uint64_t len, uint32_t a, uint32_t f, int32_t lv) {
    FxNativeMmuContext *mv = (FxNativeMmuContext *)v;
    (void)va; (void)len; (void)f; (void)lv;
    ++g_hk_prot_calls;
    if (g_hk_bump_alloc) mv->allocated[0] |= 0x04u;
    if (g_hk_prot_fail || (g_hk_prot_fail_at && (int)g_hk_prot_calls == g_hk_prot_fail_at)) return -1;
    g_hk_attr = a;
    return 0;
}
static void hk_invalidate(void) {
    ++g_hk_inv_calls;
    if (g_hk_mutate_roots) {
        g_hk_mmu.roots[0] = 0x52030000u;
        g_hk_mmu.private_roots = 1u;
        g_hk_mutate_roots = 0;
    }
}
static int32_t hk_spin_try(void *l) { (void)l; return g_hk_spin_try_rc; }
static int32_t hk_spin_unlock(void *l) { (void)l; return g_hk_spin_unlock_rc; }
static FxResult hk_cache_cb(void *c, uintptr_t a, uint32_t n, uint32_t op) {
    (void)c; (void)a; (void)n; (void)op;
    return g_hk_cache_fail ? FX_IO : FX_OK;
}

static FxNamedBinding g_hk_binds[8];
static FxPlatform g_hk_plat;
static FxPlatformOwner g_hk_owner;
static uint8_t g_hk_code_page[8192] __attribute__((aligned(4096)));

static uint32_t test_ui_dispatch(void) {
    /* 1. tpidr_el1 == 0 and d == NULL branches */
    g_tpidr_val = 0u;
    g_uid_ptr = 0;
    fx_native_ui_capture_task();
    fx_native_ui_refresh_owner(&g_hk_owner);
    if (fx_native_ui_poll_native(0) != g_poll_ret) return 101u;
    if (fx_native_ui_wait_native() != g_wait_ret) return 102u;

    /* 2. Active tpidr_el1 + apps pending + tasks pending + module page hit & miss */
    g_uid_ptr = &g_uid;
    memset(&g_uid, 0, sizeof(g_uid));
    g_tpidr_val = (uintptr_t)&g_task_slot_word;
    fx_native_ui_capture_task();
    if (atomic_load(&g_uid.task) != g_task_slot_word || g_disp_caps != 1u) return 103u;
    fx_native_ui_refresh_owner(&g_hk_owner);
    if (g_disp_reqs != 1u) return 104u;

    g_cur_page.identity = (0x7100u << 16);
    g_cur_page_ptr = &g_cur_page;
    g_ui_find_hit = 1u;
    atomic_store(&g_apps.navigation_pending, 1u);
    g_tasks_pend = 1u;
    g_tasks_cap_rc = FX_OK;
    if (fx_native_ui_poll_native(0) != g_poll_ret) return 105u;
    if (g_apps_flushes != 1u || g_tasks_polled != 1u || g_disp_polls != 1u) return 106u;

    /* wait_native clamps result > interval_ms on both apps_pending and tasks_pending */
    g_wait_ret = 500u;
    if (fx_native_ui_wait_native() != 50u) return 107u;
    atomic_store(&g_apps.navigation_pending, 0u);
    g_wait_ret = 500u;
    if (fx_native_ui_wait_native() != 50u) return 108u;

    /* current_page == NULL branch + non-matching task branch */
    g_cur_page_ptr = 0;
    g_ui_find_hit = 0u;
    g_tasks_pend = 0u;
    g_task_slot_word = 0x99999999u;
    g_wait_ret = 20u;
    if (fx_native_ui_wait_native() != 20u) return 109u;
    if (fx_native_ui_poll_native(0) != g_poll_ret) return 110u;
    return 0u;
}

static uint32_t test_rtos_monitor(void) {
    uint8_t inb[64], outb[128];
    uint32_t n = 0u;
    uint64_t par = 0u;
    static uint64_t rw_buf[4] __attribute__((aligned(8)));
    rw_buf[0] = UINT64_C(0x0102030405060708);

    /* fx_rtos_read: invalid args, AT fault, and valid read */
    if (fx_rtos_read((uintptr_t)rw_buf, 0u, outb, &par) != 0) return 201u;
    if (fx_rtos_read((uintptr_t)rw_buf, 8u, 0, &par) != 0) return 202u;
    g_at_fault_va = (uintptr_t)rw_buf & ~UINT64_C(4095);
    if (fx_rtos_read((uintptr_t)rw_buf, 8u, outb, &par) != 0 || !(par & 1u)) return 203u;
    g_at_fault_va = 0u;
    if (fx_rtos_read((uintptr_t)rw_buf, 8u, outb, &par) != 1) return 204u;
    if (fx_ptp_get64(outb) != UINT64_C(0x0102030405060708)) return 205u;

    /* fx_rtos_debug: short packet */
    if (fx_rtos_debug(inb, 2u, outb, &n) != FX_PTP_ARGUMENT) return 206u;

    /* op=0: bad extra bytes, then valid with mmu_ops -> caps bit 6 set */
    fx_ptp_put32(inb, 0u);
    if (fx_rtos_debug(inb, 8u, outb, &n) != FX_PTP_ARGUMENT) return 207u;
    if (fx_rtos_debug(inb, 4u, outb, &n) != FX_PTP_OK || n != 96u) return 208u;
    if (memcmp(outb, "FXT1", 4u) != 0 || !(fx_ptp_get32(outb + 8u) & 64u)) return 209u;

    /* op=1: AT translate read & write & bad args */
    fx_ptp_put32(inb, 1u);
    if (fx_rtos_debug(inb, 8u, outb, &n) != FX_PTP_ARGUMENT) return 210u;
    fx_ptp_put64(inb + 4u, (uintptr_t)rw_buf);
    fx_ptp_put32(inb + 12u, 2u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_ARGUMENT) return 211u;
    fx_ptp_put32(inb + 12u, 0u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_OK || n != 8u) return 212u;
    fx_ptp_put32(inb + 12u, 1u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_OK || n != 8u) return 213u;

    /* op=2 (read): 8B, 4B, 2B, 1B/3B unaligned, 0B, AT fault, bad bytes, NULL ptp fallback */
    fx_ptp_put32(inb, 2u);
    if (fx_rtos_debug(inb, 8u, outb, &n) != FX_PTP_ARGUMENT) return 214u;
    fx_ptp_put64(inb + 4u, (uintptr_t)rw_buf);
    fx_ptp_put32(inb + 12u, 8u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_OK || n != 8u) return 215u;
    fx_ptp_put32(inb + 12u, 4u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_OK || n != 4u) return 216u;
    fx_ptp_put32(inb + 12u, 2u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_OK || n != 2u) return 217u;
    fx_ptp_put64(inb + 4u, (uintptr_t)rw_buf + 1u);
    fx_ptp_put32(inb + 12u, 3u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_OK || n != 3u) return 218u;
    g_mon_ptp_enabled = 0;
    fx_ptp_put32(inb + 12u, 0u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_OK || n != 0u) return 219u;
    g_mon_ptp_enabled = 1;
    g_at_fault_va = (uintptr_t)rw_buf & ~UINT64_C(4095);
    fx_ptp_put64(inb + 4u, (uintptr_t)rw_buf);
    fx_ptp_put32(inb + 12u, 4u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_ARGUMENT) return 220u;
    g_at_fault_va = 0u;
    fx_ptp_put32(inb + 12u, 5000u);
    if (fx_rtos_debug(inb, 16u, outb, &n) != FX_PTP_ARGUMENT) return 221u;

    /* op=3 (write): 8B, 4B, 2B, 3B unaligned */
    fx_ptp_put32(inb, 3u);
    fx_ptp_put64(inb + 4u, (uintptr_t)rw_buf);
    fx_ptp_put32(inb + 12u, 8u);
    fx_ptp_put64(inb + 16u, UINT64_C(0x1122334455667788));
    if (fx_rtos_debug(inb, 24u, outb, &n) != FX_PTP_OK || rw_buf[0] != UINT64_C(0x1122334455667788)) return 222u;
    fx_ptp_put32(inb + 12u, 4u);
    fx_ptp_put32(inb + 16u, 0xAABBCCDDu);
    if (fx_rtos_debug(inb, 20u, outb, &n) != FX_PTP_OK) return 223u;
    fx_ptp_put32(inb + 12u, 2u);
    inb[16] = 0x55u; inb[17] = 0x66u;
    if (fx_rtos_debug(inb, 18u, outb, &n) != FX_PTP_OK) return 224u;
    fx_ptp_put64(inb + 4u, (uintptr_t)rw_buf + 1u);
    fx_ptp_put32(inb + 12u, 3u);
    inb[16] = 1u; inb[17] = 2u; inb[18] = 3u;
    if (fx_rtos_debug(inb, 19u, outb, &n) != FX_PTP_OK) return 225u;

    /* op=4 forward to fx_rtos_request & unsupported op=99 */
    fx_ptp_put32(inb, 4u);
    if (fx_rtos_debug(inb, 4u, outb, &n) != FX_PTP_OK || g_rtos_req_calls != 1u) return 226u;
    fx_ptp_put32(inb, 99u);
    if (fx_rtos_debug(inb, 4u, outb, &n) != FX_PTP_UNSUPPORTED) return 227u;
    return 0u;
}

static uint32_t test_platform_native(void) {
    /* 1. fx_native_translation + fx_native_context across ALL 14 fields + default */
    uint64_t tr = fx_native_translation(0x52000000u, FX_TRANSLATE_EL1_READ, 0, 0, 0, 0, 0, 0);
    if ((tr & 1u) != 0u) return 301u;
    const uint64_t fields[] = {
        FX_CONTEXT_TPIDR_EL1, FX_CONTEXT_MPIDR_EL1, FX_CONTEXT_CURRENT_EL, FX_CONTEXT_DAIF,
        FX_CONTEXT_SPSEL, FX_CONTEXT_SP, FX_CONTEXT_COUNTER, FX_CONTEXT_FREQUENCY,
        FX_CONTEXT_TTBR0_EL1, FX_CONTEXT_TTBR1_EL1, FX_CONTEXT_SCTLR_EL1, FX_CONTEXT_MAIR_EL1,
        FX_CONTEXT_TCR_EL1, FX_CONTEXT_CPACR_EL1,
    };
    for (uint32_t i = 0u; i < (uint32_t)(sizeof(fields) / sizeof(fields[0])); ++i) {
        uint64_t v = fx_native_context(fields[i], 0, 0, 0, 0, 0, 0, 0);
        if (fields[i] == FX_CONTEXT_SP && v == 0u) return 302u;
    }
    if (fx_native_context(9999u, 0, 0, 0, 0, 0, 0, 0) != UINT64_MAX) return 303u;

    /* 2. fx_platform_native_io() + fx_platform_target() */
    FxPlatformIO io = fx_platform_native_io();
    const FxPlatform *tp = fx_platform_target();
    if (!tp || tp->abi != FX_PLATFORM_ABI) return 304u;

    /* read_bytes & write_bytes */
    static uint8_t membuf[128] __attribute__((aligned(64)));
    uint8_t srcb[8] = {1, 2, 3, 4, 5, 6, 7, 8}, dstb[8] = {0};
    if (io.write(0, (uintptr_t)membuf, srcb, 8u) != FX_OK) return 305u;
    if (io.read(0, (uintptr_t)membuf, dstb, 8u) != FX_OK) return 306u;
    if (memcmp(srcb, dstb, 8u) != 0) return 307u;

    /* call */
    FxNamedBinding bf = {.address = (uintptr_t)sample_fn8};
    uint64_t args8[8] = {1, 2, 3, 4, 5, 6, 7, 8}, outv = 0u;
    if (io.call(0, &bf, args8, &outv) != FX_OK || outv != 36u) return 308u;

    /* scalar: bounds checks + 1/2/4/8B load & store */
    if (io.scalar(0, (uintptr_t)membuf, 3u, &outv, 0u) != FX_BOUNDS) return 309u;
    if (io.scalar(0, (uintptr_t)membuf + 1u, 4u, &outv, 0u) != FX_BOUNDS) return 310u;
    if (io.scalar(0, (uintptr_t)membuf, 4u, 0, 0u) != FX_BOUNDS) return 311u;
    const uint32_t widths[4] = {1u, 2u, 4u, 8u};
    for (uint32_t i = 0u; i < 4u; ++i) {
        uint64_t wv = UINT64_C(0x1122334455667788), rv = 0u;
        if (io.scalar(0, (uintptr_t)membuf, widths[i], &wv, 1u) != FX_OK) return 312u + i;
        if (io.scalar(0, (uintptr_t)membuf, widths[i], &rv, 0u) != FX_OK) return 316u + i;
    }

    /* cache: QUERY (valid + bad), BARRIER, CLEAN, INVALIDATE (aligned + unaligned), CLEAN_INVALIDATE, INSTRUCTIONS, bad */
    FxMachineInfo minfo;
    memset(&minfo, 0, sizeof(minfo));
    if (io.cache(0, 0u, sizeof(minfo), FX_MACHINE_QUERY) != FX_ARGUMENT) return 320u;
    if (io.cache(0, (uintptr_t)&minfo, sizeof(minfo), FX_MACHINE_QUERY) != FX_OK || minfo.data_line != 64u) return 321u;
    if (io.cache(0, 0u, 0u, FX_MACHINE_BARRIER) != FX_OK) return 322u;
    if (io.cache(0, (uintptr_t)membuf, 0u, FX_MACHINE_CLEAN) != FX_BOUNDS) return 323u;
    if (io.cache(0, (uintptr_t)membuf + 4u, 64u, FX_MACHINE_INVALIDATE) != FX_BOUNDS) return 324u;
    if (io.cache(0, (uintptr_t)membuf, 128u, FX_MACHINE_CLEAN) != FX_OK) return 325u;
    if (io.cache(0, (uintptr_t)membuf, 128u, FX_MACHINE_INVALIDATE) != FX_OK) return 326u;
    if (io.cache(0, (uintptr_t)membuf, 128u, FX_MACHINE_CLEAN_INVALIDATE) != FX_OK) return 327u;
    if (io.cache(0, (uintptr_t)membuf, 128u, FX_MACHINE_INSTRUCTIONS) != FX_OK) return 328u;

    /* resource: provider vs non-provider */
    FxNamedBinding bp = {.flags = FX_BIND_PROVIDER, .address = (uintptr_t)sample_provider};
    FxNamedBinding bn = {.flags = 0u, .address = 1u};
    uint64_t ck = 0u;
    if (io.resource(0, 1u, &bp, &g_hk_owner, 1u, &ck, 0, 0) != FX_OK || g_prov_calls != 1u) return 329u;
    if (io.resource(0, 1u, &bn, &g_hk_owner, 1u, &ck, 0, 0) != FX_OK || g_nat_res_calls != 1u) return 330u;

    /* call_frame: non-SIMD, SIMD allowed (CPACR bit 20 set), SIMD denied (CPACR == 0) */
    FxNativeCallFrame cf;
    memset(&cf, 0, sizeof(cf));
    if (io.call_frame(0, &bf, &cf) != FX_OK || g_aapcs_calls != 1u) return 331u;
    cf.flags = FX_NATIVE_CALL_SIMD;
    g_cpacr_val = 0u;
    if (io.call_frame(0, &bf, &cf) != FX_CAPABILITY) return 332u;
    g_cpacr_val = (UINT64_C(3) << 20);
    if (io.call_frame(0, &bf, &cf) != FX_OK || g_aapcs_calls != 2u) return 333u;

    /* fx_platform_capacity_init: bad args + full success */
    static FxCapacityRegistry cap_r;
    static FxNativeCapacityDomains cap_d;
    static FxNativeUiSpace ui_sp;
    memset(&cap_r, 0, sizeof(cap_r));
    memset(&cap_d, 0, sizeof(cap_d));
    memset(&ui_sp, 0, sizeof(ui_sp));
    if (fx_platform_capacity_init(&cap_r, &cap_d, (FxIndexMemory){0}, (FxAllocationObserver){0}, &ui_sp) != FX_ARGUMENT)
        return 334u;
    ui_sp.domain = &g_uid;
    ui_sp.first = 0x7100u; ui_sp.limit = 0x7200u; ui_sp.extra_text_base = 3000u;
    if (fx_platform_capacity_init(&cap_r, &cap_d, (FxIndexMemory){0}, (FxAllocationObserver){0}, &ui_sp) != FX_OK)
        return 335u;
    return 0u;
}

static uint32_t test_hook_pages(void) {
    memset(&g_map_reg, 0, sizeof(g_map_reg));
    memset(&g_hk_mmu, 0, sizeof(g_hk_mmu));
    g_hk_mmu.root = 0x52010000u;
    g_hk_mmu.pool = 0x52020000u;
    g_hk_mmu.pages = 16u;
    g_hk_mmu.physical_root = 0x52010000u;
    g_hk_mmu.physical_pool = 0x52020000u;
    memset(g_hk_binds, 0, sizeof(g_hk_binds));
    g_hk_binds[0] = (FxNamedBinding){"rtos.mmu.context", FX_BIND_TABLE, 0u, 1u, 0u, FX_SDK_NATIVE, sizeof(FxNativeMmuContext), (uintptr_t)&g_hk_mmu, {0}};
    g_hk_binds[1] = (FxNamedBinding){"rtos.mmu.context.protect", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)hk_protect, {0}};
    g_hk_binds[2] = (FxNamedBinding){"rtos.mmu.context.attributes", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)hk_attributes, {0}};
    g_hk_binds[3] = (FxNamedBinding){"rtos.mmu.context.translate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)hk_translate, {0}};
    g_hk_binds[4] = (FxNamedBinding){"rtos.mmu.invalidate-all", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)hk_invalidate, {0}};
    g_hk_binds[5] = (FxNamedBinding){"rtos.spinlock.try-lock", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)hk_spin_try, {0}};
    g_hk_binds[6] = (FxNamedBinding){"rtos.spinlock.unlock", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, FX_SDK_NATIVE, 0u, (uintptr_t)hk_spin_unlock, {0}};
    memset(&g_hk_plat, 0, sizeof(g_hk_plat));
    g_hk_plat.abi = FX_PLATFORM_ABI;
    g_hk_plat.bindings = g_hk_binds;
    g_hk_plat.count = 5u; /* first without spinlock so hook_commit_alloc() runs! */
    g_hk_plat.io.cache = hk_cache_cb;
    memset(&g_hk_owner, 0, sizeof(g_hk_owner));
    g_hk_owner.platform = &g_hk_plat;

    uint32_t ret = 0u;
    FxHookCell cells[2];
    memset(cells, 0, sizeof(cells));

    /* 1. Without spinlock: hook_commit_alloc commits added bit (hits L14-18, L74-75, L118-119) */
    g_hk_attr = 4u; g_hk_bump_alloc = 1; g_hk_prot_calls = 0u;
    if (fx_native_hook_page(&g_hk_owner, g_hk_code_page, cells, &ret) != FX_OK) return 401u;
    if ((g_hk_mmu.allocated[0] & 0x04u) == 0u) return 402u;

    /* 2. Already RX (old & 1u) -> FX_STATE (hits L50-51) */
    g_hk_attr = 5u;
    if (fx_native_hook_page(&g_hk_owner, g_hk_code_page, cells, &ret) != FX_STATE) return 403u;

    /* 3. Phase-1 protect fail -> rollback path (hits L64-65, L82, L126-146) */
    g_hk_attr = 4u; g_hk_prot_calls = 0u; g_hk_prot_fail_at = 1;
    if (fx_native_hook_page(&g_hk_owner, g_hk_code_page, cells, &ret) != FX_IO) return 404u;
    g_hk_prot_fail_at = 0;

    /* 4. With spinlock + live_roots mutation -> FX_STALE + rollback + unlock fail */
    g_hk_plat.count = 7u;
    g_hk_attr = 4u; g_hk_mutate_roots = 1; g_hk_spin_unlock_rc = 0;
    if (fx_native_hook_page(&g_hk_owner, g_hk_code_page, cells, &ret) != FX_STALE) return 405u;
    g_hk_mmu.private_roots = 0u; g_hk_mmu.roots[0] = 0u;

    /* 5. With spinlock + unlock failure on phase-1 (hits L73) & rollback unlock failure (hits L141) */
    g_hk_attr = 4u; g_hk_spin_unlock_rc = -1;
    if (fx_native_hook_page(&g_hk_owner, g_hk_code_page, cells, &ret) != FX_IO || ret != 1u) return 406u;
    g_hk_spin_unlock_rc = 0;

    /* 6. Unaligned code & busy registry lock & missing registry */
    if (fx_native_hook_page(&g_hk_owner, g_hk_code_page + 4u, cells, &ret) != FX_ARGUMENT) return 407u;
    atomic_store(&g_map_reg.lock, 1u);
    if (fx_native_hook_page(&g_hk_owner, g_hk_code_page, cells, &ret) != FX_BUSY) return 408u;
    atomic_store(&g_map_reg.lock, 0u);
    g_map_reg_ptr = 0;
    if (fx_native_hook_page(&g_hk_owner, g_hk_code_page, cells, &ret) != FX_CAPABILITY) return 409u;
    g_map_reg_ptr = &g_map_reg;
    return 0u;
}

uint32_t run_core_a64_closure(void) {
    uint32_t r = test_ui_dispatch();
    if (r) return r;
    r = test_rtos_monitor();
    if (r) return r;
    r = test_platform_native();
    if (r) return r;
    return test_hook_pages();
}
'''
        drv_p = self.td / 'core_a64_drv.c'
        drv_p.write_text(drv_c, encoding='utf-8', newline='\n')
        srcs = [
            drv_p,
            ROOT / 'src/native_ui_dispatch.c',
            ROOT / 'src/native_rtos_monitor.c',
            ROOT / 'src/platform_native.c',
            ROOT / 'src/native_hook_pages.c',
            ROOT / 'src/memory.c',
        ]
        objs = []
        for idx, s in enumerate(srcs):
            obj = self.td / f'c_{idx}.o'
            r = subprocess.run(
                [clang, '--target=aarch64-none-elf', '-std=c11', '-O1', '-g',
                 '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                 '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                 '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1', '-DFX_NATIVE_SCENE=1',
                 '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1', '-DFX_CARD_PORT_INPUTS=1',
                 '-Wall', '-Wextra', '-Werror', '-Wno-misleading-indentation',
                 '-I', str(inc_dir), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 '-c', str(s), '-o', str(obj)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(r.returncode, 0, f'clang failed for {s}:\n{r.stderr}')
            objs.append(obj)

        elf_p = self.td / 'core_a64.elf'
        bin_p = self.td / 'core_a64.bin'
        r_ld = subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(self.td / 'core_a64.ld'),
             '-e', 'run_core_a64_closure', *(str(o) for o in objs), '-o', str(elf_p)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r_ld.returncode, 0, r_ld.stderr)
        r_oc = subprocess.run([objcopy, '-O', 'binary', str(elf_p), str(bin_p)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(r_oc.returncode, 0, r_oc.stderr)
        syms = _parse_nm_symbols(nm, elf_p)
        img = bin_p.read_bytes()

        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_map(scratch_base, scratch_sz)
        uc.mem_write(code_base, img)
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)

        par_val = [0]
        at_fault_sym = syms['g_at_fault_va']
        cpacr_sym = syms['g_cpacr_val']
        tpidr_sym = syms['g_tpidr_val']
        at_bases = (0xD5087800, 0xD5087820, 0xD5087840, 0xD5087860)
        cache_bases = (0xD50B7A20, 0xD5087620, 0xD50B7E20, 0xD50B7B20, 0xD50B7520)  # dc cvac/ivac/civac/cvau, ic ivau
        mrs_const = {
            0xD5384240: 4,              # CurrentEL
            0xD53800A0: 0,              # MPIDR_EL1
            0xD53B4220: 0,              # DAIF
            0xD5384200: 1,              # SPSel
            0xD53BE000: 24_000_000,     # CNTFRQ_EL0
            0xD53BE020: 240_000_000,    # CNTPCT_EL0
            0xD5382000: 0x52010000,     # TTBR0_EL1
            0xD5382020: 0,              # TTBR1_EL1
            0xD5381000: 1,              # SCTLR_EL1
            0xD538A200: 0xFF,           # MAIR_EL1
            0xD5382040: 25,             # TCR_EL1
            0xD538C000: 0x50000000,     # VBAR_EL1
            0xD53BD060: 0,              # TPIDRRO_EL0
            0xD53B0020: (4 << 16) | 4,  # CTR_EL0 = 64B D/I
        }

        for off in range(0, len(img) - 4, 4):
            insn = struct.unpack_from('<I', img, off)[0]
            base = insn & 0xFFFFFFE0
            rt = insn & 0x1F
            pc = code_base + off
            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
            if base in at_bases:
                def _on_at(u, addr, sz, ud, _rid=rid):
                    va = u.reg_read(_rid) if _rid is not None else 0
                    fva = struct.unpack('<Q', u.mem_read(at_fault_sym, 8))[0]
                    if fva and (va & ~0xFFF) == fva:
                        par_val[0] = 1
                    else:
                        par_val[0] = (0xFF << 56) | (va & 0x0000FFFFFFFFF000)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_at, begin=pc, end=pc)
            elif base in cache_bases or base in (0xD5087100, 0xD5087500, 0xD5187400):
                def _skip_cache(u, addr, sz, ud):
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _skip_cache, begin=pc, end=pc)
            elif base == 0xD5387400 and rid is not None:  # MRS PAR_EL1
                def _on_par(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, par_val[0])
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_par, begin=pc, end=pc)
            elif base == 0xD5381040 and rid is not None:  # MRS CPACR_EL1
                def _on_cpacr(u, addr, sz, ud, _rid=rid):
                    v = struct.unpack('<Q', u.mem_read(cpacr_sym, 8))[0]
                    u.reg_write(_rid, v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_cpacr, begin=pc, end=pc)
            elif base == 0xD538D080 and rid is not None:  # MRS TPIDR_EL1
                def _on_tpidr(u, addr, sz, ud, _rid=rid):
                    v = struct.unpack('<Q', u.mem_read(tpidr_sym, 8))[0]
                    u.reg_write(_rid, v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_tpidr, begin=pc, end=pc)
            elif base in mrs_const and rid is not None:
                val = mrs_const[base]
                def _on_mrs(u, addr, sz, ud, _rid=rid, _v=val):
                    u.reg_write(_rid, _v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_mrs, begin=pc, end=pc)
            elif (insn & 0xFFFFF0FF) == 0xD50340DF or base == 0xD51B4220:  # MSR DAIFSet / MSR DAIF
                def _skip_daif(u, addr, sz, ud):
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _skip_daif, begin=pc, end=pc)

        uc.emu_start(syms['run_core_a64_closure'], halt_addr, timeout=5_000_000)
        rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
        self.assertEqual(rc, 0, f'run_core_a64_closure failed at step {rc}')

    def test_02_frozen_boot_el1_3files_unicorn_closure(self) -> None:
        """Executes REAL compiled AArch64 card_boot_native.c, card_boot_entry.c, and
        card_port_install.c in Unicorn EL1 with realistic MMU/alias/AT/PIE/barrier simulation."""
        clang, lld, objcopy, nm, uc_mod, a64 = _require_a64_unicorn(self)

        inc_dir = self.td / 'inc_frozen'
        inc_dir.mkdir()
        stub_base = 0x50180000
        # 18 fixed-offset 32-byte-aligned stub jump slots in .stubs
        def _stub(idx: int) -> int:
            return stub_base + idx * 32

        (inc_dir / 'card_boot_profile.h').write_text(
            '#ifndef FX_TEST_CARD_BOOT_PROFILE_H\n'
            '#define FX_TEST_CARD_BOOT_PROFILE_H\n'
            '#include <stdint.h>\n'
            "#define FX_BOOT_DRIVE 'A'\n"
            '#define FX_BOOT_MAX_DRIVE_INDEX 7u\n'
            '#define FX_BOOT_TARGET "ZRC110"\n'
            '#define FX_BOOT_PAYLOAD_PATH "A:\\\\FENESTRA\\\\BOOT.BIN"\n'
            f'#define FX_BOOT_DRIVE_INDEX {_stub(0):#x}u\n'
            f'#define FX_BOOT_DRIVE_STATUS {_stub(1):#x}u\n'
            f'#define FX_BOOT_DELAY {_stub(2):#x}u\n'
            f'#define FX_BOOT_ALLOCATE {_stub(3):#x}u\n'
            f'#define FX_BOOT_FREE {_stub(4):#x}u\n'
            f'#define FX_BOOT_OPEN {_stub(5):#x}u\n'
            f'#define FX_BOOT_READ {_stub(6):#x}u\n'
            f'#define FX_BOOT_CLOSE {_stub(7):#x}u\n'
            f'#define FX_BOOT_INVALIDATE_ALL {_stub(8):#x}u\n'
            f'#define FX_BOOT_CTX_ATTRIBUTES {_stub(9):#x}u\n'
            f'#define FX_BOOT_CTX_MAP {_stub(10):#x}u\n'
            f'#define FX_BOOT_CTX_UNMAP {_stub(11):#x}u\n'
            f'#define FX_BOOT_CTX_PROTECT {_stub(12):#x}u\n'
            f'#define FX_BOOT_UNMAP {_stub(13):#x}u\n'
            f'#define FX_BOOT_MAP {_stub(14):#x}u\n'
            f'#define FX_BOOT_ATTRIBUTES {_stub(15):#x}u\n'
            f'#define FX_BOOT_TASK_CREATE {_stub(16):#x}u\n'
            f'#define FX_BOOT_TASK_RESUME {_stub(17):#x}u\n'
            '#define FX_BOOT_MMU_CONTEXT 0x52010000u\n'
            '#define FX_BOOT_DDR_MIN UINT64_C(0xa00000000)\n'
            '#define FX_BOOT_DDR_MAX UINT64_C(0xa40000000)\n'
            '#define FX_BOOT_CREATE_2ND 0x00010001u\n'
            '#define FX_BOOT_INIT_2ND 0x00010002u\n'
            '#define FX_BOOT_ALL_APP_READY 0x00010003u\n'
            '#define FX_BOOT_APP_READY_SYNC 0x00010004u\n'
            '#define FX_BOOT_APP_READY 0x00010005u\n'
            '#define FX_BOOT_POWER_ON 0x00010006u\n'
            '#define FX_BOOT_SHUTDOWN 0x00010008u\n'
            '#define FX_BOOT_CARD_INSERT 0x0001000eu\n'
            '#define FX_BOOT_CARD_MOUNT 0x00010010u\n'
            '#define FX_BOOT_CARD_MOUNT_ERR 0x00010011u\n'
            'static const uint8_t fx_boot_application_sha[32] = {1,2,3,4};\n'
            '#endif\n',
            encoding='utf-8',
            newline='\n',
        )

        code_base = 0x50000000
        code_sz = 0x00200000
        halt_addr = 0x501FF000
        stack_base = 0x51000000
        stack_sz = 0x00040000
        aux_base = 0x52000000
        aux_sz = 0x00100000
        arena_base = 0x401A0000
        arena_sz = 0x00060000  # covers payload [0x401a0000..0x401fd000) + control page 0x401ff000
        alias0_base = 0x70000000
        alias_sz = 0x00080000
        alias1_base = 0x72000000
        ddr_base = 0xA01000000
        ddr_sz = 0x00200000

        ld_script = f'''
SECTIONS {{
  . = {code_base:#x};
  .text : {{ *(.text .text.*) }}
  .rodata : {{ *(.rodata .rodata.*) }}
  .data : {{ *(.data .data.*) }}
  . = ALIGN(64);
  .bss : {{ *(.bss .bss.* COMMON) }}
  . = {stub_base:#x};
  .stubs : {{ KEEP(*(.stubs)) }}
}}
'''
        (self.td / 'frozen_a64.ld').write_text(ld_script, encoding='utf-8', newline='\n')

        drv_c = r'''
#include <stdint.h>
#include <stddef.h>
#include <stdatomic.h>
#include "card_boot_profile.h"
#include "card_boot_native.h"
#include "fenestra_boot_control.h"
#include "fenestra_card_payload.h"
#include "fenestra_memory.h"
#include "fenestra_mmu_context.h"
#include "fenestra_port_services.h"
#include "fenestra_core_runtime.h"

extern uint64_t fx_card_boot_dispatch(void *message, uint32_t synchronous);
extern FxResult fx_card_port_install(const FxCardPayloadBoot *boot);
extern uintptr_t fx_card_port_state_get(void);
extern uintptr_t fx_card_port_state_publish(uintptr_t candidate);
extern void fx_card_port_notify_shutdown(void);
extern void fx_card_port_cancel_shutdown(void);
extern int fx_card_port_boot_aborted(void);
extern int fx_card_port_card_mounted(void);
extern void fx_card_port_wait_boot(void);
extern FxResult fx_card_port_attach(void);

/* Simulated MMU page table (inspected directly by Python Unicorn AT S1E1R/W + alias write mirror) */
typedef struct {
    uint64_t va;
    uint64_t pa;
    uint64_t mirror_va;
    uint32_t attr;    /* bit 0 = RO (if set, EL1 write faults!), bit 1 = EXEC */
    uint32_t mapped;
} SimPte;

#define SIM_PTES 64u
SimPte g_sim_ptes[SIM_PTES];
volatile uint64_t g_sim_cntpct = 24000000u; /* 1000 ms at 24 MHz */
volatile uint64_t g_sim_cntfrq = 24000000u;
volatile uint32_t g_sim_cnt_step = 0u;

static int find_pte(uint64_t va) {
    va &= ~UINT64_C(4095);
    for (uint32_t i = 0u; i < SIM_PTES; ++i)
        if (g_sim_ptes[i].mapped && g_sim_ptes[i].va == va) return (int)i;
    return -1;
}
static void sim_set_pte(uint64_t va, uint64_t pa, uint32_t attr, uint64_t mirror_va) {
    va &= ~UINT64_C(4095);
    pa &= ~UINT64_C(4095);
    int idx = find_pte(va);
    if (idx < 0) {
        for (uint32_t i = 0u; i < SIM_PTES; ++i)
            if (!g_sim_ptes[i].mapped) { idx = (int)i; break; }
    }
    if (idx >= 0) {
        g_sim_ptes[idx] = (SimPte){va, pa, mirror_va, attr, 1u};
    }
}
static void sim_clear_pte(uint64_t va) {
    int idx = find_pte(va);
    if (idx >= 0) g_sim_ptes[idx].mapped = 0u;
}
static uint64_t find_mirror_for_pa(uint64_t pa, uint64_t exclude_va) {
    pa &= ~UINT64_C(4095);
    for (uint32_t i = 0u; i < SIM_PTES; ++i)
        if (g_sim_ptes[i].mapped && g_sim_ptes[i].pa == pa && g_sim_ptes[i].va != exclude_va)
            return g_sim_ptes[i].va;
    return 0u;
}

/* Stub behavioral controls */
static uint32_t g_drive_idx_ret = 0u, g_drive_st_ret = 0u;
static int32_t g_delay_rc = 0;
static uint32_t g_delay_calls = 0u, g_inv_calls = 0u, g_orig_disp_calls = 0u;
static int g_delay_advance_clock_ms = 0;
static int g_delay_bump_progress = 0;
static int g_delay_set_gate_on_call = 0;
static uint32_t g_delay_gate_val = 0u;
static int g_delay_fail_mount_on_call = 0;

static uint64_t g_ddr_cursor = UINT64_C(0xa01000000);
static int g_alloc_fail = 0, g_alloc_non_ddr = 0;
static uint32_t g_alloc_calls = 0u, g_free_calls = 0u;

static int g_ctx_attr_fail = 0, g_ctx_map_fail_at = 0, g_ctx_unmap_fail = 0, g_ctx_prot_fail_at = 0;
static int g_ctx_map_noop = 0;
static uint32_t g_ctx_map_calls = 0u, g_ctx_prot_calls = 0u, g_ctx_unmap_calls = 0u;
static int g_ctx_bump_alloc = 0;
static int g_ctx_noncontig_ddr = 0;

static const uint8_t *g_file_data = 0;
static uint32_t g_file_len = 0u, g_file_pos = 0u;
static int32_t g_open_rc = 1;
static uint32_t g_read_rc = 0u, g_close_rc = 0u;

static int32_t g_task_create_rc = 1, g_task_resume_rc = 0;
static void (*g_spawned_entry)(void *) = 0;
static int g_auto_run_worker = 0;

/* Payload entry trampoline invoked by worker() */
static uint32_t g_payload_entered = 0u;
static uint32_t g_payload_copy_test = 0u;
static FxResult g_payload_copy_rc = FX_OK;
static const FxCardPayloadBoot *g_last_boot = 0;

static void test_payload_entry(const FxCardPayloadBoot *boot) {
    ++g_payload_entered;
    g_last_boot = boot;
    if (g_payload_copy_test && boot && boot->copy) {
        static const uint8_t pat[16] = {0x5A,0xA5,1,2,3,4,5,6,7,8,9,10,11,12,13,14};
        /* Invalid args + valid copy at page offset 4096 (already DDR -> alias path!) */
        (void)boot->copy(1u, pat, 16u);
        (void)boot->copy(FX_CARD_PAYLOAD_CAPACITY, pat, 16u);
        g_payload_copy_rc = boot->copy(4096u, pat, sizeof(pat));
    }
}

uint64_t fx_card_boot_original(void *msg, uint32_t sync) {
    (void)msg; (void)sync;
    ++g_orig_disp_calls;
    return 0x42u;
}

uint32_t stub_drive_index(const char *spec) { (void)spec; return g_drive_idx_ret; }
uint32_t stub_drive_status(uint32_t d) { (void)d; return g_drive_st_ret; }
int32_t stub_delay(uint32_t ticks) {
    (void)ticks;
    ++g_delay_calls;
    if (g_delay_advance_clock_ms)
        g_sim_cntpct += (uint64_t)g_delay_advance_clock_ms * 24000u;
    if (g_delay_bump_progress && g_delay_calls == 1u) {
        _Atomic uint32_t *pr = (_Atomic uint32_t *)(uintptr_t)FX_BOOT_PROGRESS_ADDRESS;
        atomic_fetch_add(pr, 1u);
    }
    if (g_delay_set_gate_on_call && (int)g_delay_calls == g_delay_set_gate_on_call) {
        _Atomic uint32_t *gw = (_Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u);
        atomic_store(gw, g_delay_gate_val);
    }
    if (g_delay_fail_mount_on_call && (int)g_delay_calls == g_delay_fail_mount_on_call)
        g_drive_st_ret = 0x80009999u;
    return g_delay_rc;
}
void *stub_allocate(uint32_t bytes, uint32_t flags) {
    (void)flags;
    ++g_alloc_calls;
    if (g_alloc_fail) return 0;
    if (g_alloc_non_ddr) return (void *)(uintptr_t)0x52050000u;
    uint64_t sz = ((uint64_t)bytes + 4095u) & ~UINT64_C(4095);
    if (g_ddr_cursor + sz > UINT64_C(0xa011e0000)) g_ddr_cursor = UINT64_C(0xa01000000);
    uint64_t p = g_ddr_cursor;
    g_ddr_cursor += sz;
    if (g_ctx_noncontig_ddr && sz >= 8192u) {
        /* Map page 0 and page 1 at non-contiguous DDR PAs so migrate_span runs 2 coalesce loops */
        sim_set_pte(p, p, 4u, 0u);
        sim_set_pte(p + 4096u, p + 0x10000u, 4u, 0u);
    }
    return (void *)(uintptr_t)p;
}
void stub_free(void *ptr) { (void)ptr; ++g_free_calls; }
int32_t stub_open(const char *path, uint32_t f, uint32_t a) {
    (void)path; (void)f; (void)a;
    g_file_pos = 0u;
    return g_open_rc;
}
uint32_t stub_read(int32_t fd, void *buf, uint32_t len, uint32_t *got) {
    (void)fd;
    if (g_read_rc) { *got = 0u; return g_read_rc; }
    uint32_t rem = g_file_pos < g_file_len ? g_file_len - g_file_pos : 0u;
    uint32_t n = len < rem ? len : rem;
    if (n && g_file_data) memcpy(buf, g_file_data + g_file_pos, n);
    g_file_pos += n;
    *got = n;
    return 0u;
}
uint32_t stub_close(int32_t fd) { (void)fd; return g_close_rc; }
void stub_invalidate(void) { ++g_inv_calls; }

int32_t stub_ctx_attributes(void *v, uint64_t va, uint32_t *out, int32_t lv) {
    (void)v; (void)lv;
    if (g_ctx_attr_fail) return -1;
    int idx = find_pte(va);
    *out = (idx >= 0) ? g_sim_ptes[idx].attr : 0x24u;
    return 0;
}
int32_t stub_ctx_map(void *v, uint64_t va, uint64_t len, uint64_t pa, uint32_t mode, uint32_t dev, int32_t lv) {
    FxNativeMmuContext *mv = (FxNativeMmuContext *)v;
    (void)dev; (void)lv;
    ++g_ctx_map_calls;
    if (g_ctx_bump_alloc) mv->allocated[0] |= 0x08u;
    if (g_ctx_map_fail_at && (int)g_ctx_map_calls == g_ctx_map_fail_at) return -1;
    if (g_ctx_map_noop) return 0;
    for (uint64_t off = 0u; off < len; off += 4096u) {
        uint64_t mva = find_mirror_for_pa(pa + off, va + off);
        sim_set_pte(va + off, pa + off, mode, mva);
        if (mva && va >= UINT64_C(0x70000000) && va < UINT64_C(0x74000000)) {
            memcpy((void *)(uintptr_t)(va + off), (const void *)(uintptr_t)mva, 4096u);
        } else if (pa >= UINT64_C(0xa01000000) && pa < UINT64_C(0xa01200000) &&
                   va != pa && va < UINT64_C(0x70000000)) {
            memcpy((void *)(uintptr_t)(va + off), (const void *)(uintptr_t)(pa + off), 4096u);
        }
    }
    return 0;
}
int32_t stub_ctx_unmap(void *v, uint64_t va, uint64_t len, uint32_t fl, int32_t lv) {
    (void)v; (void)fl; (void)lv;
    ++g_ctx_unmap_calls;
    if (g_ctx_unmap_fail) return -1;
    for (uint64_t off = 0u; off < len; off += 4096u) sim_clear_pte(va + off);
    return 0;
}
int32_t stub_ctx_protect(void *v, uint64_t va, uint64_t len, uint32_t mode, uint32_t fl, int32_t lv) {
    (void)v; (void)fl; (void)lv;
    ++g_ctx_prot_calls;
    if (g_ctx_prot_fail_at && (int)g_ctx_prot_calls == g_ctx_prot_fail_at) return -1;
    for (uint64_t off = 0u; off < len; off += 4096u) {
        int idx = find_pte(va + off);
        if (idx >= 0) g_sim_ptes[idx].attr = mode;
    }
    return 0;
}
int32_t stub_legacy_unmap(uintptr_t va, uint64_t len) { return stub_ctx_unmap((void *)(uintptr_t)FX_BOOT_MMU_CONTEXT, va, len, 1u, -1); }
int32_t stub_legacy_map(uintptr_t va, uint64_t len, uint64_t pa, uint32_t attr) { return stub_ctx_map((void *)(uintptr_t)FX_BOOT_MMU_CONTEXT, va, len, pa, attr, 0u, -1); }
int32_t stub_legacy_attr(uintptr_t va, uint32_t *out) { return stub_ctx_attributes((void *)(uintptr_t)FX_BOOT_MMU_CONTEXT, va, out, -1); }
int32_t stub_task_create(const void *cfg) {
    const uint64_t *w = (const uint64_t *)cfg;
    g_spawned_entry = (void (*)(void *))(uintptr_t)w[2];
    return g_task_create_rc;
}
int32_t stub_task_resume(int32_t id) {
    (void)id;
    if (g_task_resume_rc) return g_task_resume_rc;
    if (g_auto_run_worker && g_spawned_entry) {
        void (*fn)(void *) = g_spawned_entry;
        g_spawned_entry = 0;
        fn(0);
    }
    return 0;
}

__asm__(
    ".section .stubs, \"ax\"\n"
    ".balign 32\n b stub_drive_index\n"
    ".balign 32\n b stub_drive_status\n"
    ".balign 32\n b stub_delay\n"
    ".balign 32\n b stub_allocate\n"
    ".balign 32\n b stub_free\n"
    ".balign 32\n b stub_open\n"
    ".balign 32\n b stub_read\n"
    ".balign 32\n b stub_close\n"
    ".balign 32\n b stub_invalidate\n"
    ".balign 32\n b stub_ctx_attributes\n"
    ".balign 32\n b stub_ctx_map\n"
    ".balign 32\n b stub_ctx_unmap\n"
    ".balign 32\n b stub_ctx_protect\n"
    ".balign 32\n b stub_legacy_unmap\n"
    ".balign 32\n b stub_legacy_map\n"
    ".balign 32\n b stub_legacy_attr\n"
    ".balign 32\n b stub_task_create\n"
    ".balign 32\n b stub_task_resume\n"
    ".previous\n"
);

/* ---- Mocks for card_port_install.c ---- */
static _Atomic uint32_t g_inst_phase;
_Atomic uint32_t fx_card_port_phase;
static FxPortRoute g_inst_routes[2];
static FxPortInstallSpec g_inst_spec;
static FxPortServicesV4 g_inst_svc;
static int g_inst_has_spec = 1;
static FxResult g_attach_hook_rc = FX_OK;
static FxResult g_xip_swap_rc = FX_OK;
static uint32_t g_xip_swap_calls = 0u;
const FxPortServicesV4 *fx_core_services(void) { return g_inst_has_spec ? &g_inst_svc : 0; }
FxResult fx_port_card_port_attach(void) { return g_attach_hook_rc; }
FxResult fxi_card_port_xip_swap_mmu_page_spec(const FxPortInstallSpec *spec, uintptr_t page) {
    (void)spec; (void)page; ++g_xip_swap_calls; return g_xip_swap_rc;
}

static uint8_t g_fnb3_flat[4096 + 64];
static uint8_t g_fnb3_pie[8192 + 128];

static uint32_t build_fnb3_flat(uint32_t img_bytes, uint32_t entry_off, uint32_t flags) {
    memset(g_fnb3_flat, 0, sizeof(g_fnb3_flat));
    FxCardPayloadHeader hdr = {FX_CARD_PAYLOAD_MAGIC, 24u, img_bytes, entry_off, flags, 0u};
    memcpy(g_fnb3_flat, &hdr, sizeof(hdr));
    uint32_t ret_insn = 0xd65f03c0u;
    if (entry_off + 4u <= img_bytes) memcpy(g_fnb3_flat + 24u + entry_off, &ret_insn, 4u);
    uint32_t total = 24u + img_bytes;
    uint32_t crc = fx_card_payload_file_crc32(g_fnb3_flat, total);
    memcpy(g_fnb3_flat + 20u, &crc, 4u);
    return total;
}

static uint32_t build_fnb3_pie(int bad_reloc) {
    memset(g_fnb3_pie, 0, sizeof(g_fnb3_pie));
    uint32_t hbytes = 48u, flags = FX_CARD_PAYLOAD_FLAG_PIE;
    uint32_t rx = 4096u, rw_file = 64u, rw_mem = 4096u;
    uint32_t reloc_off = rx + rw_file, reloc_cnt = 1u;
    uint32_t img_bytes = reloc_off + reloc_cnt * 4u;
    FxCardPayloadHeader hdr = {FX_CARD_PAYLOAD_MAGIC, hbytes, img_bytes, 0u, flags, 0u};
    memcpy(g_fnb3_pie, &hdr, sizeof(hdr));
    FxCardPieHeader pie = {FX_CARD_PIE_MAGIC, rx, rw_file, rw_mem, reloc_off, reloc_cnt};
    memcpy(g_fnb3_pie + 24u, &pie, sizeof(pie));
    /* Entry code: ret (0xd65f03c0) */
    uint32_t ret_insn = 0xd65f03c0u;
    memcpy(g_fnb3_pie + hbytes, &ret_insn, 4u);
    /* One LE32 reloc offset inside rw_file (rx+8) or OOB (rx+rw_file) */
    uint32_t r_off = bad_reloc ? (rx + rw_file) : (rx + 8u);
    memcpy(g_fnb3_pie + hbytes + reloc_off, &r_off, 4u);
    uint32_t total = hbytes + img_bytes;
    uint32_t crc = fx_card_payload_file_crc32(g_fnb3_pie, total);
    memcpy(g_fnb3_pie + 20u, &crc, 4u);
    return total;
}

static void ctrl_write_u32(uint32_t off, uint32_t val) {
    atomic_store((_Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + off), val);
    uintptr_t al = fx_card_boot_active_alias();
    if (al && fx_card_boot_alias_live(FX_BOOT_CONTROL_ADDRESS, al))
        atomic_store((_Atomic uint32_t *)(uintptr_t)(al + off), val);
}

static void reset_mmu_and_ctrl(void) {
    memset(g_sim_ptes, 0, sizeof(g_sim_ptes));
    memset((void *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS, 0, 4096u);
    memset((void *)(uintptr_t)FX_BOOT_ALIAS_ADDRESS, 0, 4096u);
    memset((void *)(uintptr_t)(FX_BOOT_ALIAS_ADDRESS + 0x02000000u), 0, 4096u);
    FxNativeMmuContext *mc = (FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    memset(mc, 0, sizeof(*mc));
    mc->root = 0x52020000u;
    mc->pool = 0x52030000u;
    mc->pages = 16u;
    mc->physical_root = 0x52020000u;
    mc->physical_pool = 0x52030000u;
    g_drive_idx_ret = 0u; g_drive_st_ret = 0u;
    g_delay_rc = 0; g_delay_calls = 0u; g_delay_advance_clock_ms = 0;
    g_delay_bump_progress = 0; g_delay_set_gate_on_call = 0; g_delay_fail_mount_on_call = 0;
    g_alloc_fail = 0; g_alloc_non_ddr = 0;
    g_ctx_attr_fail = 0; g_ctx_map_fail_at = 0; g_ctx_unmap_fail = 0; g_ctx_prot_fail_at = 0;
    g_ctx_map_noop = 0; g_ctx_map_calls = 0u; g_ctx_prot_calls = 0u; g_ctx_unmap_calls = 0u;
    g_ctx_bump_alloc = 0; g_ctx_noncontig_ddr = 0;
    g_open_rc = 1; g_read_rc = 0u; g_close_rc = 0u;
    g_task_create_rc = 1; g_task_resume_rc = 0; g_auto_run_worker = 0; g_spawned_entry = 0;
    g_sim_cntfrq = 24000000u; g_sim_cntpct = 24000000u; g_sim_cnt_step = 0u;
}

static uint32_t test_card_boot_native_paths(void) {
    reset_mmu_and_ctrl();
    /* 1. Mount state: READY, PENDING 0/1/2, invalid drive idx > 7 & bit 31, FAILED */
    g_drive_idx_ret = 0u; g_drive_st_ret = 0u;
    if (fx_card_boot_mount_state(0) != FX_CARD_MOUNT_READY) return 101u;
    g_drive_st_ret = 0x80001002u; if (fx_card_boot_mount_state(0) != FX_CARD_MOUNT_PENDING) return 102u;
    g_drive_st_ret = 0x80001003u; if (fx_card_boot_mount_state(0) != FX_CARD_MOUNT_PENDING) return 103u;
    g_drive_st_ret = 0x80001005u; if (fx_card_boot_mount_state(0) != FX_CARD_MOUNT_PENDING) return 104u;
    g_drive_st_ret = 0x80009999u; if (fx_card_boot_mount_state(0) != FX_CARD_MOUNT_FAILED) return 105u;
    g_drive_idx_ret = 8u; if (fx_card_boot_mount_state(0) != FX_CARD_MOUNT_PENDING) return 106u;
    g_drive_idx_ret = 0x80000001u; if (fx_card_boot_mount_state(0) != FX_CARD_MOUNT_PENDING) return 107u;
    g_drive_idx_ret = 0u; g_drive_st_ret = 0u;

    /* 2. Clock (0, normal, overflow), wait_ms (OK/IO), open/read/close */
    g_sim_cntfrq = 0u; if (fx_card_boot_clock_ms(0) != 0u) return 108u;
    g_sim_cntfrq = 24000000u; g_sim_cntpct = 48000000u;
    if (fx_card_boot_clock_ms(0) != 2000u) return 109u;
    g_delay_rc = 0; if (fx_card_boot_wait_ms(0, 5u) != FX_OK) return 110u;
    g_delay_rc = -1; if (fx_card_boot_wait_ms(0, 5u) != FX_IO) return 111u;
    g_delay_rc = 0;
    if (fx_card_boot_open(0, "A:\\X", 99u) != -1) return 112u;
    if (fx_card_boot_open(0, 0, FX_TEXT_READ) != -1) return 113u;
    if (fx_card_boot_open(0, "B:\\X", FX_TEXT_READ) != -1) return 114u;
    if (fx_card_boot_open(0, "A:\\X", FX_TEXT_READ) != 1) return 115u;
    uint8_t rb[4]; uint32_t rg = 0u;
    (void)fx_card_boot_read_native(0, 1, rb, 4u, &rg);
    (void)fx_card_boot_close(0, 1);

    /* 3. ensure_ddr / ensure_ddr_data / ensure_ddr_copy / migrate_span all error & rollback paths */
    if (fx_card_boot_ensure_ddr(0x401a0001u, 4096u, 0u) != FX_ARGUMENT) return 116u;
    if (fx_card_boot_ensure_ddr_data(0x401a0000u, 4096u, 0u, 0, 16u) != FX_ARGUMENT) return 117u;
    /* Guarded primitive overlap on ensure_ddr_copy */
    if (fx_card_boot_ensure_ddr_copy(FX_BOOT_UNMAP & ~4095u, 4096u, 1u) != FX_CAPABILITY) return 118u;
    /* mmu_attr_query failure */
    g_ctx_attr_fail = 1;
    if (fx_card_boot_ensure_ddr(0x401a0000u, 4096u, 0u) != FX_CAPABILITY) return 119u;
    g_ctx_attr_fail = 0;
    /* OOM */
    g_alloc_fail = 1;
    if (fx_card_boot_ensure_ddr(0x401a0000u, 4096u, 0u) != FX_BUDGET) return 120u;
    g_alloc_fail = 0;
    /* Non-DDR allocation rejected */
    g_alloc_non_ddr = 1;
    if (fx_card_boot_ensure_ddr(0x401a0000u, 4096u, 0u) != FX_CAPABILITY) return 121u;
    g_alloc_non_ddr = 0;
    /* Multi-page non-contiguous DDR with map failure on 2nd run -> prefix unmap + XIP restore rollback! */
    g_ctx_noncontig_ddr = 1; g_ctx_map_calls = 0u; g_ctx_map_fail_at = 2;
    if (fx_card_boot_ensure_ddr(0x401a2000u, 8192u, 1u) != FX_IO) return 122u;
    g_ctx_noncontig_ddr = 0; g_ctx_map_fail_at = 0;
    /* Unmap failure */
    g_ctx_unmap_fail = 1;
    if (fx_card_boot_ensure_ddr(0x401a2000u, 4096u, 0u) != FX_IO) return 123u;
    g_ctx_unmap_fail = 0;
    /* Clean XIP->DDR data migrate + already-DDR returns FX_BUSY + mixed span returns FX_BUSY & ensure_ddr_copy migrates remaining */
    static const uint8_t dpat[8] = {1,2,3,4,5,6,7,8};
    g_ctx_bump_alloc = 1;
    if (fx_card_boot_ensure_ddr_data(0x401a0000u, 4096u, 1u, dpat, sizeof(dpat)) != FX_OK) return 124u;
    if (fx_card_boot_ensure_ddr_data(0x401a0000u, 4096u, 1u, dpat, sizeof(dpat)) != FX_BUSY) return 125u;
    if (fx_card_boot_ensure_ddr_data(0x401a0000u, 8192u, 1u, dpat, sizeof(dpat)) != FX_BUSY) return 126u;
    if (fx_card_boot_ensure_ddr_copy(0x401a0000u, 8192u, 1u) != FX_OK) return 127u;
    if (fx_card_boot_ensure_ddr(0x401a0000u, 4096u, 0u) != FX_OK) return 128u;
    g_ctx_bump_alloc = 0;

    /* 4. Alias selection, map_alias, ensure_alias, unmap_alias, alias_live */
    if (fx_card_boot_alias_live(0x401ff001u, 0x70000000u) != 0) return 129u;
    if (fx_card_boot_map_alias_raw(0x401ff001u, 0x70000000u) != FX_ARGUMENT) return 130u;
    if (fx_card_boot_ensure_alias(0x401ff001u, 0x70000000u) != FX_ARGUMENT) return 131u;
    /* Control page not DDR yet -> map_alias fails FX_CAPABILITY */
    if (fx_card_boot_map_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) != FX_CAPABILITY) return 132u;
    /* Migrate control page to DDR (RO: bit 0 set!) */
    if (fx_card_boot_ensure_ddr(FX_BOOT_CONTROL_ADDRESS, 4096u, 0u) != FX_OK) return 133u;
    /* Map alias when alias slot 0 already occupied -> select_alias picks slot 1 (0x72000000) */
    sim_set_pte(FX_BOOT_ALIAS_ADDRESS, UINT64_C(0xa01100000), 4u, 0u);
    if (fx_card_boot_map_alias_raw(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) != FX_BUSY) return 134u;
    uintptr_t sel = fx_card_boot_select_alias();
    if (sel != (uintptr_t)FX_BOOT_ALIAS_ADDRESS + 0x02000000u) return 135u;
    /* Map alias with ctx_map_noop -> post-verify !is_aliased triggers unmap rollback -> FX_CAPABILITY */
    g_ctx_map_noop = 1;
    if (fx_card_boot_map_alias(FX_BOOT_CONTROL_ADDRESS, sel) != FX_CAPABILITY) return 136u;
    g_ctx_map_noop = 0;
    /* Clean ensure_alias + already-aliased fast path + select_alias hits is_aliased + unmap_alias */
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, sel) != FX_OK) return 137u;
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, sel) != FX_OK) return 138u;
    if (fx_card_boot_alias_live(FX_BOOT_CONTROL_ADDRESS, sel) != 1) return 139u;
    sim_clear_pte(FX_BOOT_ALIAS_ADDRESS);
    /* Write stored alias slot so stored_alias() & active_alias() & select_alias() return it */
    atomic_store((_Atomic uint64_t *)(sel + 40u), (uint64_t)sel);
    if (fx_card_boot_active_alias() != sel || fx_card_boot_select_alias() != sel) return 140u;
    if (fx_card_boot_unmap_alias(sel) != FX_OK) return 141u;

    /* 5. protect_rx + multi-root private_roots + norm_protect_mode (0x24 & 0x28) + root-1 rollback */
    if (fx_card_boot_protect_rx(0u, 4096u, 0u) != FX_ARGUMENT) return 142u;
    if (fx_card_boot_protect_rx(0x401a8000u, 4096u, 0u) != FX_CAPABILITY) return 143u;
    uintptr_t pbase = (uintptr_t)stub_allocate(8192u, 0u);
    sim_set_pte(pbase, pbase, 0x28u, 0u);
    sim_set_pte(pbase + 4096u, pbase + 4096u, 0x24u, 0u);
    FxNativeMmuContext *mc = (FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    mc->private_roots = 1u;
    mc->roots[0] = mc->root; /* duplicate */
    mc->roots[1] = 0x52040000u;
    mc->roots[2] = 0x52041001u; /* misaligned -> mmu_op returns -1 */
    if (fx_card_boot_protect_rx(pbase, 4096u, 4096u) != FX_CAPABILITY) return 144u;
    mc->roots[2] = 0u;
    /* Fail protect on 2nd root -> rollback root 0 */
    g_ctx_prot_calls = 0u; g_ctx_prot_fail_at = 2;
    if (fx_card_boot_protect_rx(pbase, 4096u, 4096u) != FX_IO) return 145u;
    g_ctx_prot_fail_at = 0;
    /* Clean multi-root protect_rx (rx + rw) */
    if (fx_card_boot_protect_rx(pbase, 4096u, 4096u) != FX_OK) return 146u;
    /* Multi-root unmap with err */
    g_ctx_unmap_fail = 1;
    (void)fx_card_boot_unmap_alias_raw(sel);
    g_ctx_unmap_fail = 0;
    mc->private_roots = 0u;
    return 0u;
}

static uint32_t test_card_boot_entry_paths(void) {
    uint8_t msg[64];
    memset(msg, 0, sizeof(msg));

    /* 1. NULL message -> passthrough original */
    if (fx_card_boot_dispatch(0, 0u) != 0x42u) return 201u;

    /* 2. POWER_ON latches timestamp, then CARD_INSERT slot 0 transitions to SKIPPED */
    reset_mmu_and_ctrl();
    *(uint32_t *)(msg + 32u) = FX_BOOT_POWER_ON;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint64_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 48u)) == 0u) return 202u;
    *(uint32_t *)(msg + 32u) = FX_BOOT_CARD_INSERT;
    *(uint32_t *)(msg + 40u) = 0u;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS) != 2u) return 203u; /* SKIPPED */

    /* 3. Cold PIE DDR boot via FX_BOOT_APP_READY (auto-running worker -> READY == 4) */
    reset_mmu_and_ctrl();
    g_file_len = build_fnb3_pie(0);
    g_file_data = g_fnb3_pie;
    g_auto_run_worker = 1;
    *(uint32_t *)(msg + 32u) = FX_BOOT_APP_READY;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS) != 4u) {
        uint32_t ph = atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS);
        uint32_t st = atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_STAGE_ADDRESS);
        uint32_t rs = atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_RESULT_ADDRESS);
        return 0x20400000u | ((ph & 0xFu) << 16) | ((st & 0xFFu) << 8) | (rs & 0xFFu);
    }

    /* 4. PIE failure paths: bad reloc, OOM, protect_rx failure */
    reset_mmu_and_ctrl();
    g_file_len = build_fnb3_pie(1);
    g_file_data = g_fnb3_pie;
    g_auto_run_worker = 1;
    *(uint32_t *)(msg + 32u) = FX_BOOT_APP_READY;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS) != 2u) return 205u;

    reset_mmu_and_ctrl();
    g_file_len = build_fnb3_pie(0);
    g_file_data = g_fnb3_pie;
    g_auto_run_worker = 1;
    g_ctx_prot_fail_at = 1;
    *(uint32_t *)(msg + 32u) = FX_BOOT_APP_READY;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS) != 2u) return 206u;

    /* 5. Cold legacy flat FNB3 boot (copy_at fast XIP->DDR path + alias-write path via boot->copy) */
    reset_mmu_and_ctrl();
    g_file_len = build_fnb3_flat(256u, 0u, 0u);
    g_file_data = g_fnb3_flat;
    /* Patch flat entry insn to branch to test_payload_entry via ldr x16 + br x16 or direct call:
     * simplest: let entry be `ret` (already set) and verify stage() flat path reaches READY! */
    g_auto_run_worker = 1;
    *(uint32_t *)(msg + 32u) = FX_BOOT_CREATE_2ND; /* hits CTRL_OP_STEP4! */
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS) != 4u) return 207u;

    /* Second flat boot onto already-DDR arena -> copy_at exercises alias map/write/clean/unmap path! */
    ctrl_write_u32(0u, 0u);
    g_file_len = build_fnb3_flat(4096u, 0u, 0u);
    g_file_data = g_fnb3_flat;
    g_auto_run_worker = 1;
    *(uint32_t *)(msg + 32u) = FX_BOOT_APP_READY;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS) != 4u) return 208u;

    /* 6. spawn_worker failure paths: task_create < 1, task_resume != 0, alloc fail */
    reset_mmu_and_ctrl();
    g_task_create_rc = -1;
    *(uint32_t *)(msg + 32u) = FX_BOOT_APP_READY;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS) != 2u) return 209u;

    reset_mmu_and_ctrl();
    g_task_resume_rc = -1;
    *(uint32_t *)(msg + 32u) = FX_BOOT_APP_READY;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS) != 2u) return 210u;

    /* 7. barrier_wait: progress renewal + hard timeout -> BARRIER_EXPIRED + request_abort */
    reset_mmu_and_ctrl();
    g_auto_run_worker = 0; /* worker stays in STARTED without finishing */
    g_delay_bump_progress = 1;
    g_delay_advance_clock_ms = 12000; /* 1st bump renews, 2nd exceeds idle/hard cap */
    *(uint32_t *)(msg + 32u) = FX_BOOT_APP_READY;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (!(atomic_load((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u)) & FX_BOOT_GATE_BARRIER_EXPIRED))
        return 211u;

    /* 8. barrier_wait: MOUNT_FAILED abort + step4_only non-aborting exit */
    reset_mmu_and_ctrl();
    g_auto_run_worker = 0;
    g_delay_fail_mount_on_call = 1;
    *(uint32_t *)(msg + 32u) = FX_BOOT_APP_READY;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (!(atomic_load((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u)) & FX_BOOT_GATE_ABORT))
        return 212u;

    reset_mmu_and_ctrl();
    g_auto_run_worker = 0;
    g_delay_advance_clock_ms = 700;
    *(uint32_t *)(msg + 32u) = FX_BOOT_INIT_2ND; /* step4_only=1 returns without setting BARRIER_EXPIRED! */
    (void)fx_card_boot_dispatch(msg, 0u);
    if (atomic_load((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u)) & FX_BOOT_GATE_BARRIER_EXPIRED)
        return 213u;

    /* 9. FX_BOOT_SHUTDOWN -> request_abort under COMMITTING->COMMITTED, COMMIT_UNCERTAIN, and worker_mount_state abort */
    ctrl_write_u32(4u, FX_BOOT_GATE_COMMITTING);
    g_delay_calls = 0u; g_delay_set_gate_on_call = 1; g_delay_gate_val = FX_BOOT_GATE_COMMITTED;
    *(uint32_t *)(msg + 32u) = FX_BOOT_SHUTDOWN;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (!(atomic_load((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u)) & FX_BOOT_GATE_ABORT))
        return 214u;

    /* COMMITTING with wait_ms failure -> COMMIT_UNCERTAIN */
    ctrl_write_u32(0u, 1u);
    ctrl_write_u32(4u, FX_BOOT_GATE_COMMITTING);
    g_delay_rc = -1; g_delay_set_gate_on_call = 0;
    *(uint32_t *)(msg + 32u) = FX_BOOT_SHUTDOWN;
    (void)fx_card_boot_dispatch(msg, 0u);
    if (!(atomic_load((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u)) & FX_BOOT_GATE_COMMIT_UNCERTAIN))
        return 215u;

    /* Worker sees GATE_ABORT in worker_mount_state / post-read */
    g_delay_rc = 0;
    if (g_spawned_entry) g_spawned_entry(0);
    return 0u;
}

static FxResult stub_boot_copy(uint32_t off, const void *data, uint32_t bytes) {
    if (off + bytes > FX_CARD_PAYLOAD_CAPACITY) return FX_BOUNDS;
    memcpy((void *)(uintptr_t)(FX_CARD_PAYLOAD_ADDRESS + off), data, bytes);
    return FX_OK;
}

static uint32_t test_card_port_install_paths(void) {
    reset_mmu_and_ctrl();
    /* Ensure control page is DDR RO + mapped alias at FX_BOOT_ALIAS_ADDRESS */
    if (fx_card_boot_ensure_ddr(FX_BOOT_CONTROL_ADDRESS, 4096u, 0u) != FX_OK) return 301u;
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, FX_BOOT_ALIAS_ADDRESS) != FX_OK) return 3010u;
    /* Route target page inside [arena_base..arena_base+arena_sz) within +/-128 MiB of veneer_base! */
    uintptr_t rpage = (uintptr_t)0x401f0000u;
    uint32_t *rwords = (uint32_t *)rpage;
    rwords[0] = 0xd503201fu;
    rwords[1] = 0xd503201fu;
    g_inst_routes[0] = (FxPortRoute){.gate = (uint64_t)(uintptr_t)test_payload_entry, .site = (uint32_t)rpage, .before = 0xd503201fu, .link = 0u};
    g_inst_routes[1] = (FxPortRoute){.gate = (uint64_t)(uintptr_t)test_payload_entry, .site = (uint32_t)(rpage + 4u), .before = 0xd503201fu, .link = 1u};
    atomic_store(&g_inst_phase, 0u);

    memset(&g_inst_spec, 0, sizeof(g_inst_spec));
    g_inst_spec.routes = g_inst_routes;
    g_inst_spec.route_count = 2u;
    g_inst_spec.phase_word = &g_inst_phase;
    g_inst_spec.control_address = FX_BOOT_CONTROL_ADDRESS;
    g_inst_spec.alias_address = FX_BOOT_ALIAS_ADDRESS;
    g_inst_spec.alias_slot_address = FX_BOOT_ALIAS_SLOT_ADDRESS;
    g_inst_spec.progress_address = FX_BOOT_PROGRESS_ADDRESS;
    g_inst_spec.ddr_min = FX_BOOT_DDR_MIN;
    g_inst_spec.ddr_max = FX_BOOT_DDR_MAX;
    g_inst_spec.boot_drive = (uint32_t)'A';
    g_inst_spec.max_drive_index = 7u;
    g_inst_spec.heap_allocate = (uintptr_t)stub_allocate;
    g_inst_spec.heap_release = (uintptr_t)stub_free;
    g_inst_spec.task_delay = (uintptr_t)stub_delay;
    g_inst_spec.invalidate_all = (uintptr_t)stub_invalidate;
    g_inst_spec.drive_index = (uintptr_t)stub_drive_index;
    g_inst_spec.drive_status = (uintptr_t)stub_drive_status;
    g_inst_spec.mmu_context = FX_BOOT_MMU_CONTEXT;
    g_inst_spec.ctx_attributes = (uintptr_t)stub_ctx_attributes;
    g_inst_spec.ctx_map = (uintptr_t)stub_ctx_map;
    g_inst_spec.ctx_unmap = (uintptr_t)stub_ctx_unmap;
    g_inst_spec.ctx_protect = (uintptr_t)stub_ctx_protect;
    g_inst_spec.boot_attributes = (uintptr_t)stub_legacy_attr;
    g_inst_spec.boot_map = (uintptr_t)stub_legacy_map;
    g_inst_spec.boot_unmap = (uintptr_t)stub_legacy_unmap;

    memset(&g_inst_svc, 0, sizeof(g_inst_svc));
    g_inst_svc.install = &g_inst_spec;
    g_inst_has_spec = 1;

    FxCardPayloadBoot boot;
    memset(&boot, 0, sizeof(boot));
    boot.abi = FX_CARD_PAYLOAD_ABI;
    boot.bytes = sizeof(boot);
    boot.copy = stub_boot_copy;
    boot.arena_address = FX_CARD_PAYLOAD_ADDRESS;
    boot.control_address = FX_BOOT_CONTROL_ADDRESS;
    boot.alias_address = FX_BOOT_ALIAS_ADDRESS;
    boot.capacity = FX_CARD_PAYLOAD_CAPACITY;
    boot.image_bytes = 4096u;

    /* 1. XIP swap path when route page matches boot_map page -> calls fxi_card_port_xip_swap_mmu_page_spec */
    g_inst_spec.boot_map = rpage;
    g_xip_swap_calls = 0u; g_xip_swap_rc = FX_IO;
    if (fx_card_port_install(&boot) != FX_IO || g_xip_swap_calls != 1u) return 302u;
    g_inst_spec.boot_map = (uintptr_t)stub_legacy_map;

    /* 2. op_ensure_ddr_copy error/rollback/success paths + multi-root inst_mmu_op + op_unmap_alias */
    /* 2a. Non-DDR alloc fails op_ensure_ddr_copy (L223) */
    g_alloc_non_ddr = 1;
    if (fx_card_port_install(&boot) != FX_CAPABILITY) return 3030u;
    g_alloc_non_ddr = 0;
    /* 2b. op_ensure_ddr_copy map failure -> XIP restore rollback (L236) */
    g_ctx_map_calls = 0u; g_ctx_map_fail_at = 1;
    if (fx_card_port_install(&boot) != FX_IO) return 3031u;
    g_ctx_map_fail_at = 0;
    /* 2c. Multi-root inst_mmu_op (L140-147, L166-172) + op_unmap_alias via map_noop (L190-193) */
    FxNativeMmuContext *mc = (FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    mc->private_roots = 1u; mc->roots[0] = mc->root; mc->roots[1] = 0x52040000u; mc->roots[2] = 0u;
    /* Clear control alias so op_ensure_alias inside fx_card_port_install runs multi-root map rollback + noop unmap! */
    sim_clear_pte(FX_BOOT_ALIAS_ADDRESS);
    g_ctx_map_calls = 0u; g_ctx_map_fail_at = 2;
    if (fx_card_port_install(&boot) != FX_IO) return 3032u;
    g_ctx_map_fail_at = 0;
    g_ctx_map_noop = 1;
    if (fx_card_port_install(&boot) != FX_CAPABILITY) return 3033u;
    g_ctx_map_noop = 0;
    mc->private_roots = 0u; mc->roots[0] = 0u; mc->roots[1] = 0u;
    /* 2d. 2-page route install: op_ensure_ddr_copy migrates BOTH pages XIP->DDR, then unmap fails on 2nd ->
     * inst_rollback hits BOTH page_open==0 (L420) AND page_open==2 (L422) and restores NOP on both pages! */
    uintptr_t rpage2 = rpage + 4096u;
    uint32_t *rwords2 = (uint32_t *)rpage2;
    rwords2[0] = 0xd503201fu;
    g_inst_routes[1].site = (uint32_t)rpage2;
    /* First let op_ensure_ddr_copy migrate rpage & rpage2 cleanly (g_ctx_unmap_fail=0), then test rollback! */
    if (fx_card_port_install(&boot) != FX_OK) return 3034u;
    /* Reset phase & restore NOPs to exercise 2-page partial-unmap rollback (page 1 unmaps ok, page 0 fails!) */
    atomic_store(&g_inst_phase, 0u);
    rwords[0] = 0xd503201fu; rwords2[0] = 0xd503201fu;
    ctrl_write_u32(4u, 0u);
    /* Re-point stub_ctx_unmap fail on 2nd unmap call via g_ctx_unmap_fail_at? Simply toggle on 2-page rollback: */
    g_ctx_unmap_fail = 1;
    FxResult rb_rc = fx_card_port_install(&boot);
    g_ctx_unmap_fail = 0;
    if (rb_rc != FX_CLOSE) return 304u;
    if (rwords[0] != 0xd503201fu || rwords2[0] != 0xd503201fu) return 3040u;
    g_inst_routes[1].site = (uint32_t)(rpage + 4u);
    rwords[1] = 0xd503201fu;
    /* Clear gate bits from rollback test */
    ctrl_write_u32(4u, 0u);
    sim_clear_pte(FX_BOOT_ALIAS_ADDRESS + 0x10000u);

    /* 3. Legacy non-ctx path (ctx_* == 0 -> boot_attributes/boot_map/boot_unmap) + clean install */
    g_inst_spec.ctx_map = 0u;
    if (fx_card_port_install(&boot) != FX_OK) return 305u;
    if (atomic_load(&g_inst_phase) != 1u) return 306u;
    g_inst_spec.ctx_map = (uintptr_t)stub_ctx_map;

    /* 4. state_get / state_publish (first winner, second loser, 0 arg) */
    if (fx_card_port_state_get() != 0u) return 307u;
    if (fx_card_port_state_publish(0x52090000u) != 0x52090000u) return 308u;
    if (fx_card_port_state_publish(0x52091000u) != 0x52090000u) return 309u;
    if (fx_card_port_state_get() != 0x52090000u) return 310u;

    /* 5. card_mounted & boot_aborted & notify_shutdown & cancel_shutdown */
    g_drive_st_ret = 0u;
    if (fx_card_port_card_mounted() != 1) return 311u;
    g_drive_st_ret = 0x80009999u;
    if (fx_card_port_boot_aborted() != 1) return 312u;
    g_drive_st_ret = 0u;
    ctrl_write_u32(0u, 1u);
    fx_card_port_notify_shutdown();
    if (fx_card_port_boot_aborted() != 1) return 313u;
    fx_card_port_cancel_shutdown();
    if (fx_card_port_boot_aborted() != 0) return 314u;

    /* 6. fx_card_port_wait_boot: progress renewal + timeout -> BARRIER_EXPIRED */
    ctrl_write_u32(0u, 1u);
    ctrl_write_u32(4u, 0u);
    g_delay_calls = 0u; g_delay_bump_progress = 1; g_delay_advance_clock_ms = 12000;
    fx_card_port_wait_boot();
    if (!(atomic_load((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u)) & FX_BOOT_GATE_BARRIER_EXPIRED))
        return 315u;

    /* 7. fx_card_port_attach: clean -> FX_OK (READY), repeat -> FX_BUSY, abort -> FX_INTERRUPTED */
    ctrl_write_u32(4u, 0u);
    g_attach_hook_rc = FX_OK;
    if (fx_card_port_attach() != FX_OK) return 316u;
    if (!(atomic_load((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u)) & FX_BOOT_GATE_READY))
        return 317u;
    if (fx_card_port_attach() != FX_BUSY) return 318u;
    ctrl_write_u32(4u, FX_BOOT_GATE_ABORT);
    if (fx_card_port_attach() != FX_INTERRUPTED) return 319u;

    /* 8. NULL spec fail-closed paths */
    g_inst_has_spec = 0;
    if (fx_card_port_state_get() != 0u || fx_card_port_state_publish(1u) != 0u) return 320u;
    if (fx_card_port_card_mounted() != 0 || fx_card_port_boot_aborted() != 0) return 321u;
    if (fx_card_port_attach() != FX_STATE) return 322u;
    fx_card_port_wait_boot();
    fx_card_port_notify_shutdown();
    fx_card_port_cancel_shutdown();
    g_inst_has_spec = 1;
    return 0u;
}

uint32_t run_frozen_boot_closure(void) {
    uint32_t r = test_card_boot_native_paths();
    if (r) return r;
    r = test_card_boot_entry_paths();
    if (r) return r;
    return test_card_port_install_paths();
}
'''
        drv_p = self.td / 'frozen_a64_drv.c'
        drv_p.write_text(drv_c, encoding='utf-8', newline='\n')
        srcs = [
            drv_p,
            ROOT / 'src/card_boot_native.c',
            ROOT / 'src/card_boot_entry.c',
            ROOT / 'src/card_port_install.c',
            ROOT / 'src/card_payload.c',
            ROOT / 'src/memory.c',
        ]
        objs = []
        for idx, s in enumerate(srcs):
            obj = self.td / f'f_{idx}.o'
            r = subprocess.run(
                [clang, '--target=aarch64-none-elf', '-std=c11', '-O1', '-g',
                 '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                 '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                 '-DFX_FREESTANDING=1', '-DFX_CARD_PORT_INPUTS=1',
                 '-Wall', '-Wextra', '-Werror', '-Wno-misleading-indentation',
                 '-I', str(inc_dir), '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                 '-c', str(s), '-o', str(obj)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(r.returncode, 0, f'clang failed for {s}:\n{r.stderr}')
            objs.append(obj)

        elf_p = self.td / 'frozen_a64.elf'
        bin_p = self.td / 'frozen_a64.bin'
        r_ld = subprocess.run(
            [lld, '-m', 'aarch64elf', '-T', str(self.td / 'frozen_a64.ld'),
             '-e', 'run_frozen_boot_closure', *(str(o) for o in objs), '-o', str(elf_p)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r_ld.returncode, 0, r_ld.stderr)
        r_oc = subprocess.run([objcopy, '-O', 'binary', str(elf_p), str(bin_p)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(r_oc.returncode, 0, r_oc.stderr)
        syms = _parse_nm_symbols(nm, elf_p)
        img = bin_p.read_bytes()

        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_map(aux_base, aux_sz)
        uc.mem_map(arena_base, arena_sz)
        uc.mem_map(alias0_base, alias_sz)
        uc.mem_map(alias1_base, alias_sz)
        uc.mem_map(ddr_base, ddr_sz)
        uc.mem_write(code_base, img)
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)

        ptes_sym = syms['g_sim_ptes']
        cntpct_sym = syms['g_sim_cntpct']
        cntfrq_sym = syms['g_sim_cntfrq']
        par_val = [0]

        def _lookup_pte(u, va: int) -> tuple[int, int, int, int] | None:
            pg = va & ~0xFFF
            raw = bytes(u.mem_read(ptes_sym, 64 * 32))
            for i in range(64):
                p_va, p_pa, p_mir, p_attr, p_map = struct.unpack_from('<QQQII', raw, i * 32)
                if p_map and p_va == pg:
                    return p_pa, p_mir, p_attr, p_map
            return None

        # Alias write mirror: writes to [0x70000000..0x74000000) mirror to mapped mirror_va!
        def _on_alias_write(u, access, address, size, value, ud):
            pte = _lookup_pte(u, address)
            if pte is not None and pte[1]:
                dst = pte[1] + (address & 0xFFF)
                mask = (1 << (size * 8)) - 1
                u.mem_write(dst, (int(value) & mask).to_bytes(size, 'little', signed=False))

        uc.hook_add(uc_mod.UC_HOOK_MEM_WRITE, _on_alias_write, begin=alias0_base, end=alias1_base + alias_sz - 1)

        at_read_bases = (0xD5087800, 0xD5087840)
        at_write_bases = (0xD5087820, 0xD5087860)
        cache_bases = (0xD50B7A20, 0xD5087620, 0xD50B7E20, 0xD50B7B20, 0xD50B7520)

        for off in range(0, len(img) - 4, 4):
            insn = struct.unpack_from('<I', img, off)[0]
            base = insn & 0xFFFFFFE0
            rt = insn & 0x1F
            pc = code_base + off
            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
            if base in at_read_bases or base in at_write_bases:
                is_wr = base in at_write_bases
                def _on_at(u, addr, sz, ud, _rid=rid, _wr=is_wr):
                    va = u.reg_read(_rid) if _rid is not None else 0
                    pte = _lookup_pte(u, va)
                    if pte is not None:
                        p_pa, _, p_attr, _ = pte
                        if _wr and (p_attr & 1):
                            par_val[0] = 1  # RO page faults EL1 write
                        else:
                            par_val[0] = (0xFF << 56) | (p_pa & 0x0000FFFFFFFFF000)
                    elif ddr_base <= va < ddr_base + ddr_sz:
                        par_val[0] = (0xFF << 56) | (va & 0x0000FFFFFFFFF000)
                    elif alias0_base <= va < alias0_base + 0x10000000:
                        par_val[0] = 1  # unmapped alias window faults
                    elif (arena_base <= va < arena_base + arena_sz) or (code_base <= va < code_base + code_sz):
                        if _wr:
                            par_val[0] = 1  # XIP RO faults EL1 write
                        else:
                            par_val[0] = (0xFF << 56) | (va & 0x0000FFFFFFFFF000)
                    else:
                        par_val[0] = (0xFF << 56) | (va & 0x0000FFFFFFFFF000)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_at, begin=pc, end=pc)
            elif base == 0xD5387400 and rid is not None:  # MRS PAR_EL1
                def _on_par(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, par_val[0])
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_par, begin=pc, end=pc)
            elif base == 0xD53BE020 and rid is not None:  # MRS CNTPCT_EL0
                def _on_pct(u, addr, sz, ud, _rid=rid):
                    v = struct.unpack('<Q', u.mem_read(cntpct_sym, 8))[0]
                    u.reg_write(_rid, v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_pct, begin=pc, end=pc)
            elif base == 0xD53BE000 and rid is not None:  # MRS CNTFRQ_EL0
                def _on_frq(u, addr, sz, ud, _rid=rid):
                    v = struct.unpack('<Q', u.mem_read(cntfrq_sym, 8))[0]
                    u.reg_write(_rid, v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_frq, begin=pc, end=pc)
            elif base == 0xD53B0020 and rid is not None:  # MRS CTR_EL0
                def _on_ctr(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, (4 << 16) | 4)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_ctr, begin=pc, end=pc)
            elif base == 0xD53B4220 and rid is not None:  # MRS DAIF
                def _on_daif_r(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, 0)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_daif_r, begin=pc, end=pc)
            elif (
                base in cache_bases
                or base in (0xD5087100, 0xD5087500, 0xD5187400)
                or (insn & 0xFFFFF0FF) == 0xD50340DF
                or base == 0xD51B4220
            ):
                def _skip_sys(u, addr, sz, ud):
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _skip_sys, begin=pc, end=pc)

        uc.emu_start(syms['run_frozen_boot_closure'], halt_addr, timeout=10_000_000)
        rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
        self.assertEqual(rc, 0, f'run_frozen_boot_closure failed at step {rc}')


if __name__ == '__main__':
    unittest.main()
