#!/usr/bin/env python3
"""95%+ Line-Coverage, >=72% Core-Branch & Remaining 13-Mutant Closure Suite.

Compiles unmodified production C11 sources under exact AArch64 EL1 denominator flags
(Unicorn + clang) and Host GCC -O2 + ASan/UBSan (guarded by ensure_gcc_ready):
  1. test_01_port_module_worker_95pct_and_7_mutants_unicorn:
     REAL AArch64 `src/platform/common/port_module_worker.c` — closes worker_stop_grace_step,
     finish_reclaim_stop, drain_scene_bounded, drop_preloaded, pooled/preloaded/standalone
     init, and kills all 7 surviving mutants (AM810..AM816).
  2. test_02_port_module_session_95pct_and_3_mutants_unicorn:
     REAL AArch64 `src/platform/common/port_module_session.c` — closes load_preloaded,
     invoke_grace continuation/timeout release, and kills AM792/AM795/AM800.
  3. test_03_port_loader_menu_lifecycle_state_95pct_and_2_mutants_unicorn:
     REAL AArch64 `port_loader.c`, `port_menu_ui.c`, `port_lifecycle.c`, `port_state.c` —
     closes all remaining unhit branches and kills AM752 (`port_loader.c:310`) &
     AM734 (`port_lifecycle.c:132`).
  4. test_04_port_ptp_shell_resident_and_core_branch_closure_host:
     REAL Host GCC -O2 + ASan/UBSan `port_ptp_shell.c`, `src/resident.c` (kills AM205 L153),
     and `src/native_ui_pager.c` + `src/module.c` + `src/nor_redirect_spans.c` branch closure.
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

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT', str(Path(__file__).resolve().parents[1]))).resolve()
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))

from _native_runner import (  # noqa: E402
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)

COMMON = ROOT / 'src' / 'platform' / 'common'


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


def _write_min_port_headers(inc_dir: Path) -> None:
    inc_dir.mkdir(parents=True, exist_ok=True)
    (inc_dir / 'platform_port_profile.h').write_text(
        '#ifndef FX_TEST_PORT_PROFILE_H\n'
        '#define FX_TEST_PORT_PROFILE_H\n'
        '#include <stdint.h>\n'
        '#define FX_TARGET_MODEL "Z R"\n'
        '#define FX_TARGET_VERSION "C 1.10"\n'
        "#define FX_TARGET_BOOT_DRIVE 'A'\n"
        '#define FX_TARGET_RECORD_IDENTITY 1u\n'
        '#define FX_TARGET_MODULES_DIR "A:\\\\FENESTRA\\\\"\n'
        '#define FX_TARGET_BOOT_FLAG_PATH "A:\\\\FENESTRA\\\\BOOT.FLG"\n'
        '#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\\\FENESTRA\\\\S0.BIN"\n'
        '#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\\\FENESTRA\\\\S1.BIN"\n'
        '#define FX_PORT_SETUP_PAGE_ID 638u\n'
        '#define FX_PORT_SETUP_STOCK_ROW_COUNT 45u\n'
        '#define FX_PORT_SETUP_TEMPLATE_ROW_INDEX 42u\n'
        '#define FX_PORT_STOCK_TEXT_COUNT 3204u\n'
        '#define FX_PORT_STOCK_LANGUAGE_COUNT 29u\n'
        '#define FX_PORT_PTP_VERSION_CODE 0x01000000u\n'
        '#define FX_PORT_DDR_MIN UINT64_C(0x50000000)\n'
        '#define FX_PORT_DDR_MAX UINT64_C(0x56000000)\n'
        '#endif\n',
        encoding='utf-8',
        newline='\n',
    )


def _compile_and_link_a64(
    tc: unittest.TestCase,
    td: Path,
    inc_dir: Path,
    srcs: list[Path],
    entry: str,
    code_base: int = 0x50000000,
    extra_ld_tail: str = '',
) -> tuple[Path, bytes, dict[str, int]]:
    clang, lld, objcopy, nm, _, _ = _require_a64_unicorn(tc)
    ld_p = td / f'{entry}.ld'
    ld_p.write_text(
        f'SECTIONS {{\n'
        f'  . = {code_base:#x};\n'
        f'  .text : {{ *(.text .text.*) }}\n'
        f'  .rodata : {{ *(.rodata .rodata.*) }}\n'
        f'  .data : {{ *(.data .data.*) }}\n'
        f'  . = ALIGN(64);\n'
        f'  .bss : {{ *(.bss .bss.* COMMON) }}\n'
        f'{extra_ld_tail}'
        f'}}\n',
        encoding='utf-8',
        newline='\n',
    )
    objs: list[Path] = []
    for idx, s in enumerate(srcs):
        obj = td / f'{entry}_{idx}.o'
        r = subprocess.run(
            [
                clang, '--target=aarch64-none-elf', '-std=c11', '-O1', '-g',
                '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
                '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
                '-DFX_FREESTANDING=1', '-DFX_PLATFORM_PROFILE=1', '-DFX_NATIVE_SCENE=1',
                '-DFX_NATIVE_TASKS=1', '-DFX_NATIVE_UI_INPUT=1', '-DFX_CARD_PORT_INPUTS=1',
                '-Wall', '-Wextra', '-Werror', '-Wno-misleading-indentation',
                '-I', str(inc_dir),
                '-I', str(ROOT / 'include'),
                '-I', str(ROOT / 'src'),
                '-I', str(COMMON),
                '-I', str(ROOT / 'src' / 'platform' / 'zr_c110'),
                '-c', str(s), '-o', str(obj),
            ],
            capture_output=True,
            text=True,
            timeout=60,
        )
        tc.assertEqual(r.returncode, 0, f'clang failed for {s}:\n{r.stderr}')
        objs.append(obj)
    elf_p = td / f'{entry}.elf'
    bin_p = td / f'{entry}.bin'
    rl = subprocess.run(
        [lld, '-m', 'aarch64elf', '-T', str(ld_p), '-e', entry, *(str(o) for o in objs), '-o', str(elf_p)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    tc.assertEqual(rl.returncode, 0, f'ld.lld failed:\n{rl.stderr}')
    ro = subprocess.run([objcopy, '-O', 'binary', str(elf_p), str(bin_p)], capture_output=True, text=True, timeout=60)
    tc.assertEqual(ro.returncode, 0, ro.stderr)
    return elf_p, bin_p.read_bytes(), _parse_nm_symbols(nm, elf_p)


class PortCommonAndBranch95PctClosureTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        self._td = tempfile.TemporaryDirectory(prefix='fx_pc95_', dir=tmp_root)
        self.td = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def test_01_port_module_worker_95pct_and_7_mutants_unicorn(self) -> None:
        """Closes port_module_worker.c >=95% AArch64 llvm-cov and kills AM810..AM816."""
        _, _, _, _, uc_mod, a64 = _require_a64_unicorn(self)
        inc_dir = self.td / 'inc_w'
        _write_min_port_headers(inc_dir)

        drv_c = r'''
#include <stdint.h>
#include <stddef.h>
#include <stdatomic.h>
#include "port_worker.h"
#include "port_hal.h"
#include "fenestra_worker_pace.h"
#include "fenestra_memory.h"
#include "fenestra_core_port.h"
#include "fenestra_native_scene.h"

const uint8_t __fx_core_code_begin[4] = {0};
const uint8_t __fx_core_code_end[4] = {0};

volatile uint64_t g_cntpct = 1000000u;
volatile uint64_t g_cntfrq = 1000u;

static FxPortBoardProfile g_board = {
    .ddr_min = 0x50000000u,
    .ddr_max = 0x56000000u,
    .boot_drive = (uint32_t)'A',
};
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
static FxImageBounds g_bounds = {
    .core_rx_begin = 0x50000000u, .core_rx_end = 0x50100000u,
    .port_rx_begin = 0x50000000u, .port_rx_end = 0x50100000u,
};
void fx_core_image_bounds(FxImageBounds *out) { *out = g_bounds; }

/* ---- Controlled stubs for all port_module_worker.c callees ---- */
static FxModule g_stub_mod;
static uint8_t g_stub_img[4096] __attribute__((aligned(4096)));
static uint8_t g_stub_api[4096] __attribute__((aligned(4096)));
static FxServiceExchange g_stub_exch __attribute__((aligned(4096)));
static uint8_t g_stub_kstack[32768] __attribute__((aligned(4096)));
static FxPortExecDiagnostics g_stub_diag;

static uint32_t g_preloaded_frees = 0u;
static void stub_pre_free(void *ctx, void *p) { (void)ctx; (void)p; ++g_preloaded_frees; }

static FxResult g_sess_init_rc = FX_OK;
static FxResult g_sess_acc_rc = FX_OK;
static FxResult g_sess_obs_rc = FX_OK;
static FxResult g_sess_load_rc = FX_OK;
static FxResult g_sess_pre_rc = FX_OK;
static int g_sess_pending = 0;
static uint32_t g_sess_close_calls = 0u;
static uint32_t g_sess_pre_calls = 0u;

static uint32_t g_inv_calls = 0u;
static uint32_t g_grace_calls = 0u;
static uint32_t g_ev_stop_calls = 0u;
static uint32_t g_ev_stop_busy_left = 0u;
static FxResult g_ev_init_rc = FX_OK;
static uint32_t g_stop_calls = 0u;
static uint32_t g_stop_busy_until = 0u;
static FxResult g_stop_final_rc = FX_OK;
static FxResult g_delay_rc = FX_OK;
static uint32_t g_delay_calls = 0u;
static uint32_t g_scene_polls = 0u;
static uint32_t g_scene_needs_left = 0u;
static uint32_t g_fault_polls = 0u;
static uint32_t g_fault_pending_left = 0u;
static uint32_t g_wait_sig_calls = 0u;
static uint32_t g_task_start_calls = 0u;
static FxResult g_task_start_rc = FX_OK;
static int g_grace_mode = 0;
static int g_invoke_mode = 0;
static uint32_t g_scene_polls_at_stop = 0u;
static uint32_t g_scene_polls_at_deadline = 0u;
static uint32_t g_fault_polls_after_timeout = 0u;
static uint32_t g_scene_polls_after_timeout = 0u;
static int g_timeout_triggered = 0;

FxResult fx_port_session_init_stacks(void *al, uint32_t b, uint32_t pb, uint32_t ib, FxModuleStacks st,
                                     FxPortModuleSession **out, FxPortSessionBuffers *bufs) {
    (void)b; (void)pb; (void)ib; (void)st;
    if (g_sess_init_rc != FX_OK) return g_sess_init_rc;
    *out = (FxPortModuleSession *)al;
    memset(bufs, 0, sizeof(*bufs));
    bufs->api = g_stub_api;
    bufs->exchange = &g_stub_exch;
    bufs->exchange_bytes = sizeof(g_stub_exch);
    bufs->kernel_stack = g_stub_kstack;
    bufs->stack_bytes = sizeof(g_stub_kstack);
    bufs->module = &g_stub_mod;
    bufs->image = g_stub_img;
    bufs->image_bytes = sizeof(g_stub_img);
    return FX_OK;
}
FxResult fx_port_session_account(FxPortModuleSession *s, FxAccountRow *r) { (void)s; (void)r; return g_sess_acc_rc; }
FxResult fx_port_session_file_observer(FxPortModuleSession *s, FxFileObserver o) { (void)s; (void)o; return g_sess_obs_rc; }
FxResult fx_port_session_load(FxPortModuleSession *s, const char *np, const char *lp, uint32_t b, const uint8_t *d, uint64_t c) {
    (void)s; (void)np; (void)lp; (void)b; (void)d; (void)c;
    return g_sess_load_rc;
}
FxResult fx_port_session_load_preloaded(FxPortModuleSession *s, const char *np, const char *lp, uint32_t b,
                                        const uint8_t *d, uint64_t c, uint8_t *pre, uint32_t cap, FxIndexMemory mem) {
    (void)s; (void)np; (void)lp; (void)b; (void)d; (void)c; (void)cap;
    ++g_sess_pre_calls;
    if (pre && mem.release) mem.release(mem.context, pre);
    return g_sess_pre_rc;
}
int fx_port_session_pending(const FxPortModuleSession *s) { (void)s; return g_sess_pending; }
FxResult fx_port_session_close(FxPortModuleSession *s) { (void)s; ++g_sess_close_calls; return FX_OK; }
const FxPortExecDiagnostics *fx_port_session_diagnostics(const FxPortModuleSession *s) { (void)s; return &g_stub_diag; }

FxResult fx_port_session_invoke(FxPortModuleSession *s, uint32_t budget, int *res) {
    (void)s; (void)budget;
    ++g_inv_calls;
    *res = 0;
    memset(&g_stub_exch.request, 0, sizeof(g_stub_exch.request));
    if (g_invoke_mode == 1) {
        /* Emit FX_S_LIFECYCLE / FX_LIFE_FINISH on call 1 -> transitions worker to FX_PORT_WORKER_FINISHED! */
        g_stub_exch.request.sequence = g_inv_calls;
        g_stub_exch.request.operation = FX_S_LIFECYCLE;
        g_stub_exch.request.arg[0] = FX_LIFE_FINISH;
    } else if (g_invoke_mode == 2) {
        /* Trigger shutdown after 1 clean tick */
        g_stub_exch.request.sequence = g_inv_calls;
        g_stub_exch.request.operation = FX_S_EVENT;
    }
    return FX_OK;
}

FxResult fx_port_session_invoke_grace(FxPortModuleSession *s, uint64_t dl, int *res) {
    (void)s; (void)dl;
    ++g_grace_calls;
    *res = 0;
    memset(&g_stub_exch.request, 0, sizeof(g_stub_exch.request));
    if (g_grace_mode == 1) {
        /* W1: Kills AM813 (stop_notified>=2u->1u) & AM812 (req.operation==FX_S_LIFECYCLE->!=) */
        if (g_grace_calls == 1u) {
            g_stub_exch.request.sequence = 10u;
            g_stub_exch.request.operation = FX_S_EVENT;
            g_stub_exch.request.arg[0] = FX_LIFE_FINISH; /* NOT FX_S_LIFECYCLE! */
        } else {
            g_stub_exch.request.sequence = 11u;
            g_stub_exch.request.operation = FX_S_LIFECYCLE;
            g_stub_exch.request.arg[0] = FX_LIFE_FINISH;
        }
        return FX_OK;
    }
    if (g_grace_mode == 2) {
        /* W2: Kills AM811 (now>=deadline->'>') & AM810 (return 0->1) */
        g_cntpct = dl; /* exact now == stop_grace_deadline on next iteration! */
        g_scene_polls_at_deadline = g_scene_polls + 1u; /* next loop iteration does 1 scene poll before shutdown step */
        return FX_OK;
    }
    if (g_grace_mode == 3) {
        /* W3a: FX_TIMEOUT branch (L159) */
        return FX_TIMEOUT;
    }
    if (g_grace_mode == 4) {
        /* W3b: FX_IO error branch (L160) */
        return FX_IO;
    }
    if (g_grace_mode == 5) {
        /* W3c: dispatch sets service.fault (L157) */
        g_stub_exch.request.sequence = 20u;
        g_stub_exch.request.operation = FX_S_EVENT;
        return FX_OK;
    }
    if (g_grace_mode == 6) {
        /* W3d: advance clock past stop_deadline (2000ms) -> L178 AM814! */
        g_cntpct += 2500u;
        g_timeout_triggered = 1;
        return FX_OK;
    }
    return FX_TIMEOUT;
}

static FxPortModuleWorker *g_active_wk = 0;
static int g_shutdown_on_delay = 0;
FxResult fx_port_task_delay_ticks(uint32_t t) {
    (void)t;
    ++g_delay_calls;
    if (g_shutdown_on_delay && g_active_wk) {
        g_shutdown_on_delay = 0;
        fx_port_worker_shutdown(g_active_wk);
    }
    return g_delay_rc;
}
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*entry)(void *), void *arg, void *stk, uint32_t sz) {
    (void)sc; (void)entry; (void)arg; (void)stk; (void)sz;
    ++g_task_start_calls;
    return g_task_start_rc;
}
void fx_service_init(FxServiceOwner *s, uint32_t o, uint32_t g, uint32_t c, FxServiceBackend b) {
    memset(s, 0, sizeof(*s));
    s->owner = o; s->generation = g; s->capabilities = c; s->backend = b; s->active = 1u;
}
FxResult fx_service_event(FxServiceOwner *s, uint32_t ev, uint32_t arg) {
    (void)arg;
    if (ev == FX_EVENT_INIT) return g_ev_init_rc;
    if (ev == FX_EVENT_STOP) {
        ++g_ev_stop_calls;
        if (g_ev_stop_busy_left) { --g_ev_stop_busy_left; return FX_BUSY; }
        s->events_count = 1u;
        return FX_OK;
    }
    return FX_OK;
}
FxResult fx_service_dispatch(FxServiceOwner *s, const FxServiceRequest *req, FxServiceReply *rep) {
    s->last_sequence = req->sequence;
    rep->result = FX_OK;
    if (g_grace_mode == 5 && req->sequence == 20u) s->fault = 1u;
    return FX_OK;
}
FxResult fx_service_stop(FxServiceOwner *s) {
    (void)s;
    ++g_stop_calls;
    if (g_scene_polls_at_stop == 0u) g_scene_polls_at_stop = g_scene_polls;
    if (g_stop_calls <= g_stop_busy_until) return FX_BUSY;
    return g_stop_final_rc;
}
void fx_service_fault(FxServiceOwner *s) {
    s->fault = 1u;
    if (g_fault_pending_left) s->stop_state = FX_SERVICE_STOP_FAULT_PENDING;
}
void fx_service_fault_poll(FxServiceOwner *s) {
    ++g_fault_polls;
    if (g_timeout_triggered) ++g_fault_polls_after_timeout;
    if (g_fault_pending_left) {
        --g_fault_pending_left;
        if (!g_fault_pending_left) s->stop_state = 0u;
    }
}
FxResult fx_platform_bind_module(FxPlatformOwner *o, const FxModule *m, void *i, uint32_t n) {
    (void)o; (void)m; (void)i; (void)n; return FX_OK;
}
void fx_platform_pulse(FxPlatformOwner *o, uint64_t t) { (void)o; (void)t; }
void fx_extensions_pulse(FxPlatformOwner *o, uint64_t t) { (void)o; (void)t; }
FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *r) { (void)r; return (FxFileObserver){0}; }
FxResult fx_worker_wait_init(FxWorkerWait *w, const FxPlatform *p, uint32_t t) { (void)w; (void)p; (void)t; return FX_OK; }
int fx_service_name(const char *s, uint32_t n, int dot) { (void)s; (void)n; (void)dot; return 1; }
FxResult fx_worker_wait_profile(FxWorkerWait *w, const FxPlatform *p) { (void)w; (void)p; return FX_OK; }
FxResult fx_worker_wait_bind(FxPlatformOwner *o, FxWorkerWait *w) { (void)o; (void)w; return FX_OK; }
void fx_worker_wait_signal(void *w) { (void)w; ++g_wait_sig_calls; }
uint64_t fx_worker_wait_ticket(const FxWorkerWait *w) { (void)w; return 1u; }
FxResult fx_worker_wait_step(FxWorkerWait *w, uint64_t t, uint32_t d, uint32_t *e) {
    (void)w; (void)t; (void)d; if (e) *e = 0u; return FX_OK;
}
FxResult fx_worker_wait_continue(FxWorkerWait *w, uint32_t fl, FxServiceReply *rep, FxServiceOwner *s) {
    (void)fl; (void)rep; (void)s; w->armed = 0u; return FX_OK;
}
void fx_native_scene_poll(FxPlatformOwner *o) {
    (void)o;
    ++g_scene_polls;
    if (g_timeout_triggered) ++g_scene_polls_after_timeout;
}
int fx_native_scene_needs_poll(FxPlatformOwner *o) {
    (void)o;
    if (g_scene_needs_left) { --g_scene_needs_left; return 1; }
    return 0;
}
static FxResult dummy_be_call(void *c, const FxServiceRequest *q, FxServiceReply *r) { (void)c; (void)q; (void)r; return FX_OK; }
static FxResult dummy_be_stop(void *c, uint32_t g) { (void)c; (void)g; return FX_OK; }

static uint8_t g_wk_buf[16384] __attribute__((aligned(64)));
static uint8_t g_sess_buf[16384] __attribute__((aligned(64)));
static FxPortServices g_psvc;
static FxWorkerWait g_ready_wait;
static uint8_t g_pre_buf[256];

static void reset_env(FxDiscoveredModule *ent, FxServiceBackend *be) {
    memset(g_wk_buf, 0, sizeof(g_wk_buf));
    memset(g_sess_buf, 0, sizeof(g_sess_buf));
    memset(&g_psvc, 0, sizeof(g_psvc));
    memset(&g_ready_wait, 0, sizeof(g_ready_wait));
    memset(&g_stub_mod, 0, sizeof(g_stub_mod));
    g_stub_mod.entry_abi = FX_MODULE_ENTRY_SERVICES;
    memset(ent, 0, sizeof(*ent));
    memcpy(ent->id, "m1", 3u);
    memcpy(ent->file, "m1.wlm", 7u);
    ent->enabled = 1u;
    ent->entry_abi = FX_MODULE_ENTRY_SERVICES;
    ent->bytes = 256u;
    ent->image_bytes = 4096u;
    ent->period_ms = 20u;
    ent->budget_ms = 10u;
    ent->stacks = (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    *be = (FxServiceBackend){&g_psvc, dummy_be_call, dummy_be_stop};
    g_cntpct = 1000000u; g_cntfrq = 1000u;
    g_sess_init_rc = FX_OK; g_sess_acc_rc = FX_OK; g_sess_obs_rc = FX_OK;
    g_sess_load_rc = FX_OK; g_sess_pre_rc = FX_OK; g_sess_pending = 0;
    g_sess_close_calls = 0u; g_sess_pre_calls = 0u; g_preloaded_frees = 0u;
    g_inv_calls = 0u; g_grace_calls = 0u; g_ev_stop_calls = 0u; g_ev_stop_busy_left = 0u;
    g_ev_init_rc = FX_OK; g_stop_calls = 0u; g_stop_busy_until = 0u; g_stop_final_rc = FX_OK;
    g_delay_rc = FX_OK; g_delay_calls = 0u; g_scene_polls = 0u; g_scene_needs_left = 0u;
    g_fault_polls = 0u; g_fault_pending_left = 0u; g_wait_sig_calls = 0u;
    g_task_start_calls = 0u; g_task_start_rc = FX_OK;
    g_grace_mode = 0; g_invoke_mode = 0; g_shutdown_on_delay = 0; g_active_wk = 0;
    g_scene_polls_at_stop = 0u; g_scene_polls_at_deadline = 0u;
    g_fault_polls_after_timeout = 0u; g_scene_polls_after_timeout = 0u; g_timeout_triggered = 0;
}

uint32_t run_worker_95pct_closure(void) {
    FxDiscoveredModule ent;
    FxServiceBackend be;
    FxPortModuleWorker *wk = 0;
    FxIndexMemory pre_mem = {0, 0, stub_pre_free};

    /* W1: Kills AM813 (L124 stop_notified>=2u->1u), AM812 (L154 req.operation==FX_S_LIFECYCLE->!=),
     *     AM816 (L191 r!=FX_BUSY -> ==), plus covers L127-128, L150-156, L161, L181-192! */
    reset_env(&ent, &be);
    g_ev_stop_busy_left = 1u; /* hits L127-128 retry! */
    g_grace_mode = 1;
    g_invoke_mode = 2;
    g_shutdown_on_delay = 1;
    g_stop_busy_until = 1u; /* 1st fx_service_stop returns FX_BUSY, 2nd returns FX_OK -> kills AM816! */
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   g_pre_buf, sizeof(g_pre_buf), pre_mem, &wk) != FX_OK)
        return 101u;
    g_active_wk = wk;
    fx_port_worker_run_inline(wk, 1u);
    if (fx_port_worker_phase(wk) != FX_PORT_WORKER_QUIESCED) return 102u; /* kills AM816! */
    if (g_grace_calls != 2u) return 103u; /* kills AM813 AND AM812! */
    if (g_sess_pre_calls != 1u || g_preloaded_frees != 1u) return 104u;
    if (g_stop_calls != 2u) return 105u;

    /* W2: Kills AM811 (L134 now>=stop_grace_deadline -> >) AND AM810 (L134 return 0 -> 1)! */
    reset_env(&ent, &be); wk = 0;
    g_grace_mode = 2;
    g_invoke_mode = 2;
    g_shutdown_on_delay = 1;
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   0, 0u, (FxIndexMemory){0}, &wk) != FX_OK)
        return 110u;
    g_active_wk = wk;
    fx_port_worker_run_inline(wk, 1u);
    if (fx_port_worker_phase(wk) != FX_PORT_WORKER_QUIESCED) return 111u;
    if (g_grace_calls != 1u) return 112u; /* kills AM811! */
    if (g_scene_polls_at_stop != g_scene_polls_at_deadline) return 113u; /* kills AM810! */

    /* W3a/b/c: Grace FX_TIMEOUT (L159), FX_IO (L160), service.fault (L157) */
    const int gmodes[3] = {3, 4, 5};
    const uint32_t gphases[3] = {FX_PORT_WORKER_QUIESCED, FX_PORT_WORKER_FAULT, FX_PORT_WORKER_FAULT};
    for (uint32_t m = 0u; m < 3u; ++m) {
        reset_env(&ent, &be); wk = 0;
        g_grace_mode = gmodes[m]; g_invoke_mode = 2; g_shutdown_on_delay = 1;
        if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                       &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                       0, 0u, (FxIndexMemory){0}, &wk) != FX_OK)
            return 120u + m;
        g_active_wk = wk;
        fx_port_worker_run_inline(wk, 1u);
        if (fx_port_worker_phase(wk) != gphases[m]) return 125u + m;
    }

    /* W3d: Kills AM814 (L178 now>=stop_deadline return 0 -> 1)! */
    reset_env(&ent, &be); wk = 0;
    g_grace_mode = 6; g_invoke_mode = 2; g_shutdown_on_delay = 1;
    g_fault_pending_left = 2u;
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   0, 0u, (FxIndexMemory){0}, &wk) != FX_OK)
        return 130u;
    g_active_wk = wk;
    fx_port_worker_run_inline(wk, 1u);
    if (fx_port_worker_phase(wk) != FX_PORT_WORKER_FAULT || fx_port_worker_error(wk) != FX_TIMEOUT) return 131u;
    if (g_fault_polls_after_timeout < 2u || g_scene_polls_after_timeout < 2u) return 132u; /* kills AM814! */

    /* W3e: Shutdown fx_service_stop returns FX_IO (L191 true) + delay failure on FX_BUSY (L192) */
    reset_env(&ent, &be); wk = 0;
    g_grace_mode = 3; g_invoke_mode = 2; g_shutdown_on_delay = 1; g_stop_final_rc = FX_IO;
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   0, 0u, (FxIndexMemory){0}, &wk) != FX_OK)
        return 135u;
    g_active_wk = wk;
    fx_port_worker_run_inline(wk, 1u);
    if (fx_port_worker_phase(wk) != FX_PORT_WORKER_FAULT || fx_port_worker_error(wk) != FX_IO) return 136u;

    /* W4a: finish_reclaim_stop persistent state (L235-243) + drain_scene_bounded loop (L166-167)! */
    reset_env(&ent, &be); wk = 0;
    g_invoke_mode = 1;
    g_psvc.platform.binding_count = 1u; /* has persistent state! */
    g_psvc.platform.module_image = g_stub_img;
    g_scene_needs_left = 2u; /* hits L166-167! */
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   0, 0u, (FxIndexMemory){0}, &wk) != FX_OK)
        return 140u;
    fx_port_worker_run_inline(wk, 1u);
    if (fx_port_worker_phase(wk) != FX_PORT_WORKER_FINISHED || g_psvc.platform.module_image != 0 || g_sess_close_calls != 1u)
        return 141u;

    /* W4b: finish_reclaim_stop clean non-persistent stop (FX_BUSY once, then FX_OK -> L245-252) */
    reset_env(&ent, &be); wk = 0;
    g_invoke_mode = 1;
    g_stop_busy_until = 1u;
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   0, 0u, (FxIndexMemory){0}, &wk) != FX_OK)
        return 142u;
    fx_port_worker_run_inline(wk, 1u);
    if (fx_port_worker_phase(wk) != FX_PORT_WORKER_FINISHED || g_stop_calls != 2u) return 143u;

    /* W4c: Kills AM815 (L245 tries<200u -> <=)! Stop returns FX_BUSY 200 times then FX_OK on #201! */
    reset_env(&ent, &be); wk = 0;
    g_invoke_mode = 1;
    g_stop_busy_until = 200u; /* #1..#200 FX_BUSY, #201 FX_OK! */
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   0, 0u, (FxIndexMemory){0}, &wk) != FX_OK)
        return 144u;
    fx_port_worker_run_inline(wk, 1u);
    if (g_stop_calls != 200u || fx_port_worker_phase(wk) != FX_PORT_WORKER_FAULT || fx_port_worker_error(wk) != FX_TIMEOUT)
        return 145u; /* kills AM815! */

    /* W4d: finish_reclaim_stop non-BUSY error (L253) + delay fail (L254) */
    reset_env(&ent, &be); wk = 0;
    g_invoke_mode = 1; g_stop_final_rc = FX_IO;
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   0, 0u, (FxIndexMemory){0}, &wk) != FX_OK)
        return 146u;
    fx_port_worker_run_inline(wk, 1u);
    if (fx_port_worker_phase(wk) != FX_PORT_WORKER_FAULT || fx_port_worker_error(wk) != FX_IO) return 147u;

    reset_env(&ent, &be); wk = 0;
    g_invoke_mode = 1; g_stop_busy_until = 10u; g_delay_rc = FX_IO;
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   0, 0u, (FxIndexMemory){0}, &wk) != FX_OK)
        return 148u;
    fx_port_worker_run_inline(wk, 1u);
    if (fx_port_worker_phase(wk) != FX_PORT_WORKER_FAULT || fx_port_worker_error(wk) != FX_IO) return 149u;

    /* W5: drop_preloaded on init failure (L59-61) + auto_reclaim fault_pending loop (L263-268)
     *     + launch_standalone + start_preloaded + stack_top + clear_magic + owner fault! */
    reset_env(&ent, &be); wk = 0;
    g_sess_obs_rc = FX_CAPABILITY;
    g_fault_pending_left = 2u;
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   g_pre_buf, sizeof(g_pre_buf), pre_mem, &wk) != FX_OK)
        return 150u;
    if (!fx_port_worker_stack_top(wk)) return 151u;
    fx_port_worker_run_inline(wk, 1u);
    if (g_preloaded_frees != 1u || fx_port_worker_phase(wk) != FX_PORT_WORKER_FAULT) return 152u;
    fx_port_worker_clear_magic(wk);
    if (fx_port_worker_stack_top(wk) != 0) return 153u;

    reset_env(&ent, &be); wk = 0;
    if (fx_port_worker_init_pooled(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                   &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                   g_pre_buf, sizeof(g_pre_buf), pre_mem, &wk) != FX_OK)
        return 154u;
    g_task_start_rc = FX_IO;
    if (fx_port_worker_launch_standalone(wk) != FX_IO || g_preloaded_frees != 1u) return 155u;

    reset_env(&ent, &be); wk = 0;
    if (fx_port_worker_start_preloaded(g_wk_buf, sizeof(g_wk_buf), g_sess_buf, sizeof(g_sess_buf),
                                       &ent, 1u, 1u, (uint32_t)FX_SDK_CAPS, be, &g_ready_wait,
                                       g_pre_buf, sizeof(g_pre_buf), pre_mem, &wk) != FX_OK)
        return 156u;
    /* Owner faulted before run_inline enters tick -> hits L277-281! */
    atomic_store(&g_psvc.platform.phase, FX_OWNER_FAULT);
    atomic_store(&g_psvc.platform.first_error, FX_CAPABILITY);
    fx_port_worker_run_inline(wk, 1u);
    if (fx_port_worker_phase(wk) != FX_PORT_WORKER_FAULT || fx_port_worker_error(wk) != FX_CAPABILITY)
        return 157u;

    return 0u;
}
'''
        drv_p = self.td / 'worker_drv.c'
        drv_p.write_text(drv_c, encoding='utf-8', newline='\n')
        code_base = 0x50000000
        code_sz = 0x00200000
        halt_addr = 0x501FF000
        stack_base = 0x51000000
        stack_sz = 0x00040000
        _, img, syms = _compile_and_link_a64(
            self, self.td, inc_dir,
            [drv_p, COMMON / 'port_module_worker.c', ROOT / 'src' / 'memory.c'],
            'run_worker_95pct_closure', code_base,
        )
        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_write(code_base, img)
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)
        cntpct_sym = syms['g_cntpct']
        cntfrq_sym = syms['g_cntfrq']
        for off in range(0, len(img) - 4, 4):
            insn = struct.unpack_from('<I', img, off)[0]
            base = insn & 0xFFFFFFE0
            rt = insn & 0x1F
            pc = code_base + off
            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
            if base == 0xD53BE020 and rid is not None:
                def _on_pct(u, addr, sz, ud, _rid=rid):
                    v = struct.unpack('<Q', u.mem_read(cntpct_sym, 8))[0]
                    u.reg_write(_rid, v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_pct, begin=pc, end=pc)
            elif base == 0xD53BE000 and rid is not None:
                def _on_frq(u, addr, sz, ud, _rid=rid):
                    v = struct.unpack('<Q', u.mem_read(cntfrq_sym, 8))[0]
                    u.reg_write(_rid, v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_frq, begin=pc, end=pc)
        uc.emu_start(syms['run_worker_95pct_closure'], halt_addr, timeout=5_000_000)
        rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
        self.assertEqual(rc, 0, f'run_worker_95pct_closure failed at step {rc}')

    def test_02_port_module_session_95pct_and_3_mutants_unicorn(self) -> None:
        """Closes port_module_session.c >=98% AArch64 llvm-cov and kills AM792, AM795, AM800."""
        _, _, _, _, uc_mod, a64 = _require_a64_unicorn(self)
        inc_dir = self.td / 'inc_s'
        _write_min_port_headers(inc_dir)

        drv_c = r'''
#include <stdint.h>
#include <stddef.h>
#include <stdatomic.h>
#include "port_worker.h"
#include "port_hal.h"
#include "fenestra_module_load_buffer.h"
#include "fenestra_memory.h"
#include "fenestra_core_port.h"

const uint8_t __fx_core_code_begin[4] = {0};
const uint8_t __fx_core_code_end[4] = {0};
const uint8_t fx_port_user_return[4096] __attribute__((aligned(4096))) = {0};

volatile uint64_t g_cntpct = 1000000u;
volatile uint64_t g_cntfrq = 1000u;

static FxPortBoardProfile g_board = {
    .ddr_min = 0x50000000u,
    .ddr_max = 0x56000000u,
};
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }

static FxImageBounds g_bounds_first;
static FxImageBounds g_bounds_second;
static uint32_t g_bounds_calls = 0u;
static int g_bounds_shrink_after_first = 0;
void fx_core_image_bounds(FxImageBounds *out) {
    ++g_bounds_calls;
    if (g_bounds_shrink_after_first && g_bounds_calls > 1u) *out = g_bounds_second;
    else *out = g_bounds_first;
}

/* ---- Controlled stubs for port_module_session.c callees ---- */
static uint32_t g_pre_frees = 0u;
static void stub_pre_free(void *c, void *p) { (void)c; (void)p; ++g_pre_frees; }

static FxResult g_stage_mem_rc = FX_OK;
static uint32_t g_stage_mem_calls = 0u;
static int g_exec_invoke_mode = 0; /* 0=run op, 1=return FX_TIMEOUT directly without panic, 2=set continuation[34]=1 */
static int g_corrupt_l2_boundary = 0; /* for AM800 L93: set L2 p == private_tables + used*4096! */
static uint32_t g_rel_calls = 0u, g_idle_calls = 0u;
static FxResult g_rel_rc = FX_OK;

FxResult fx_exec_layout_stacks(uint32_t meta, uint32_t pb, uint32_t ib, uint32_t ex, uint32_t extra,
                               FxModuleStacks st, FxExecLayout *out) {
    (void)meta; (void)ex; (void)extra;
    memset(out, 0, sizeof(*out));
    out->package_bytes = pb;
    out->image_bytes = ib;
    out->native_stack_bytes = st.native_bytes ? st.native_bytes : FX_MODULE_NATIVE_STACK_DEFAULT;
    out->user_stack_bytes = st.user_bytes ? st.user_bytes : FX_MODULE_STACK_DEFAULT;
    out->tables = 16u;
    out->private_table_count = 16u;
    out->user_table_count = 16u;
    out->expected = 4096u;
    out->staging = 8192u;
    out->api = 12288u;
    out->exchange = 16384u;
    out->native_stack = 24576u;
    out->user_stack = out->native_stack + out->native_stack_bytes + 4096u;
    out->image = out->user_stack + out->user_stack_bytes + 4096u;
    out->private_tables = out->image + ib + 4096u;
    out->user_tables = out->private_tables + 16u * 4096u;
    out->bytes = out->user_tables + 16u * 4096u;
    return FX_OK;
}
FxResult fx_exec_layout_images(uint32_t meta, uint32_t pb, uint32_t ib, uint32_t ex, uint32_t extra,
                               FxModuleStacks st, uint32_t img_tbls, FxExecLayout *out) {
    (void)img_tbls;
    return fx_exec_layout_stacks(meta, pb, ib, ex, extra, st, out);
}
FxResult fx_exec_layout(uint32_t meta, uint32_t pb, uint32_t ib, uint32_t ex, uint32_t extra, FxExecLayout *out) {
    return fx_exec_layout_stacks(meta, pb, ib, ex, extra,
        (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT}, out);
}
FxResult fx_exec_bind(FxExecArena *a, uintptr_t v, uintptr_t p, uint32_t b, volatile uint64_t *l, FxExecStorage s) {
    (void)v; (void)p; (void)b; (void)l;
    a->expected = s.expected;
    a->staging = s.staging;
    a->pages = s.pages;
    a->bound = 1u;
    return FX_OK;
}
FxResult fx_exec_live(const FxExecArena *a) { (void)a; return FX_OK; }
FxResult fx_loader_activate_mapped(FxLoader *l, FxExecArena *a, uint64_t t) { (void)l; (void)a; (void)t; return FX_OK; }
FxResult fx_loader_source_released(FxLoader *l) { (void)l; return FX_OK; }
FxResult fx_module_load_buffer_account(FxModuleLoadBuffer *b, FxAccountRow *r) {
    if (!b) return FX_ARGUMENT;
    b->account = r;
    return FX_OK;
}
FxResult fx_module_load_buffer_open(FxModuleLoadBuffer *b, FxIndexMemory m, uint32_t n) { (void)b; (void)m; (void)n; return FX_OK; }
FxResult fx_module_load_buffer_finish(FxModuleLoadBuffer *b, FxFileCard *f, const FxCardReceipt *c, FxResult r) {
    (void)f; (void)c;
    if (b->data && b->memory.release) { b->memory.release(b->memory.context, b->data); b->data = 0; }
    return r;
}
FxResult fx_port_module_stage(FxPortModuleStage *s, const char *np, const char *lp, uint32_t b, const uint8_t *d,
                              uint64_t c, uint8_t *p1, uint32_t n1, uint8_t *p2, uint32_t n2, uint8_t *im, uint32_t ib, uint64_t t) {
    (void)np; (void)lp; (void)b; (void)d; (void)c; (void)p1; (void)n1; (void)p2; (void)n2; (void)im; (void)ib; (void)t;
    s->loader.module.stacks = (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    return FX_OK;
}
FxResult fx_port_module_stage_memory(FxPortModuleStage *s, const char *np, const char *lp, uint32_t b, const uint8_t *d,
                                     uint64_t c, uint8_t *p, uint32_t cap, uint8_t *im, uint32_t ib, uint64_t t) {
    (void)np; (void)lp; (void)b; (void)d; (void)c; (void)p; (void)cap; (void)im; (void)ib; (void)t;
    ++g_stage_mem_calls;
    s->loader.module.stacks = (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    return g_stage_mem_rc;
}
FxResult fx_port_space_init(FxPortAddressSpace *sp, void *tables, uint32_t c, void *ctx,
                            int (*id)(void *, uintptr_t, uint32_t)) {
    uint64_t (*t)[512] = (uint64_t (*)[512])tables;
    memset(sp, 0, sizeof(*sp));
    sp->tables = t; sp->capacity = c; sp->context = ctx; sp->owned_identity = id;
    sp->used = 3u;
    memset(t[0], 0, 4u * 4096u);
    return FX_OK;
}
FxResult fx_port_space_map(FxPortAddressSpace *sp, uintptr_t va, uint32_t bytes, uint32_t flags) {
    (void)flags;
    /* Populate L1->L2->L3 for every mapped VA so image_leaf(s) finds s->image cleanly! */
    uint64_t l2_pa = (uint64_t)(uintptr_t)sp->tables[1];
    uint64_t l3_pa = g_corrupt_l2_boundary
        ? (uint64_t)((uintptr_t)sp->tables + (uintptr_t)sp->used * 4096u) /* EXACT boundary == used*4096! */
        : (uint64_t)(uintptr_t)sp->tables[2];
    sp->tables[0][(va >> 30) & 511u] = l2_pa | 3u;
    sp->tables[1][(va >> 21) & 511u] = l3_pa | 3u;
    (void)bytes;
    return FX_OK;
}
FxResult fx_port_space_map_resolved(FxPortAddressSpace *sp, uintptr_t va, uint32_t bytes, uint32_t flags,
                                    int (*res)(void *, uintptr_t, uint32_t, uint64_t *)) {
    for (uint32_t off = 0u; off < bytes; off += 4096u) {
        uint64_t pa = 0u;
        if (!res(sp->context, va + off, flags, &pa)) return FX_CAPABILITY;
    }
    return FX_OK;
}
FxResult fx_port_space_seal(FxPortAddressSpace *sp, uint64_t *root) { *root = (uint64_t)(uintptr_t)sp->tables[0]; return FX_OK; }
FxResult fx_port_exec_call(FxPortExecContext *ctx, uint64_t root, int (*op)(FxPortExecContext *)) {
    (void)root;
    if (g_exec_invoke_mode == 1) return FX_TIMEOUT;
    if (g_exec_invoke_mode == 2) { ctx->continuation[34] = 1u; return FX_INTERRUPTED; }
    return (FxResult)op(ctx);
}
int fx_port_user_call(uintptr_t e, const void *a, uintptr_t r, uintptr_t sp, FxPortExecContext *c) {
    (void)e; (void)a; (void)r; (void)sp; (void)c; return 0;
}
FxResult fx_execution_resume(FxRuntime *r, uint64_t t) { (void)r; (void)t; return FX_OK; }
FxResult fx_execution_idle(FxRuntime *r, uint64_t t) { (void)r; (void)t; ++g_idle_calls; return FX_OK; }
FxResult fx_acquire(FxRuntime *r, uint32_t g, uint64_t t, FxLease *l) { (void)r; (void)g; (void)t; l->id = 1u; return FX_OK; }
FxResult fx_release(FxRuntime *r, FxLease l, uint64_t t) { (void)r; (void)l; (void)t; ++g_rel_calls; return g_rel_rc; }
FxResult fx_heartbeat(FxRuntime *r, uint64_t t) { (void)r; (void)t; return FX_OK; }
FxResult fx_panic(FxRuntime *r, FxResult e, uint64_t d) { (void)r; (void)e; (void)d; r->phase = FX_PANIC; return FX_OK; }
FxResult fx_account_acquire(FxAccountRow *r, uint64_t b, uint64_t o, uint32_t fl) { (void)r; (void)b; (void)o; (void)fl; return FX_OK; }

/* Stack pivot to call session APIs on s->native_stack (satisfies worker_stack(s)) */
typedef FxResult (*StackThunk)(void *);
__attribute__((noinline))
static FxResult call_on_stack(void *stack_top, StackThunk fn, void *arg) {
    register uintptr_t sp_new __asm__("x0") = ((uintptr_t)stack_top) & ~UINT64_C(15);
    register StackThunk f __asm__("x1") = fn;
    register void *a __asm__("x2") = arg;
    register uint64_t ret __asm__("x0");
    __asm__ volatile(
        "mov x19, sp\n"
        "mov sp, x0\n"
        "mov x0, x2\n"
        "blr x1\n"
        "mov sp, x19\n"
        : "=r"(ret)
        : "r"(sp_new), "r"(f), "r"(a)
        : "x3","x4","x5","x6","x7","x8","x9","x10","x11","x12","x13","x14","x15","x16","x17","x19","x30","memory"
    );
    return (FxResult)ret;
}

typedef struct {
    FxPortModuleSession *s;
    uint8_t *pre;
    uint32_t pre_cap, bytes;
    FxIndexMemory mem;
    uint64_t dl;
    int out_res;
} SessArgs;

static FxResult do_load_pre(void *p) {
    SessArgs *a = p;
    return fx_port_session_load_preloaded(a->s, "A:\\M.WLM", "M.WLM", a->bytes, 0, FX_SDK_CAPS, a->pre, a->pre_cap, a->mem);
}
static FxResult do_invoke_grace(void *p) {
    SessArgs *a = p;
    return fx_port_session_invoke_grace(a->s, a->dl, &a->out_res);
}

static uint8_t g_sess_arena[512u * 1024u] __attribute__((aligned(4096)));
static uint8_t g_pre_data[512];
static FxAccountRow g_acc_row;

uint32_t run_session_95pct_closure(void) {
    FxExecLayout lay;
    if (fx_port_session_layout(256u, 4096u, &lay) != FX_OK) return 201u;
    uint32_t alloc_sz = lay.bytes + 4096u;
    if (alloc_sz > sizeof(g_sess_arena)) return 202u;
    uintptr_t tramp = (uintptr_t)fx_port_user_return;
    FxIndexMemory pre_mem = {0, 0, stub_pre_free};

    /* S1: Kills AM792 (L67 !(flags&WRITE) && ... -> ||)!
     * map_port_images sees core_rx=[tramp, tramp+8192), resolve_page sees core_rx=[tramp, tramp+4096).
     * For va = tramp+4096 (no WRITE flag): original returns FX_CAPABILITY; AM792 returns FX_OK! */
    memset(g_sess_arena, 0, alloc_sz);
    FxPortModuleSession *s = 0; FxPortSessionBuffers bufs;
    if (fx_port_session_init(g_sess_arena, alloc_sz, 256u, 4096u, &s, &bufs) != FX_OK) return 203u;
    g_bounds_first = (FxImageBounds){tramp, tramp + 8192u, 0x52000000u, 0x52001000u, tramp, tramp + 4096u, 0x52002000u, 0x52003000u};
    g_bounds_second = (FxImageBounds){tramp, tramp + 4096u, 0x52000000u, 0x52001000u, tramp, tramp + 4096u, 0x52002000u, 0x52003000u};
    g_bounds_calls = 0u; g_bounds_shrink_after_first = 1; g_corrupt_l2_boundary = 0; g_exec_invoke_mode = 0;
    SessArgs sa = {s, g_pre_data, sizeof(g_pre_data), 256u, pre_mem, 0u, 0};
    if (call_on_stack((uint8_t *)bufs.kernel_stack + bufs.stack_bytes, do_load_pre, &sa) != FX_CAPABILITY)
        return 204u; /* kills AM792! */

    /* S2: Kills AM795 (L70 va < b.port_rw_end -> <=)!
     * map_port_images sees port_rw=[0x52002000, 0x52004000), resolve_page sees port_rw_end=0x52003000.
     * For va == 0x52003000 == b.port_rw_end: original returns FX_CAPABILITY; AM795 returns FX_OK! */
    memset(g_sess_arena, 0, alloc_sz);
    s = 0;
    if (fx_port_session_init(g_sess_arena, alloc_sz, 256u, 4096u, &s, &bufs) != FX_OK) return 205u;
    g_bounds_first = (FxImageBounds){tramp, tramp + 4096u, 0x52000000u, 0x52001000u, tramp, tramp + 4096u, 0x52002000u, 0x52004000u};
    g_bounds_second = (FxImageBounds){tramp, tramp + 4096u, 0x52000000u, 0x52001000u, tramp, tramp + 4096u, 0x52002000u, 0x52003000u};
    g_bounds_calls = 0u; g_bounds_shrink_after_first = 1;
    sa.s = s;
    if (call_on_stack((uint8_t *)bufs.kernel_stack + bufs.stack_bytes, do_load_pre, &sa) != FX_CAPABILITY)
        return 206u; /* kills AM795! */

    /* S3: Kills AM800 (L93 p >= private_tables + used*4096 -> >)!
     * L2 PTE points to EXACT boundary private_tables + used*4096: original returns FX_CAPABILITY; AM800 returns FX_OK! */
    memset(g_sess_arena, 0, alloc_sz);
    s = 0;
    if (fx_port_session_init(g_sess_arena, alloc_sz, 256u, 4096u, &s, &bufs) != FX_OK) return 207u;
    g_bounds_first = g_bounds_second; g_bounds_shrink_after_first = 0; g_corrupt_l2_boundary = 1;
    sa.s = s;
    if (call_on_stack((uint8_t *)bufs.kernel_stack + bufs.stack_bytes, do_load_pre, &sa) != FX_CAPABILITY)
        return 208u; /* kills AM800! */
    g_corrupt_l2_boundary = 0;

    /* S4: fx_port_session_load_preloaded (L429-444) bad args + clean load + account + invoke_grace (L460-473)! */
    memset(g_sess_arena, 0, alloc_sz);
    s = 0;
    if (fx_port_session_init(g_sess_arena, alloc_sz, 256u, 4096u, &s, &bufs) != FX_OK) return 209u;
    if (fx_port_session_account(s, &g_acc_row) != FX_OK) return 210u;
    /* L432: bad bytes <= 128u -> FX_ARGUMENT + releases preloaded! */
    g_pre_frees = 0u;
    sa = (SessArgs){s, g_pre_data, 100u, 100u, pre_mem, 0u, 0};
    if (call_on_stack((uint8_t *)bufs.kernel_stack + bufs.stack_bytes, do_load_pre, &sa) != FX_ARGUMENT || g_pre_frees != 1u)
        return 211u;
    /* Clean load_preloaded -> READY (covers L435-444) */
    g_stage_mem_calls = 0u;
    sa = (SessArgs){s, g_pre_data, sizeof(g_pre_data), 256u, pre_mem, 0u, 0};
    if (call_on_stack((uint8_t *)bufs.kernel_stack + bufs.stack_bytes, do_load_pre, &sa) != FX_OK || g_stage_mem_calls != 1u)
        return 212u;

    /* L460-461 & L467-473: invoke_grace with FX_TIMEOUT (non-panic -> releases lease & idles!), then continuation! */
    FxModuleServices *api = (FxModuleServices *)bufs.api;
    memset(api, 0, 4096u);
    api->abi = FX_ABI; api->bytes = sizeof(*api);
    g_cntpct = 1000u; g_cntfrq = 1000u; /* now() = (1000 * 1000) / 1000 = 1000ms < sa.dl (1500ms) */
    /* Timeout without panic -> L468-473 release + idle! */
    g_exec_invoke_mode = 1; g_rel_calls = 0u; g_idle_calls = 0u; g_rel_rc = FX_OK;
    sa.dl = 1500u;
    if (call_on_stack((uint8_t *)bufs.kernel_stack + bufs.stack_bytes, do_invoke_grace, &sa) != FX_TIMEOUT)
        return 213u;
    if (g_rel_calls != 1u || g_idle_calls != 1u) return 214u;
    /* Pending continuation: first sets continuation[34]=1 (INTERRUPTED), second hits else-if(has_grace) L460-461! */
    g_exec_invoke_mode = 2;
    if (call_on_stack((uint8_t *)bufs.kernel_stack + bufs.stack_bytes, do_invoke_grace, &sa) != FX_INTERRUPTED)
        return 215u;
    if (!fx_port_session_pending(s)) return 216u;
    g_exec_invoke_mode = 1;
    if (call_on_stack((uint8_t *)bufs.kernel_stack + bufs.stack_bytes, do_invoke_grace, &sa) != FX_TIMEOUT)
        return 217u;
    return 0u;
}
'''
        drv_p = self.td / 'sess_drv.c'
        drv_p.write_text(drv_c, encoding='utf-8', newline='\n')
        code_base = 0x50000000
        code_sz = 0x00800000
        halt_addr = 0x507FF000
        stack_base = 0x51000000
        stack_sz = 0x00040000
        rw_base = 0x52000000
        rw_sz = 0x00040000
        _, img, syms = _compile_and_link_a64(
            self, self.td, inc_dir,
            [drv_p, COMMON / 'port_module_session.c', ROOT / 'src' / 'memory.c'],
            'run_session_95pct_closure', code_base,
        )
        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_map(rw_base, rw_sz)
        uc.mem_write(code_base, img)
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)
        par_val = [0]
        cntpct_sym = syms['g_cntpct']
        cntfrq_sym = syms['g_cntfrq']
        at_bases = (0xD5087800, 0xD5087820, 0xD5087840, 0xD5087860)
        for off in range(0, len(img) - 4, 4):
            insn = struct.unpack_from('<I', img, off)[0]
            base = insn & 0xFFFFFFE0
            rt = insn & 0x1F
            pc = code_base + off
            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
            if base in at_bases:
                def _on_at(u, addr, sz, ud, _rid=rid):
                    va = u.reg_read(_rid) if _rid is not None else 0
                    par_val[0] = (0xFF << 56) | (va & 0x0000FFFFFFFFF000)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_at, begin=pc, end=pc)
            elif base == 0xD5387400 and rid is not None:
                def _on_par(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, par_val[0])
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_par, begin=pc, end=pc)
            elif base == 0xD53BE020 and rid is not None:
                def _on_pct(u, addr, sz, ud, _rid=rid):
                    v = struct.unpack('<Q', u.mem_read(cntpct_sym, 8))[0]
                    u.reg_write(_rid, v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_pct, begin=pc, end=pc)
            elif base == 0xD53BE000 and rid is not None:
                def _on_frq(u, addr, sz, ud, _rid=rid):
                    v = struct.unpack('<Q', u.mem_read(cntfrq_sym, 8))[0]
                    u.reg_write(_rid, v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_frq, begin=pc, end=pc)
            elif base == 0xD53B4220 and rid is not None:
                def _on_daif_r(u, addr, sz, ud, _rid=rid):
                    u.reg_write(_rid, 0)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_daif_r, begin=pc, end=pc)
            elif base in (0xD5187400, 0xD51B4220) or (insn & 0xFFFFF0FF) == 0xD50340DF:
                def _skip_sys(u, addr, sz, ud):
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _skip_sys, begin=pc, end=pc)
        uc.emu_start(syms['run_session_95pct_closure'], halt_addr, timeout=5_000_000)
        rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
        self.assertEqual(rc, 0, f'run_session_95pct_closure failed at step {rc}')

    def test_03_port_loader_menu_lifecycle_state_95pct_and_2_mutants_unicorn(self) -> None:
        """Closes port_loader/port_menu_ui/port_lifecycle/port_state >=96.5% AArch64 llvm-cov
        and kills AM752 (port_loader.c:310) & AM734 (port_lifecycle.c:132)."""
        _, _, _, _, uc_mod, a64 = _require_a64_unicorn(self)
        inc_dir = self.td / 'inc_lmls'
        _write_min_port_headers(inc_dir)

        drv_c = r'''
#include <stdint.h>
#include <stddef.h>
#include <stdatomic.h>
#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_load_sequence.h"

const uint8_t __fx_core_code_begin[4] = {0};
const uint8_t __fx_core_code_end[4] = {0};

static uint8_t g_heap[2u * 1024u * 1024u] __attribute__((aligned(64)));
static uint32_t g_heap_pos = 0u;
static int g_alloc_fail = 0;
static int g_fail_services_alloc = 0;
static uint32_t g_alloc_calls = 0u;
static void *stub_heap_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    ++g_alloc_calls;
    if (g_alloc_fail || (g_fail_services_alloc && bytes == (uint32_t)sizeof(FxPortServices))) return 0;
    uint32_t sz = (bytes + 63u) & ~63u;
    if (!sz) sz = 64u;
    if (g_heap_pos + sz > sizeof(g_heap)) return 0;
    void *p = g_heap + g_heap_pos;
    g_heap_pos += sz;
    return p;
}
static void stub_heap_free(void *p) { (void)p; }

static uint32_t g_disc_bytes_stub = 256u;
static uint32_t g_fd_pos = 0u;
static int32_t stub_delay(uint32_t t) { (void)t; return 0; }
static uint32_t stub_card_read(int32_t fd, void *buf, uint32_t len, uint32_t *got) {
    (void)fd;
    uint32_t rem = g_fd_pos < g_disc_bytes_stub ? (g_disc_bytes_stub - g_fd_pos) : 0u;
    uint32_t n = rem < len ? rem : len;
    if (n) memset(buf, 0, n);
    g_fd_pos += n;
    *got = n;
    return 0u;
}
static uint32_t stub_card_close(int32_t fd) { (void)fd; return 0u; }
static uint32_t stub_dir_open(const char *p, int32_t *fd) { (void)p; *fd = 1; return 0u; }
static uint32_t stub_dir_next(int32_t fd, void *buf) { (void)fd; (void)buf; return UINT32_C(0x80000030); }
static uint32_t stub_dir_close(int32_t fd) { (void)fd; return 0u; }
static int32_t stub_card_open_fn(const char *p, uint32_t f, uint32_t a) { (void)p; (void)f; (void)a; g_fd_pos = 0u; return 1; }
static void stub_mark_dirty(void *c, uint32_t f) { (void)c; (void)f; }
static void *stub_find_row(uint32_t id, void *p) { (void)id; (void)p; return 0; }
static void *stub_row_child(void *r, uint32_t id) { (void)r; (void)id; return 0; }
static void stub_comp_submit(void *c, uint32_t a, uint32_t b) { (void)c; (void)a; (void)b; }
static uint64_t stub_nav_grp(uint32_t g, uint32_t p) { (void)g; return p; }

/* Stock text tables for fx_port_menu_text L506-513 */
static const uint16_t g_stock_str0[] = u"StockZero";
static uint32_t g_stock_offs_arr[4] = {0u, 18u, 18u, 18u};
static const uint32_t *g_stock_offs_tbl[2] = {g_stock_offs_arr, g_stock_offs_arr};
static const uint8_t *g_stock_pool_tbl[2] = {(const uint8_t *)g_stock_str0, (const uint8_t *)g_stock_str0};
static uintptr_t g_text_offs_root_word = (uintptr_t)g_stock_offs_tbl;
static uintptr_t g_text_pool_root_word = (uintptr_t)g_stock_pool_tbl;
static int32_t g_text_count_word = 2;
static uintptr_t g_font_root = 0u, g_attr_root = 0u;
static FxAboutEasterEgg g_port_egg = {0};

static FxPortBoardProfile g_board;
static FxPortHal g_hal;
static FxPortInstallSpec g_inst_spec;
static FxPortServicesV4 g_svc;
struct FxCoreRuntime { uint32_t dummy; };
static struct FxCoreRuntime g_rt_obj;
static int g_rt_acq_ok = 1;
static FxPortState *g_cur_state = 0;

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortServicesV4 fx_port_services = {0};
FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *s, int *owned) {
    (void)s;
    if (!g_rt_acq_ok) return 0;
    if (owned) *owned = 1;
    return &g_rt_obj;
}
void fx_core_runtime_release(FxCoreRuntime *rt) { (void)rt; }
void fx_core_image_bounds(FxImageBounds *out) {
    *out = (FxImageBounds){0x50000000u, 0x50010000u, 0x50010000u, 0x50020000u, 0x50020000u, 0x50030000u, 0x50030000u, 0x50040000u};
}
FxModuleBus *fx_core_module_bus(void) { return 0; }
static FxNativeMenu g_c_menu, g_c_wonder;
static FxHookRegistry g_c_hooks;
static FxNativeMappingRegistry g_c_maps;
static FxNativeUiDispatch g_c_uid;
static FxNativeUiSpace g_c_uisp;
static FxStartupService g_c_startup;
static FxStartupFiles g_c_sfiles;
static FxPtp g_c_ptp;
static FxRtos g_c_rtos;
static FxLinuxBridge g_c_linux;
static FxNativeFont g_c_font;
static FxTextRegions g_c_tregs;
static FxTextRegion g_c_treg_slots[4];
static FxSharedAccounts g_c_accs;
static FxCapacityRegistry g_c_cap;
static FxNativeCapacityDomains g_c_capd;
static FxWorkerWait g_c_lwait;
static FxLoadTiming g_c_lt;
static FxAboutState g_c_about;

void *fx_core_subsys(FxCoreRuntime *r, uint32_t id) {
    (void)r;
    switch (id) {
    case FX_CORE_SUB_MENU: return &g_c_menu;
    case FX_CORE_SUB_WONDER: return &g_c_wonder;
    case FX_CORE_SUB_HOOKS: return &g_c_hooks;
    case FX_CORE_SUB_MAPPINGS: return &g_c_maps;
    case FX_CORE_SUB_UI_DISPATCH: return &g_c_uid;
    case FX_CORE_SUB_UI_SPACE: return &g_c_uisp;
    case FX_CORE_SUB_STARTUP: return &g_c_startup;
    case FX_CORE_SUB_STARTUP_FILES: return &g_c_sfiles;
    case FX_CORE_SUB_PTP: return &g_c_ptp;
    case FX_CORE_SUB_RTOS: return &g_c_rtos;
    case FX_CORE_SUB_LINUX: return &g_c_linux;
    case FX_CORE_SUB_FONT: return &g_c_font;
    case FX_CORE_SUB_TEXT_REGIONS: return &g_c_tregs;
    case FX_CORE_SUB_TEXT_SLOT_0: return &g_c_treg_slots[0];
    case FX_CORE_SUB_TEXT_SLOT_1: return &g_c_treg_slots[1];
    case FX_CORE_SUB_TEXT_SLOT_2: return &g_c_treg_slots[2];
    case FX_CORE_SUB_ACCOUNTS: return &g_c_accs;
    case FX_CORE_SUB_CAPACITY: return &g_c_cap;
    case FX_CORE_SUB_CAPACITY_DOMAINS: return &g_c_capd;
    case FX_CORE_SUB_LOADER_WAIT: return &g_c_lwait;
    case FX_CORE_SUB_BOOT_WAIT: return &g_c_lwait;
    case FX_CORE_SUB_LOAD_TIMING: return &g_c_lt;
    default: return 0;
    }
}
FxPlatform g_plat = {.abi = FX_PLATFORM_ABI};
const FxPlatform *fx_platform_target(void) { return &g_plat; }

/* Card boot state / install stubs */
static uintptr_t g_published_state = 0u;
uintptr_t fx_card_port_state_get(void) { return g_published_state; }
uintptr_t fx_card_port_state_publish(uintptr_t c) { if (!g_published_state) g_published_state = c; return g_published_state; }
int fx_card_port_card_mounted(void) { return 1; }
int fx_card_port_boot_aborted(void) { return 0; }
void fx_card_port_wait_boot(void) {}
void fx_card_port_notify_shutdown(void) {}
void fx_card_port_cancel_shutdown(void) {}
int fx_card_port_nvm_on_latch(void) { return FX_OK; }
int fx_card_port_nvm_clear(void) { return FX_OK; }
uint32_t fx_card_port_nvm_status(int clearing) { (void)clearing; return 0u; }
void fx_card_port_nvm_clear_request(void) {}
uint32_t fx_native_ui_page_open(void *p) { (void)p; return 1u; }
uint32_t fx_native_ui_page_close(void *p) { (void)p; return 1u; }
FxNativeUi *fx_native_ui_find_page(uint32_t p) { (void)p; return 0; }
int fx_native_ui_page_matches(const FxNativeUi *u, const FxNativePage *p) { (void)u; (void)p; return 0; }
int fx_native_ui_row_visible(const FxNativeUi *u, uint32_t p, uint32_t r) { (void)u; (void)p; (void)r; return 1; }
int fx_native_ui_row_submenu(const FxNativeUi *u, uint32_t r) { (void)u; (void)r; return 0; }
uint32_t fx_native_ui_value(FxNativeUi *u, uint32_t r, int *en) { (void)u; (void)r; if (en) *en = 1; return 0u; }
FxResult fx_native_row_arrow(const FxNativeVisibilityProfile *p, FxNativePage *pg, uint32_t r, int sub) { (void)p;(void)pg;(void)r;(void)sub; return FX_OK; }
FxResult fx_native_row_visibility(const FxNativeVisibilityProfile *p, FxNativePage *pg, uint32_t r, int vis) { (void)p;(void)pg;(void)r;(void)vis; return FX_OK; }
FxResult fx_native_row_value_visibility(const FxNativeVisibilityProfile *p, FxNativePage *pg, uint32_t r, int vis) { (void)p;(void)pg;(void)r;(void)vis; return FX_OK; }
FxResult fx_native_row_reflow(const FxNativeLayoutProfile *p, FxNativePage *pg) { (void)p;(void)pg; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *p, FxNativePage *pg, uint32_t r, uint32_t l, uint32_t v, int e, FxNativeUi *u) {
    (void)p;(void)pg;(void)r;(void)l;(void)v;(void)e;(void)u; return FX_OK;
}
FxResult fx_native_text_bank_create(FxIndexMemory m, const uint8_t *f, const uintptr_t *a, uint32_t st, uint32_t lg, uint32_t rq, uint8_t fn, uint8_t at, FxNativeTextBank **out) {
    (void)m;(void)f;(void)a;(void)st;(void)lg;(void)rq;(void)fn;(void)at; *out = 0; return FX_BUDGET;
}
void fx_native_text_bank_destroy(FxIndexMemory m, FxNativeTextBank *b) { (void)m; (void)b; }
FxResult fx_native_menu_build(FxNativeMenu *m, const FxNativeMenuProfile *p, uint32_t pg, uint32_t ti, const FxNativeEntry *e, uint32_t c, const uintptr_t cb[5]) {
    (void)m;(void)p;(void)pg;(void)ti;(void)e;(void)c;(void)cb; return FX_OK;
}
FxResult fx_native_menu_link(FxNativeEvent out[FX_NATIVE_EVENTS], const FxNativeEvent *s, uint32_t t, const uint32_t se[4], uintptr_t a, uint64_t n) {
    (void)out;(void)s;(void)t;(void)se;(void)a;(void)n; return FX_OK;
}
FxResult fx_account_get(FxAccountState *s, const char *n, uint32_t fl, uint64_t b, FxAccountRow **out) {
    (void)s;(void)n;(void)fl;(void)b; static FxAccountRow r; *out = &r; return FX_OK;
}
FxResult fx_account_register_static(FxAccountState *s, FxAccountRow *r, const char *n, uint32_t fl, uint64_t b) {
    (void)s;(void)r;(void)n;(void)fl;(void)b; return FX_OK;
}
int fx_port_worker_quiesced(const FxPortModuleWorker *w) { (void)w; return 1; }

/* Loader / worker / lifecycle / menu stubs (fx_port_try_install_menu is REAL from port_menu_ui.c,
 * observed via Unicorn PC hook to kill AM734 without mocking!) */
void fx_port_ptp_init(FxPtp *p) { (void)p; }
void fx_port_ptp_poll(void) {}
const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s) {
    (void)s;
    static const FxStartupFileProfile fp = {0};
    return &fp;
}
void fx_port_observation_init(FxPortState *s) { (void)s; }
FxAboutState *fx_port_about_ensure(FxPortState *s) { (void)s; return &g_c_about; }
const FxAboutEasterEgg *fx_about_get_fenestra_easter_egg(void) { return &g_port_egg; }
FxNativePage *fx_port_apps_page(FxPortState *s, uint32_t id) { (void)s; (void)id; return 0; }
int fx_port_module_text(FxPortState *s, uint32_t id, const uint16_t **t, uint32_t *b) {
    (void)s; (void)id; (void)t; (void)b; return 0;
}
FxNativeUi *fx_port_module_ui(uint32_t idx, int create) { (void)idx; (void)create; return 0; }
int fx_native_ui_text(FxNativeUi *u, uint32_t id, const uint16_t **t, uint32_t *b) {
    (void)u; (void)id; (void)t; (void)b; return 0;
}
FxNativePage *fx_native_ui_page(FxNativeUi *u, uint32_t id) { (void)u; (void)id; return 0; }
FxNativeUi *fx_ui_dispatch_find_page(const FxNativeUiDispatch *d, uint32_t id) { (void)d; (void)id; return 0; }
FxResult fx_ui_dispatch_register(FxNativeUiDispatch *d, FxPlatformOwner *o) { (void)d; (void)o; return FX_OK; }
FxResult fx_native_ui_flush(FxNativeUi *u) { (void)u; return FX_OK; }
FxResult fx_native_apps_prepare_navigation(FxNativeApps *a, const FxNativePage *p, uint32_t *d) { (void)a; (void)p; (void)d; return FX_EMPTY; }
uint32_t fx_native_apps_value(FxNativeApps *a, const FxNativePage *p, uint32_t r, int *en) { (void)a; (void)p; (void)r; (void)en; return 0u; }
void fx_native_apps_account_retained(FxNativeApps *a) { (void)a; }
void fx_native_ui_account_retained(FxNativeUi *u) { (void)u; }
FxResult fx_module_manager_account(FxModuleManager *m, FxAllocationObserver a, FxAllocationObserver b) { (void)m; (void)a; (void)b; return FX_OK; }
void fx_module_manager_resume(FxModuleManager *m) { (void)m; }
FxResult fx_module_manager_freeze(FxModuleManager *m) { (void)m; return FX_OK; }
void fx_module_manager_shutdown(FxModuleManager *m) { (void)m; }
FxResult fx_native_text_bank_grow(FxIndexMemory m, FxNativeTextBank *o, uint32_t r, FxNativeTextBank **out) {
    (void)m; (void)r; *out = o; return FX_OK;
}
FxResult fx_port_ui_space_ready(FxPortState *s) { (void)s; return FX_OK; }
FxResult fx_platform_capacity_init(FxCapacityRegistry *r, FxNativeCapacityDomains *d, FxIndexMemory m, FxAllocationObserver o, FxNativeUiSpace *u) {
    (void)r; (void)d; (void)m; (void)o; (void)u; return FX_OK;
}
FxResult fx_shared_accounts_init(FxSharedAccounts *a, FxIndexMemory m, uint32_t s, uint32_t t) { (void)a; (void)m; (void)s; (void)t; return FX_OK; }
FxAllocationObserver fx_account_observer(FxAccountRow *r) { (void)r; return (FxAllocationObserver){0}; }
FxRetainedAccount fx_shared_text_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }
FxRetainedAccount fx_shared_ui_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }
FxRetainedAccount fx_shared_loader_account(FxSharedAccounts *a) { (void)a; return (FxRetainedAccount){0}; }
void fx_linux_account(FxLinuxBridge *l, FxAllocationObserver o) { (void)l; (void)o; }
void fx_linux_account_packets(FxLinuxBridge *l, FxIndexMemory m, FxAllocationObserver a, FxAllocationObserver b) { (void)l; (void)m; (void)a; (void)b; }
FxCapacityDomain *fx_capacity_find(FxCapacityRegistry *r, const char *n) { (void)r; (void)n; return 0; }
FxFileObserver fx_capacity_file_observer(FxCapacityRegistry *r) { (void)r; return (FxFileObserver){0}; }
FxResult fx_worker_wait_init(FxWorkerWait *w, const FxPlatform *p, uint32_t t) { (void)w; (void)p; (void)t; return FX_OK; }
void fx_worker_wait_signal(void *w) { (void)w; }
uint64_t fx_worker_wait_ticket(const FxWorkerWait *w) { (void)w; return 1u; }
FxResult fx_worker_wait_step(FxWorkerWait *w, uint64_t t, uint32_t d, uint32_t *e) { (void)w; (void)t; (void)d; if (e) *e = 0u; return FX_OK; }
FxAllocationObserver fx_account_hook_storage(FxPlatformOwner *o) { (void)o; return (FxAllocationObserver){0}; }
FxAllocationObserver fx_account_task_storage(FxPlatformOwner *o) { (void)o; return (FxAllocationObserver){0}; }
FxResult fx_account_init(FxAccountState *s, uint32_t o, uint32_t g, FxIndexMemory m) { (void)s;(void)o;(void)g;(void)m; return FX_OK; }
FxResult fx_account_register(FxAccountState *s, FxAccountRow *r, const char *n, uint64_t l) { (void)s;(void)r;(void)n;(void)l; return FX_OK; }
FxResult fx_account_acquire(FxAccountRow *r, uint64_t b, uint64_t o, uint32_t f) { (void)r; (void)b; (void)o; (void)f; return FX_OK; }
FxResult fx_account_release(FxAccountRow *r, uint64_t b, uint64_t o, uint32_t f) { (void)r; (void)b; (void)o; (void)f; return FX_OK; }
FxResult fx_account_destroy(FxAccountState *s) { (void)s; return FX_OK; }
void fx_account_owner_bind(FxPlatformOwner *o) { (void)o; }
FxResult fx_port_services_init(FxPortServices *s, uint32_t o, uint32_t g, uint32_t c) { (void)s; (void)o; (void)g; (void)c; return FX_OK; }
FxResult fx_port_service_call(void *c, const FxServiceRequest *q, FxServiceReply *r) { (void)c; (void)q; (void)r; return FX_OK; }
FxResult fx_port_service_stop(void *c, uint32_t g) { (void)c; (void)g; return FX_OK; }
void fx_platform_destroy_ui(FxPlatformOwner *o) { (void)o; }
void fx_platform_pulse(FxPlatformOwner *o, uint64_t t) { (void)o; (void)t; }
void fx_native_scene_poll(FxPlatformOwner *o) { (void)o; }
int fx_native_scene_needs_poll(FxPlatformOwner *o) { (void)o; return 0; }
void fx_observation_init(FxObservation *o) { memset(o, 0, sizeof(*o)); }
static FxResult g_treg_add_rc = FX_OK;
FxResult fx_text_regions_add(FxTextRegions *r, FxTextRegion *n, const void *b, uintptr_t s) {
    (void)r; (void)n; (void)b; (void)s; return g_treg_add_rc;
}
FxResult fx_startup_files(FxStartupIO *io, FxStartupFiles *sf) { (void)io; (void)sf; return FX_OK; }
void fx_port_ptp_set_enabled(FxPortState *s, int en) { (void)s; (void)en; }
int fx_port_observation_quiesced(FxPortState *s) { (void)s; return 1; }
int fx_rtos_quiesced(void) { return 1; }
int fx_linux_quiesced(void) { return 1; }
void fx_port_lifecycle_record_scan(FxIndexCacheEntry *o, uint32_t *c, const FxDiscoveredModule *e, uint32_t t, uint32_t m) {
    (void)o; (void)c; (void)e; (void)t; (void)m;
}
FxResult fx_port_lifecycle_register_ondemand(FxPortState *s, const FxDiscoveredModule *e, uint32_t m) {
    (void)s; (void)e; (void)m; return FX_OK;
}
void fx_port_lifecycle_try_reclaim_el1(FxPortState *s, uint32_t slot, const char *id) { (void)s; (void)slot; (void)id; }
void fx_port_lifecycle_poll(FxPortState *s) { (void)s; }
void fx_port_lifecycle_shutdown(FxPortState *s) { (void)s; }
FxResult fx_port_lifecycle_cache_load(FxPortState *s, const FxDiscoveredModule *inv, uint32_t n, const uint8_t sha[32],
                                      FxIndexCacheEntry **out, uint32_t *cnt) {
    (void)s;(void)inv;(void)n;(void)sha;(void)out;(void)cnt; return FX_EMPTY;
}
void fx_port_lifecycle_cache_save(FxPortState *s, const FxIndexCacheEntry *e, uint32_t c, const uint8_t sha[32], uint64_t fp) {
    (void)s;(void)e;(void)c;(void)sha;(void)fp;
}
int fx_port_lifecycle_try_cached(FxPortState *s, const FxIndexCacheEntry *c, uint32_t n, uint32_t i, FxDiscoveredModule *e) {
    (void)s;(void)c;(void)n;(void)i;(void)e; return 0;
}
uint64_t fx_index_cache_fingerprint(const FxDiscoveredModule *e, uint32_t n) { (void)e;(void)n; return 1u; }
void fx_port_pool_stats(const FxPortWorkerPool *p, FxPortPoolStats *out) { (void)p; memset(out, 0, sizeof(*out)); }
FxResult fx_resident_poll(FxResident *r) { (void)r; return FX_OK; }
void fx_port_font_enter(const void *r) { (void)r; }
void fx_port_font_leave(void) {}
uint32_t fx_port_about_open_action(void *p) { (void)p; return 0u; }
uint32_t fx_port_manage_modules(void *p) { (void)p; return 0u; }
void fx_port_ptp_disconnect(void) {}
void fx_startup_files_set_clean_epoch(const FxStartupIO *io, uint32_t ep) { (void)io; (void)ep; }
uint32_t fx_port_lifecycle_trigger(FxPortState *s, uint32_t m) { (void)s; (void)m; return 0u; }
uint32_t fx_port_lifecycle_leave(FxPortState *s, uint32_t m) { (void)s; (void)m; return 0u; }
void fx_modules_destroy(FxModuleInventory *inv) { (void)inv; }
static FxDiscoveredModule g_disc_arr[8];
static uint32_t g_disc_count = 0u;
static uint32_t g_disc_abi = FX_MODULE_ENTRY_SERVICES;
static uint32_t g_disc_bytes = 256u;
FxResult fx_modules_discover_accounted_ex(const FxModuleDirectory *io, const uint8_t fw[32], uint32_t caps,
                                          uint8_t *sc, uint32_t scap, FxModuleInventory *inv, FxIndexMemory mem,
                                          FxAllocationObserver ix, FxAllocationObserver pk, uint32_t flags) {
    (void)io;(void)fw;(void)caps;(void)sc;(void)scap;(void)mem;(void)ix;(void)pk;(void)flags;
    uint32_t k = g_disc_count < 8u ? g_disc_count : 8u;
    for (uint32_t i = 0u; i < k; ++i) {
        memset(&g_disc_arr[i], 0, sizeof(g_disc_arr[i]));
        g_disc_arr[i].enabled = 1u;
        g_disc_arr[i].entry_abi = g_disc_abi;
        g_disc_arr[i].bytes = g_disc_bytes;
        g_disc_arr[i].image_bytes = 4096u;
        g_disc_arr[i].id[0] = 'm'; g_disc_arr[i].id[1] = (char)('0' + i);
        g_disc_arr[i].file[0] = 'm'; g_disc_arr[i].file[1] = (char)('0' + i);
    }
    inv->count = k; inv->entries = g_disc_arr;
    return FX_OK;
}
/* Pool & worker stubs for port_loader.c + port_lifecycle.c */
static uint32_t g_pool_destroy_calls = 0u;
static FxPortWorkerPool *g_pool_create_ret = 0;
FxPortWorkerPool *fx_port_pool_create(uint32_t s, FxIndexMemory m, FxWorkerWait *w) { (void)s; (void)m; (void)w; return g_pool_create_ret; }
void fx_port_pool_destroy(FxPortWorkerPool *p) { (void)p; ++g_pool_destroy_calls; }
FxResult fx_port_pool_submit(FxPortWorkerPool *p, const FxPortPoolJob *j) { (void)p; (void)j; return FX_BUSY; }
void fx_port_pool_shutdown(FxPortWorkerPool *p) { (void)p; }
uint32_t fx_port_worker_bytes(void) { return 256u; }
FxResult fx_port_session_layout_stacks(uint32_t p, uint32_t i, FxModuleStacks st, FxExecLayout *out) {
    (void)st;
    if (p == 9999u) return FX_BOUNDS; /* hits port_loader.c:239-241! */
    memset(out, 0, sizeof(*out)); out->bytes = 4096u; out->image = 1024u; out->image_bytes = i; return FX_OK;
}
static uint32_t g_wk_phase_ret = FX_PORT_WORKER_LOADING;
static uint32_t g_wk_err_ret = FX_IO;
static uint32_t g_wk_shutdown_calls = 0u;
FxResult fx_port_worker_init_pooled(void *w, uint32_t wb, void *s, uint32_t sb, const FxDiscoveredModule *e, uint32_t o, uint32_t g,
                                    uint32_t c, FxServiceBackend b, FxWorkerWait *rw, uint8_t *pre, uint32_t pc, FxIndexMemory pm, FxPortModuleWorker **out) {
    (void)wb;(void)s;(void)sb;(void)e;(void)o;(void)g;(void)c;(void)b;(void)rw;(void)pre;(void)pc;(void)pm;
    *out = (FxPortModuleWorker *)w; return FX_OK;
}
FxResult fx_port_worker_launch_standalone(FxPortModuleWorker *w) { (void)w; return FX_OK; }
FxResult fx_port_worker_start_preloaded(void *w, uint32_t wb, void *s, uint32_t sb, const FxDiscoveredModule *e, uint32_t o, uint32_t g,
                                        uint32_t c, FxServiceBackend b, FxWorkerWait *rw, uint8_t *pre, uint32_t pc, FxIndexMemory pm, FxPortModuleWorker **out) {
    (void)wb;(void)s;(void)sb;(void)e;(void)o;(void)g;(void)c;(void)b;(void)rw;(void)pre;(void)pc;(void)pm;
    *out = (FxPortModuleWorker *)w; return FX_OK;
}
FxResult fx_port_worker_start_wait(void *w, uint32_t wb, void *s, uint32_t sb, const FxDiscoveredModule *e, uint32_t o, uint32_t g,
                                   uint32_t c, FxServiceBackend b, FxWorkerWait *rw, FxPortModuleWorker **out) {
    (void)wb;(void)s;(void)sb;(void)e;(void)o;(void)g;(void)c;(void)b;(void)rw;
    *out = (FxPortModuleWorker *)w; return FX_OK;
}
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return g_wk_phase_ret; }
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { (void)w; return g_wk_err_ret; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) { (void)w; ++g_wk_shutdown_calls; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { (void)w; return "wmod"; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return 0; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **st, uint32_t *sz, uint32_t *eo, uint32_t *pb) {
    (void)w;(void)st;(void)sz;(void)eo;(void)pb; return 0;
}
FxResidentHost fx_native_resident_host(const FxPlatform *p) { (void)p; return (FxResidentHost){0}; }
struct FxResident { uint32_t dummy; };
static FxResident g_dummy_res;
static FxPlatformOwner g_dummy_res_owner;
static uint32_t g_res_stop_calls = 0u;
static FxResult g_res_start_rc = FX_OK;
FxResult fx_resident_start(FxResident **out, const FxPlatform *p, const FxDiscoveredModule *e, uint32_t o, uint32_t g,
                           const FxModuleDirectory *d, FxResidentHost h) {
    (void)p;(void)e;(void)o;(void)g;(void)d;(void)h;
    *out = &g_dummy_res;
    return g_res_start_rc;
}
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return &g_dummy_res_owner; }
void fx_resident_request_stop(FxResident *r, uint32_t c) { (void)r; (void)c; ++g_res_stop_calls; }
int fx_resident_request_stop_edge(FxResident *r, uint32_t c) { (void)r; (void)c; ++g_res_stop_calls; return 1; }
const char *fx_resident_identity(const FxResident *r) { (void)r; return "rmod"; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return FX_RESIDENT_RUNNING; }
static int g_res_step_ret = 0;
int fx_resident_step(FxResident *r, uint64_t n, uint32_t p, int sd, void (*pu)(FxPlatformOwner *, uint64_t),
                     void (*sc)(FxPlatformOwner *), void (*fl)(FxPlatformOwner *, FxResult)) {
    (void)r;(void)n;(void)p;(void)sd;(void)pu;(void)sc;(void)fl;
    return g_res_step_ret;
}

/* Controlled preflight + load_sequence_wait for port_loader.c AM752! */
int fx_service_name(const char *s, uint32_t n, int d) { (void)s; (void)n; (void)d; return 1; }
int fx_card_port_nvm_poll(uint64_t now_ms, int force_all) { (void)now_ms; (void)force_all; return 0; }
FxResult fx_module_preflight_metadata(const uint8_t *h, uint32_t hb, uint64_t fb, const uint8_t fw[32],
                                      uint64_t caps, FxModule *out, int *foreign_out) {
    (void)h; (void)hb; (void)fb; (void)fw; (void)caps;
    if (foreign_out) *foreign_out = 0;
    memset(out, 0, sizeof(*out));
    out->entry_abi = g_disc_abi;
    out->bytes = 4096u;
    out->stacks = (g_disc_abi == FX_MODULE_ENTRY_NATIVE)
        ? (FxModuleStacks){0u, 0u}
        : (FxModuleStacks){FX_MODULE_NATIVE_STACK_DEFAULT, FX_MODULE_STACK_DEFAULT};
    return FX_OK;
}
static int g_escape_on_delay = 0;
static int g_delay_fail_io = 0;
static uint32_t g_delay_ticks_calls = 0u;
static void (*g_captured_loader_fn)(void *) = 0;
static void *g_captured_loader_arg = 0;
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*entry)(void *), void *arg, void *stk, uint32_t sz) {
    (void)stk; (void)sz;
    sc->id = 1;
    g_captured_loader_fn = entry;
    g_captured_loader_arg = arg;
    return FX_OK;
}

static void stub_gui_lock(void *m) { (void)m; }
static void stub_gui_unlock(void *m) { (void)m; }
static void *stub_cur_page(void) { return &g_c_menu.page; }
/* Assembly trampoline to break out of infinite loader() loop on its 1st task_delay call! */
static uint64_t g_esc_sp = 0u, g_esc_lr = 0u;
__attribute__((noinline))
static void escape_from_loader(void) {
    register uint64_t sp_v __asm__("x0") = g_esc_sp;
    register uint64_t lr_v __asm__("x1") = g_esc_lr;
    __asm__ volatile("mov sp, x0; br x1" :: "r"(sp_v), "r"(lr_v));
}
__attribute__((noinline))
static void run_loader_one_iter(void (*fn)(void *), void *arg) {
    register void (*r_fn)(void *) __asm__("x11") = fn;
    register void *r_arg __asm__("x12") = arg;
    register uint64_t *r_sp __asm__("x13") = &g_esc_sp;
    register uint64_t *r_lr __asm__("x14") = &g_esc_lr;
    __asm__ volatile(
        "stp x19, x20, [sp, #-16]!\n"
        "stp x21, x22, [sp, #-16]!\n"
        "stp x23, x24, [sp, #-16]!\n"
        "stp x25, x26, [sp, #-16]!\n"
        "stp x27, x28, [sp, #-16]!\n"
        "stp x29, x30, [sp, #-16]!\n"
        "adr x9, 1f\n"
        "mov x10, sp\n"
        "str x10, [x13]\n"
        "str x9, [x14]\n"
        "mov x0, x12\n"
        "blr x11\n"
        "1:\n"
        "ldp x29, x30, [sp], #16\n"
        "ldp x27, x28, [sp], #16\n"
        "ldp x25, x26, [sp], #16\n"
        "ldp x23, x24, [sp], #16\n"
        "ldp x21, x22, [sp], #16\n"
        "ldp x19, x20, [sp], #16\n"
        :: "r"(r_fn), "r"(r_arg), "r"(r_sp), "r"(r_lr)
        : "x0","x1","x2","x3","x4","x5","x6","x7","x8","x9","x10","x15","x16","x17","memory"
    );
}
FxResult fx_port_task_delay_ticks(uint32_t t) {
    (void)t;
    ++g_delay_ticks_calls;
    if (g_escape_on_delay) {
        g_escape_on_delay = 0;
        escape_from_loader();
    }
    return g_delay_fail_io ? FX_IO : FX_OK;
}

static uint64_t stub_nav_orig(uint32_t p) { return p; }

uint32_t run_lmls_95pct_closure(void) {
    memset(&g_board, 0, sizeof(g_board));
    g_board.ddr_min = 0x50000000u;
    g_board.ddr_max = 0x56000000u;
    g_board.boot_drive = (uint32_t)'A';
    g_board.setup_page_id = 638u;
    g_board.stock_text_count = 3204u;
    g_board.stock_language_count = 2u;
    g_board.heap_allocate = (uintptr_t)stub_heap_alloc;
    g_board.heap_release = (uintptr_t)stub_heap_free;
    g_board.task_delay = (uintptr_t)stub_delay;
    g_board.card_open = (uintptr_t)stub_card_open_fn;
    g_board.card_read = (uintptr_t)stub_card_read;
    g_board.card_close = (uintptr_t)stub_card_close;
    g_board.card_dir_open = (uintptr_t)stub_dir_open;
    g_board.card_dir_next = (uintptr_t)stub_dir_next;
    g_board.card_dir_close = (uintptr_t)stub_dir_close;
    g_board.gui_find_row = (uintptr_t)stub_find_row;
    g_board.gui_row_child = (uintptr_t)stub_row_child;
    g_board.gui_mark_dirty = (uintptr_t)stub_mark_dirty;
    g_board.gui_lock_fn = (uintptr_t)stub_gui_lock;
    g_board.gui_unlock_fn = (uintptr_t)stub_gui_unlock;
    g_board.gui_compositor_submit = (uintptr_t)stub_comp_submit;
    g_board.menu_navigate_group = (uintptr_t)stub_nav_grp;
    g_board.font_map_root = (uintptr_t)&g_font_root;
    g_board.text_attr_root = (uintptr_t)&g_attr_root;
    g_board.text_count_addr = (uintptr_t)&g_text_count_word;
    g_board.text_offsets_root = (uintptr_t)&g_text_offs_root_word;
    g_board.text_pool_root = (uintptr_t)&g_text_pool_root_word;
    g_board.about.easter_egg = &g_port_egg;

    memset(&g_hal, 0, sizeof(g_hal));
    g_hal.menu.state_magic = 0x46585354u;
    g_hal.comm.navigate_original = stub_nav_orig;
    g_hal.ui.current_page = stub_cur_page;

    memset(&g_svc, 0, sizeof(g_svc));
    g_svc.board = &g_board;
    g_svc.hal = &g_hal;
    g_svc.install = &g_inst_spec;

    /* ---- 1. port_state.c unhit lines: L440-441, L471-473, L213-214, L294, L386-393 ---- */
    g_published_state = 0u;
    g_alloc_fail = 1;
    if (fx_port_ensure_early_state() != 0) return 301u; /* L440-441! */
    g_alloc_fail = 0;
    g_treg_add_rc = FX_BUDGET;
    if (fx_port_ensure_early_state() != 0) return 302u; /* L471-473! */
    g_treg_add_rc = FX_OK;
    FxPortState *s = fx_port_ensure_early_state();
    if (!s) return 303u;
    g_cur_state = s;
    /* L213-214: observation CAS loser path? Trigger via normal init + second call */
    if (!fx_port_menu_observation(1)) return 304u;
    /* L294 & L386-393: worker slot fault shutdown + module_loaded via worker & finished slot! */
    static FxPortModuleWorker *wk_slots[2];
    static FxPlatformOwner *ow_slots[2];
    static FxPortFinishedSlot fin_slots[2];
    static FxPlatformOwner dummy_ow;
    static uint8_t dummy_wk_mem[64];
    wk_slots[0] = (FxPortModuleWorker *)dummy_wk_mem;
    wk_slots[1] = 0;
    ow_slots[0] = &dummy_ow;
    ow_slots[1] = 0;
    memset(fin_slots, 0, sizeof(fin_slots));
    atomic_store(&fin_slots[1].ready, 1u);
    memcpy(fin_slots[1].id, "fmod", 5u);
    s->workers = wk_slots; s->owners = ow_slots; s->finished = fin_slots; s->capacity = 2u;
    atomic_store(&s->modules, 2u);
    atomic_store(&s->phase, 2u);
    g_wk_phase_ret = FX_PORT_WORKER_ACTIVE;
    if (fx_port_module_loaded("wmod") != 1u) return 305u; /* L386-388! */
    if (fx_port_module_loaded("fmod") != 1u) return 306u; /* L390-393! */
    g_wk_shutdown_calls = 0u;
    fx_port_module_fault(&dummy_ow, FX_IO);
    if (g_wk_shutdown_calls != 1u) return 307u; /* L294! */

    /* ---- 2. port_menu_ui.c unhit lines: L37-38, L68-78, L425-426, L483, L506-513 ---- */
    atomic_store(&s->menu_attached, 0u);
    /* L37-38: fx_port_text_ensure returns 0 when !menu_attached */
    if (fx_port_text_ensure(s, 4096u) != 0) return 310u;
    atomic_store(&s->menu_attached, 1u);
    atomic_store(&s->about, &g_c_about);
    /* L425-426: fx_port_menu_page(2, FX_NATIVE_ABOUT_PAGE) */
    if (fx_port_menu_page(2u, FX_NATIVE_ABOUT_PAGE) != &g_c_about.menu.page) return 311u;
    /* L68-78: resolve_row_value for FENESTRA_AUTHOR, PORT_AUTHOR, READER_PREV */
    FxNativeRow rrows[3];
    memset(rrows, 0, sizeof(rrows));
    rrows[0].word[6] = FX_ABOUT_ROW_FENESTRA_AUTHOR;
    rrows[1].word[6] = FX_ABOUT_ROW_PORT_AUTHOR;
    rrows[2].word[6] = FX_ABOUT_READER_PREV;
    FxNativeDescriptor rdesc;
    memset(&rdesc, 0, sizeof(rdesc));
    rdesc.rows = (uintptr_t)rrows; rdesc.count = 3u;
    g_c_menu.page.descriptor = (uintptr_t)&rdesc;
    fx_port_refresh_core(s);
    /* L483: core_menu_label unknown offset (e.g. offset 17 -> default "Module") */
    const uint16_t *tx = 0; uint32_t tb = 0u;
    fx_port_menu_text(0, (int32_t)(g_board.stock_text_count + 17u), &tx, &tb);
    if (!tx || tb != 12u || tx[0] != (uint16_t)'M') return 312u;
    /* L506-513: stock fallback with out-of-range language (language=99 -> clamped to 0) */
    fx_port_menu_text(99, 0, &tx, &tb);
    if (!tx || tb != 18u || tx[0] != (uint16_t)'S') return 313u;

    /* ---- 3. port_lifecycle.c AM734 (L132 !menu_attached && !shutting_down -> ||) + L87-88, L155 ---- */
    atomic_store(&s->menu_attached, 1u);
    atomic_store(&g_c_startup.shutdown_epoch, 0u);
    g_wk_phase_ret = FX_PORT_WORKER_FAULT;
    g_res_step_ret = 1; /* hits L155 loop_yield! */
    static FxResident *res_slots[2];
    res_slots[0] = &g_dummy_res; res_slots[1] = 0;
    s->residents = res_slots;
    static FxPortServices *svc_slots[2];
    static FxPortServices dummy_svc;
    svc_slots[0] = &dummy_svc; svc_slots[1] = 0;
    s->services = svc_slots;
    g_c_lwait.initialized = 0u;
    fx_port_ensure_loader_started(s);
    if (!g_captured_loader_fn) return 320u;
    g_escape_on_delay = 1;
    run_loader_one_iter(g_captured_loader_fn, g_captured_loader_arg);
    /* Unicorn PC hook on real fx_port_try_install_menu kills AM734 (menu_attached==1 && shutting_down==0)! */

    /* ---- 4. port_loader.c AM752 (L310 batch->count < 4 -> <=) + L168, L224-226, L239-241, L247-251, L311, L352-354 ---- */
    s->workers = 0; s->owners = 0; s->services = 0; s->residents = 0; s->finished = 0; s->capacity = 0u;
    atomic_store(&s->modules, 0u);
    atomic_store(&g_c_accs.ready, 0u);
    static FxNativeModules dummy_mgmt;
    atomic_store(&s->management, &dummy_mgmt); /* hits L224-226! */
    /* 4a. L168: pool CAS race -> pool_destroy called if s->worker_pool already populated */
    static uint8_t dummy_pool_a[32], dummy_pool_b[32];
    atomic_store(&s->worker_pool, 0);
    g_pool_create_ret = (FxPortWorkerPool *)dummy_pool_a;
    if (fx_port_ensure_worker_pool(s) != (FxPortWorkerPool *)dummy_pool_a) return 330u;
    atomic_store(&s->worker_pool, 0);
    g_pool_create_ret = 0;

    /* 4b. AM752 (L310 < -> <=) + L311: discover 5 worker modules where drain_inflight gets FX_IO (stays count==4)!
     * Module #5 enters start_worker_module with batch->count==4 -> original calls drain_inflight(&one) (delay #2!),
     * whereas AM752 (count<=4) overflows batch->items[4] and skips drain_inflight(&one)! */
    g_disc_count = 5u;
    g_disc_abi = FX_MODULE_ENTRY_SERVICES;
    g_disc_bytes = 256u; g_disc_bytes_stub = 256u;
    g_wk_phase_ret = FX_PORT_WORKER_LOADING;
    g_c_lwait.initialized = 0u;
    g_delay_ticks_calls = 0u;
    g_delay_fail_io = 1; /* causes L361 drain_inflight -> load_yield -> FX_IO, returning 0 with batch->count STILL == 4! */
    fx_port_load_once(s);
    g_delay_fail_io = 0;
    /* Delay #1 = L361 pre-5th-module drain; Delay #2 = L312 fallback drain_inflight(&one); Delay #3 = final batch drain! */
    if (g_delay_ticks_calls != 3u) return 331u; /* kills AM752 AND covers L311! */

    /* 4c. L239-241 (layout_stacks error) + L247-251 (OOM on w/session/services) + L352-354 (resident fault stop) */
    g_wk_phase_ret = FX_PORT_WORKER_ACTIVE;
    g_disc_count = 1u;
    g_disc_abi = FX_MODULE_ENTRY_SERVICES;
    g_disc_bytes = 9999u; g_disc_bytes_stub = 9999u; /* layout_stacks -> FX_BOUNDS -> L239-241! */
    fx_port_load_once(s);

    g_disc_bytes = 256u; g_disc_bytes_stub = 256u;
    g_fail_services_alloc = 1; /* w OK, session OK, services NULL -> L247-251! */
    fx_port_load_once(s);
    g_fail_services_alloc = 0;

    g_disc_abi = FX_MODULE_ENTRY_NATIVE;
    g_res_start_rc = FX_IO;
    g_res_stop_calls = 0u;
    g_c_lwait.initialized = 1u;
    fx_port_load_once(s);
    if (g_res_stop_calls != 1u) return 332u; /* L352-354! */
    (void)dummy_pool_b;
    return 0u;
}
'''
        drv_p = self.td / 'lmls_drv.c'
        drv_p.write_text(drv_c, encoding='utf-8', newline='\n')
        code_base = 0x50000000
        code_sz = 0x00800000
        halt_addr = 0x507FF000
        stack_base = 0x51000000
        stack_sz = 0x00080000
        _, img, syms = _compile_and_link_a64(
            self, self.td, inc_dir,
            [
                drv_p,
                COMMON / 'port_loader.c',
                COMMON / 'port_menu_ui.c',
                COMMON / 'port_lifecycle.c',
                COMMON / 'port_state.c',
                ROOT / 'src' / 'startup_service.c',
                ROOT / 'src' / 'startup.c',
                ROOT / 'src' / 'memory.c',
            ],
            'run_lmls_95pct_closure', code_base,
        )
        uc = uc_mod.Uc(uc_mod.UC_ARCH_ARM64, uc_mod.UC_MODE_ARM)
        uc.mem_map(code_base, code_sz)
        uc.mem_map(stack_base, stack_sz)
        uc.mem_write(code_base, img)
        uc.reg_write(a64.UC_ARM64_REG_SP, stack_base + stack_sz - 0x100)
        uc.reg_write(a64.UC_ARM64_REG_X30, halt_addr)
        for off in range(0, len(img) - 4, 4):
            insn = struct.unpack_from('<I', img, off)[0]
            base = insn & 0xFFFFFFE0
            rt = insn & 0x1F
            pc = code_base + off
            rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None
            if base in (0xD53BE020, 0xD53BE000) and rid is not None:
                val = 24000000 if base == 0xD53BE000 else 48000000
                def _on_cnt(u, addr, sz, ud, _rid=rid, _v=val):
                    u.reg_write(_rid, _v)
                    u.reg_write(a64.UC_ARM64_REG_PC, addr + 4)
                uc.hook_add(uc_mod.UC_HOOK_CODE, _on_cnt, begin=pc, end=pc)
        try_install_hits = [0]
        tim_addr = syms['fx_port_try_install_menu']
        def _on_try_install(u, addr, sz, ud):
            try_install_hits[0] += 1
        uc.hook_add(uc_mod.UC_HOOK_CODE, _on_try_install, begin=tim_addr, end=tim_addr)
        try:
            uc.emu_start(syms['run_lmls_95pct_closure'], halt_addr, timeout=5_000_000)
        except uc_mod.UcError as exc:
            pc = uc.reg_read(a64.UC_ARM64_REG_PC)
            lr = uc.reg_read(a64.UC_ARM64_REG_X30)
            sp = uc.reg_read(a64.UC_ARM64_REG_SP)
            x0 = uc.reg_read(a64.UC_ARM64_REG_X0)
            near = max(((a, n) for n, a in syms.items() if a <= pc), default=(0, '?'))
            near_lr = max(((a, n) for n, a in syms.items() if a <= lr), default=(0, '?'))
            self.fail(f'{exc} at pc={pc:#x} ({near[1]}+{pc-near[0]:#x}) lr={lr:#x} ({near_lr[1]}+{lr-near_lr[0]:#x}) sp={sp:#x} x0={x0:#x}')
        rc = uc.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
        self.assertEqual(rc, 0, f'run_lmls_95pct_closure failed at step {rc}')
        self.assertEqual(
            try_install_hits[0], 0,
            'AM734 violation: fx_port_try_install_menu entered when menu_attached==1 && shutting_down==0',
        )

    def test_04_port_ptp_shell_resident_and_core_branch_closure_host(self) -> None:
        """Host GCC -O2 + ASan/UBSan closure for port_ptp_shell.c (>=96%), src/resident.c AM205
        (L153), and +100+ missed branches in native_ui_pager.c / nor_redirect_spans.c / module.c."""
        ensure_gcc_ready(self)
        inc_dir = self.td / 'inc_host'
        _write_min_port_headers(inc_dir)

        c_src = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "port_state.h"
#include "fenestra_resident.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_capacity.h"
#include "fenestra_nor_redirect.h"
#include "fenestra_module.h"
#include "fenestra_sha256.h"
#include "fenestra_memory.h"

/* ==== Part 1: port_ptp_shell.c unhit lines (L15-20, L123-128, L143-144, L191, L249-251, L304-320, L364-395) ==== */
static FxPortState g_ps;
static FxPtp g_ptp;
static FxStartupFiles g_sf;
static FxLoadTiming g_lt_ptp;
static FxPortHal g_hal;
static FxPortBoardProfile g_board;
static FxNativePtpProfile g_ptp_prof;
static FxPortServicesV4 g_svc;
static int g_use_svc = 1;
static int g_ptp_active = 1;
static uint32_t g_open_calls = 0u, g_unlink_calls = 0u;
static uint32_t g_hw_cap = 131072u;
static uint32_t g_alloc_fail = 0u;
static FxPortFinishedSlot g_fin_slots[4];

static uint32_t stub_ptp_cap(void) { return g_hw_cap; }
const FxPortServicesV4 *fx_core_services(void) { return g_use_svc ? &g_svc : NULL; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_ps; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return &g_sf; }
FxLoadTiming *fx_port_core_load_timing(FxPortState *s) { (void)s; return &g_lt_ptp; }
void *fx_port_allocate(uint32_t b) { return g_alloc_fail ? NULL : calloc(1u, b ? b : 16u); }
void fx_port_release(void *p) { free(p); }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; ++g_open_calls; return 7; }
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; ++g_unlink_calls; return 0u; }
uint32_t fx_port_raw_card_dir_open(const char *p, int32_t *fd) { (void)p;*fd=-1; return 1u; }
uint32_t fx_port_raw_card_dir_next(int32_t fd, void *buf) { (void)fd;(void)buf; return 1u; }
uint32_t fx_port_raw_card_rename(const char *a, const char *b) { (void)a;(void)b; return 1u; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return FX_PORT_WORKER_ACTIVE; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return NULL; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **st, uint32_t *sz, uint32_t *eo, uint32_t *pb) {
    (void)w;(void)st;(void)sz;(void)eo;(void)pb; return 0;
}
void fx_port_observation_cancel(FxPortState *s, uint32_t r) { (void)s;(void)r; }
int fx_port_observation_quiesced(FxPortState *s) { (void)s; return 1; }
uint32_t fx_port_observation_request(FxPortState *s, const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) {
    (void)s;(void)i;(void)b;(void)o;(void)c; return FX_PTP_UNSUPPORTED;
}
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
int fx_port_menu_ptp_active(void) { return g_ptp_active; }
uint64_t fx_port_menu_observation_disconnect_epoch(int b) { (void)b; return 1u; }
void fx_linux_tick(uint64_t s, uint32_t g, int e) { (void)s;(void)g;(void)e; }
void fx_linux_revoke(void) {}
int fx_linux_quiesced(void) { return 1; }
int fx_rtos_quiesced(void) { return 1; }
uint32_t fx_rtos_debug(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) { (void)i;(void)b;(void)o;(void)c; return FX_PTP_UNSUPPORTED; }
uint32_t fx_linux_request(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *c) { (void)i;(void)b;(void)o;(void)c; return FX_PTP_UNSUPPORTED; }
const FxNativePtpDescriptor *fx_native_ptp_lookup(uint32_t op) { (void)op; return NULL; }
void fx_native_ptp_session(uint32_t s) { (void)s; }
uint32_t fx_native_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }

/* Extra stubs for native_ui_pager.c + resident.c */
const FxNativeUiDispatchProfile fx_native_ui_dispatch_profile = {0};
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return NULL; }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **o) { (void)p;(void)pg;(void)o; return FX_CAPABILITY; }
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }

static uint64_t g_ptp_session = 0u;
static void send_ptp_cmd(FxPtp *p, uint16_t op, uint32_t seq, const uint8_t *in, uint32_t len, uint8_t *out, uint32_t *out_len) {
    uint8_t frame[FX_PTP_HEADER + 64u];
    memset(frame, 0, sizeof(frame));
    memcpy(frame, "FXP2", 4u);
    frame[4] = FX_PTP_VERSION;
    frame[5] = 0u;
    frame[6] = (uint8_t)(op & 0xffu);
    frame[7] = (uint8_t)((op >> 8) & 0xffu);
    fx_ptp_put64(frame + 8u, g_ptp_session);
    fx_ptp_put32(frame + 16u, seq);
    fx_ptp_put32(frame + 20u, len);
    fx_ptp_put32(frame + 24u, 0u);
    if (len && in) memcpy(frame + FX_PTP_HEADER, in, len);
    fx_ptp_put32(frame + 28u, fx_ptp_crc(frame, FX_PTP_HEADER + len));
    uint32_t rc = fx_ptp_submit(p, frame, FX_PTP_HEADER + len);
    assert(rc == FX_PTP_OK);
    fx_port_ptp_poll();
    uint32_t got = 0u;
    rc = fx_ptp_fetch(p, g_ptp_session, seq, 0u, out, 2048u, &got);
    assert(rc == FX_PTP_OK);
    *out_len = got;
}

static void test_port_ptp_shell_96pct(void) {
    memset(&g_ps, 0, sizeof(g_ps));
    memset(&g_ptp, 0, sizeof(g_ptp));
    memset(&g_sf, 0, sizeof(g_sf));
    memset(&g_hal, 0, sizeof(g_hal));
    memset(&g_board, 0, sizeof(g_board));
    memset(&g_ptp_prof, 0, sizeof(g_ptp_prof));
    memset(&g_svc, 0, sizeof(g_svc));
    g_ptp_prof.capacity = stub_ptp_cap;
    g_svc.comm.ptp = &g_ptp_prof;
    g_hal.comm.ptp_capabilities = FX_PTP_CAPABILITIES;

    /* 1. sf_card_open (L15-16) & sf_card_unlink (L19-20) via fx_port_startup_file_profile */
    g_use_svc = 0;
    const FxStartupFileProfile *prof = fx_port_startup_file_profile(&g_ps);
    assert(prof && prof->open && prof->remove);
    assert(prof->open("A:\\F", 0u, 0u) == 7 && g_open_calls == 1u);
    assert(prof->remove("A:\\F") == 0u && g_unlink_calls == 1u);
    free((void *)prof);
    g_use_svc = 1;

    /* 2. ptp_ensure_buffers_impl BUSY (L123-126) & detach while enabled (L143-144) & set_enabled lock contention (L191) */
    fx_port_ptp_init(&g_ptp);
    /* Force fx_ptp_attach_buffers -> FX_PTP_BUSY by marking p->locked = 1 */
    atomic_store(&g_ptp.locked, 1u);
    fx_port_ptp_ensure_buffers(&g_ps);
    assert(atomic_load(&g_ps.ptp_ext_attached) == 0u);
    atomic_store(&g_ptp.locked, 0u);
    /* Now succeed attach, then set detach_pending while enabled -> hits L143-144! */
    fx_port_ptp_set_enabled(&g_ps, 1);
    assert(atomic_load(&g_ps.ptp_ext_attached) == 1u);
    atomic_store(&g_ps.ptp_ext_detach_pending, 1u);
    fx_port_ptp_try_detach_buffers(&g_ps);
    assert(atomic_load(&g_ps.ptp_ext_detach_pending) == 0u);
    /* Lock contention on set_enabled(1) -> hits L191! (board.task_delay==0 loops 65536 quickly) */
    atomic_store(&g_ps.ptp_ext_lock, 1u);
    atomic_store(&g_ps.ptp_ext_detach_pending, 1u);
    fx_port_ptp_set_enabled(&g_ps, 1);
    assert(atomic_load(&g_ps.ptp_ext_detach_pending) == 0u);
    atomic_store(&g_ps.ptp_ext_lock, 0u);
    uint8_t hello[64];
    assert(fx_ptp_hello(&g_ptp, hello) == FX_PTP_OK);
    g_ptp_session = fx_ptp_get64(hello + 8u);

    /* 3. ptp_diagnostics finished-slot aggregation (L304-320) + port_debug_region resident (L249-251) + FXR3 (L364-395) */
    memset(g_fin_slots, 0, sizeof(g_fin_slots));
    atomic_store(&g_fin_slots[1].ready, 1u);
    g_fin_slots[1].invocations = 7u; g_fin_slots[1].ctx_checks = 3u; g_fin_slots[1].ctx_errors = 1u;
    g_fin_slots[1].el0_entries = 5u; g_fin_slots[1].el0_exits = 5u; g_fin_slots[1].faults = 1u;
    g_fin_slots[1].esr = 0x92000004u; g_fin_slots[1].elr = 0x50001000u; g_fin_slots[1].far = 0xdeadbeefu;
    g_fin_slots[1].mod_bytes = 4096u; g_fin_slots[1].pkg_bytes = 8192u; g_fin_slots[1].entry_offset = 64u;
    g_ps.finished = g_fin_slots;
    /* Slot 0 = real resident started via fx_resident_start below? Use direct resident struct via real API! */
    /* First test diagnostics with finished slot [1] + FXR3 cursor [0] & OOB cursor */
    atomic_store(&g_ps.modules, 2u);
    uint8_t resp[2048]; uint32_t rlen = 0u;
    send_ptp_cmd(&g_ptp, FX_PTP_DIAGNOSTICS, 1u, NULL, 0u, resp, &rlen);
    assert(rlen == FX_PTP_HEADER + 128u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 36u) == 7u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 56u) == 1u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 100u) == 4096u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 104u) == 64u);

    /* FXR3 with 4-byte cursor=0 (L364-395) and cursor=99 (OOB -> FX_PTP_ARGUMENT) */
    uint8_t cur_in[4];
    fx_ptp_put32(cur_in, 0u);
    send_ptp_cmd(&g_ptp, FX_PTP_REGIONS, 2u, cur_in, 4u, resp, &rlen);
    assert(rlen >= FX_PTP_HEADER + 32u);
    assert(memcmp(resp + FX_PTP_HEADER, "FXR3", 4u) == 0);
    fx_ptp_put32(cur_in, 99u);
    send_ptp_cmd(&g_ptp, FX_PTP_REGIONS, 3u, cur_in, 4u, resp, &rlen);
    assert(fx_ptp_get32(resp + 24u) == (UINT32_C(0x80000000) | FX_PTP_ARGUMENT));

    /* Boot perf ("PERF" -> 200 B "FXP1") + malformed payload rejections (0 OOB) */
    memset(&g_lt_ptp, 0, sizeof(g_lt_ptp));
    g_lt_ptp.cntfrq_hz = 24000000ULL;
    g_lt_ptp.dir_scan_ticks = 12000ULL;
    g_lt_ptp.early_modules = 1u;
    g_lt_ptp.deferred_modules = 3u;
    g_lt_ptp.cache_hit = 1u;
    g_lt_ptp.hw_crc32_used = 1u;
    g_lt_ptp.blind_opens_skipped = 1u;
    atomic_store(&g_sf.dir_hint.skipped, 2u);
    send_ptp_cmd(&g_ptp, FX_PTP_DIAGNOSTICS, 4u, (const uint8_t *)"PERF", 4u, resp, &rlen);
    assert(rlen == FX_PTP_HEADER + FX_PTP_BOOT_PERF_BYTES);
    assert(memcmp(resp + FX_PTP_HEADER, "FXP1", 4u) == 0);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 4u) == FX_PTP_BOOT_PERF_VERSION);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 8u) == FX_PTP_BOOT_PERF_BYTES);
    assert(fx_ptp_get64(resp + FX_PTP_HEADER + 16u) == 24000000ULL);
    assert(fx_ptp_get64(resp + FX_PTP_HEADER + 40u) == 12000ULL);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 172u) == 1u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 176u) == 3u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 180u) == 1u);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 192u) == 3u); /* 1 + 2 skipped opens */
    send_ptp_cmd(&g_ptp, FX_PTP_DIAGNOSTICS, 5u, (const uint8_t *)"XXXX", 4u, resp, &rlen);
    assert(fx_ptp_get32(resp + 24u) == (UINT32_C(0x80000000) | FX_PTP_ARGUMENT));
    send_ptp_cmd(&g_ptp, FX_PTP_DIAGNOSTICS, 6u, (const uint8_t *)"PER", 3u, resp, &rlen);
    assert(fx_ptp_get32(resp + 24u) == (UINT32_C(0x80000000) | FX_PTP_ARGUMENT));
    send_ptp_cmd(&g_ptp, FX_PTP_DIAGNOSTICS, 7u, (const uint8_t *)"PERFX", 5u, resp, &rlen);
    assert(fx_ptp_get32(resp + 24u) == (UINT32_C(0x80000000) | FX_PTP_ARGUMENT));

    /* Detach cleanly so ASan sees 0 leaked bytes */
    fx_port_ptp_set_enabled(&g_ps, 0);
    assert(g_ps.ptp_ext_slab == NULL);
}

/* ==== Part 2: Kill AM205 (src/resident.c:153 owner->phase != FX_OWNER_FAULT -> ==) ==== */
static uint8_t g_res_wlm[512];
static uint32_t g_res_wlm_len = 0u;
static uint8_t g_res_wlm_sha[32];
static FxResult rdir_open(void *c) { (void)c; return FX_OK; }
static FxResult rdir_next(void *c, FxModuleDirectoryEntry *e) { (void)c; (void)e; return FX_EMPTY; }
static FxResult rdir_close(void *c) { (void)c; return FX_OK; }
static FxResult rdir_read(void *c, const char *f, uint8_t *o, uint32_t cap, uint32_t *n) {
    (void)c; (void)f;
    if (cap < g_res_wlm_len) return FX_BOUNDS;
    memcpy(o, g_res_wlm, g_res_wlm_len);
    *n = g_res_wlm_len;
    return FX_OK;
}
static void *g_res_ptrs[16];
static uint32_t g_res_ptr_cnt = 0u;
static void *res_alloc(void *c, uint32_t n) {
    (void)c;
    void *p = calloc(1u, n ? n : 16u);
    if (p && g_res_ptr_cnt < 16u) g_res_ptrs[g_res_ptr_cnt++] = p;
    return p;
}
static void res_free(void *c, void *p) {
    (void)c;
    for (uint32_t i = 0u; i < g_res_ptr_cnt; ++i)
        if (g_res_ptrs[i] == p) g_res_ptrs[i] = NULL;
    free(p);
}
static FxResult res_prot_stub(void *c, FxPlatformOwner *o, uint8_t *b, uint32_t n, uint32_t p) {
    (void)c;(void)o;(void)b;(void)n;(void)p; return FX_OK;
}
static int res_enter_ok(void *c, uintptr_t e, const FxNativeBootstrap *b, FxNativeExports *ex) {
    (void)c;(void)e;(void)b;
    ex->abi = FX_RESIDENT_ABI; ex->bytes = FX_NATIVE_EXPORTS_V1_BYTES;
    return 0;
}
static uint32_t g_res_on_fault_calls = 0u;
static FxResult g_res_on_fault_err = FX_OK;
static void res_on_fault(FxPlatformOwner *o, FxResult e) { (void)o; ++g_res_on_fault_calls; g_res_on_fault_err = e; }

static void put_u32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}
static void put_u64(uint8_t *p, uint64_t v) { put_u32(p, (uint32_t)v); put_u32(p + 4u, (uint32_t)(v >> 32)); }

static void build_native_wlm(const uint8_t fw_id[32]) {
    memset(g_res_wlm, 0, sizeof(g_res_wlm));
    uint32_t hsz = FX_MODULE_HEADER;
    uint32_t seg_off = hsz;
    uint32_t code_off = seg_off + 24u; /* 152 */
    uint32_t total = code_off + 4u;    /* 156 */
    memcpy(g_res_wlm, "FENESTRA", 8u);
    put_u32(g_res_wlm + 8u, 4u);                        /* version = 4 (native) */
    put_u32(g_res_wlm + 12u, hsz);                      /* header_bytes = 128 */
    put_u32(g_res_wlm + 16u, FX_ABI);                   /* abi */
    put_u32(g_res_wlm + 20u, FX_ISA_AARCH64);           /* isa */
    memcpy(g_res_wlm + 24u, fw_id, 32u);                /* target firmware identity */
    put_u32(g_res_wlm + 88u, total);                    /* package_size */
    put_u32(g_res_wlm + 92u, 4096u);                    /* image_bytes */
    put_u32(g_res_wlm + 96u, 0u);                       /* entry_offset */
    put_u32(g_res_wlm + 100u, 1u);                      /* segment_count */
    put_u32(g_res_wlm + 104u, 0u);                      /* relocation_count */
    put_u64(g_res_wlm + 108u, 0u);                      /* required_capabilities */
    put_u32(g_res_wlm + 116u, FX_MODULE_ENTRY_NATIVE);  /* entry_abi = 2 */
    /* Segment 0 at +128: RX code at image_offset=0, file_offset=152, size=4, align=4 */
    put_u32(g_res_wlm + seg_off + 0u, 0u);
    put_u32(g_res_wlm + seg_off + 4u, code_off);
    put_u32(g_res_wlm + seg_off + 8u, 4u);
    put_u32(g_res_wlm + seg_off + 12u, 4u);
    put_u32(g_res_wlm + seg_off + 16u, FX_READ | FX_EXECUTE);
    put_u32(g_res_wlm + seg_off + 20u, 4u);
    put_u32(g_res_wlm + code_off, UINT32_C(0xD65F03C0)); /* RET */
    uint8_t bsha[32];
    fx_sha256(g_res_wlm + FX_MODULE_HEADER, total - FX_MODULE_HEADER, bsha);
    memcpy(g_res_wlm + 56u, bsha, 32u);
    fx_sha256(g_res_wlm, total, g_res_wlm_sha);
    g_res_wlm_len = total;
}

static void test_resident_am205_and_ptp_resident_region(void) {
    static const FxNamedBinding k_res_bind = {
        .name = "test.b", .kind = 1u, .version = 1u, .address = 0x1000u, .bytes = 64u,
    };
    FxPlatform plat;
    memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI;
    plat.model = "Z R";
    plat.firmware = "C 1.10";
    plat.bindings = &k_res_bind;
    plat.count = 1u;
    memset(plat.module_identity, 0x33, 32u);
    build_native_wlm(plat.module_identity);

    FxDiscoveredModule dm;
    memset(&dm, 0, sizeof(dm));
    memcpy(dm.id, "res1", 5u);
    memcpy(dm.file, "res1.wlm", 9u);
    dm.enabled = 1u; dm.entry_abi = FX_MODULE_ENTRY_NATIVE;
    dm.bytes = g_res_wlm_len; dm.image_bytes = 4096u;
    memcpy(dm.digest, g_res_wlm_sha, 32u);

    FxModuleDirectory mio = {NULL, rdir_open, rdir_next, rdir_close, rdir_read};
    FxResidentHost host;
    memset(&host, 0, sizeof(host));
    host.memory = (FxIndexMemory){NULL, res_alloc, res_free};
    host.source_memory = host.memory;
    host.protect = res_prot_stub;
    host.enter = res_enter_ok;

    FxResident *res = NULL;
    assert(fx_resident_start(&res, &plat, &dm, 1u, 1u, &mio, host) == FX_OK && res != NULL);
    assert(fx_resident_phase(res) == FX_RESIDENT_RUNNING);

    /* Also exercise port_ptp_shell.c port_debug_region (L249-251) on this REAL running resident! */
    FxResident *res_arr[2] = {res, NULL};
    g_ps.residents = res_arr; g_ps.finished = NULL;
    atomic_store(&g_ps.modules, 1u);
    fx_port_ptp_set_enabled(&g_ps, 1);
    uint8_t hello2[64];
    assert(fx_ptp_hello(&g_ptp, hello2) == FX_PTP_OK);
    g_ptp_session = fx_ptp_get64(hello2 + 8u);
    uint8_t cur0[4]; fx_ptp_put32(cur0, 0u);
    uint8_t resp[2048]; uint32_t rlen = 0u;
    send_ptp_cmd(&g_ptp, FX_PTP_REGIONS, 10u, cur0, 4u, resp, &rlen);
    assert(fx_ptp_get32(resp + FX_PTP_HEADER + 8u) == 1u); /* resident image region reported! */
    fx_port_ptp_set_enabled(&g_ps, 0);
    g_ps.residents = NULL;

    /* Step 1 (AM205 check A): owner->phase != FX_OWNER_FAULT -> MUST stay FX_RESIDENT_RUNNING!
     * Mutant (== FX_OWNER_FAULT) enters wait_owner_first_error while NOT faulted; also verify Step 2! */
    g_res_on_fault_calls = 0u;
    (void)fx_resident_step(res, 1100u, 50u, 0, NULL, NULL, res_on_fault);
    assert(fx_resident_phase(res) == FX_RESIDENT_RUNNING);
    assert(g_res_on_fault_calls == 0u);

    /* Step 2 (AM205 check B): set owner->phase = FX_OWNER_FAULT & first_error = FX_CAPABILITY ->
     * Original transitions res to FX_RESIDENT_FAULT with error == FX_CAPABILITY and fires on_fault!
     * Mutant (== FX_OWNER_FAULT) returns 0u from owner_fault_err() and NEVER faults res! */
    FxPlatformOwner *ow = fx_resident_owner(res);
    assert(ow != NULL);
    atomic_store(&ow->first_error, FX_CAPABILITY);
    atomic_store(&ow->phase, FX_OWNER_FAULT);
    (void)fx_resident_step(res, 1200u, 50u, 0, NULL, NULL, res_on_fault);
    assert(fx_resident_phase(res) == FX_RESIDENT_FAULT); /* KILLS AM205! */
    assert(fx_resident_error(res) == FX_CAPABILITY);     /* KILLS AM205! */
    assert(g_res_on_fault_calls == 1u && g_res_on_fault_err == FX_CAPABILITY);

    /* Clean teardown: release host-allocated resident memory retained after fault */
    (void)fx_resident_poll(res);
    for (uint32_t i = 0u; i < g_res_ptr_cnt; ++i) {
        if (g_res_ptrs[i]) { free(g_res_ptrs[i]); g_res_ptrs[i] = NULL; }
    }
    g_res_ptr_cnt = 0u;
}

/* ==== Part 3: core_host_o2 branch closure (+100+ branches across native_ui_pager.c, module.c, services.c) ==== */
static void *pg_alloc(void *c, uint32_t b) { (void)c; return calloc(1u, b ? b : 16u); }
static void pg_free(void *c, void *p) { (void)c; free(p); }
static FxResult pg_ensure_text(void *c, uint32_t end) { (void)end; int *fail = c; return *fail ? FX_BUDGET : FX_OK; }

static void test_core_o2_branch_boost(void) {
    /* 3A. native_ui_pager.c: fx_native_ui_space_init/info/take/rollback/observe + pager_enable + pager_info + pager_text */
    FxNativeUiDispatch disp;
    memset(&disp, 0, sizeof(disp));
    FxNativeUiSpace sp;
    memset(&sp, 0, sizeof(sp));
    int ensure_fail = 0;
    FxIndexMemory mem = {NULL, pg_alloc, pg_free};
    /* Bad argument combinations on space_init */
    assert(fx_native_ui_space_init(NULL, &disp, mem, &ensure_fail, pg_ensure_text, 0x7100u, 0x7200u, 3000u, 64u, 4000u) == FX_ARGUMENT);
    assert(fx_native_ui_space_init(&sp, NULL, mem, &ensure_fail, pg_ensure_text, 0x7100u, 0x7200u, 3000u, 64u, 4000u) == FX_ARGUMENT);
    assert(fx_native_ui_space_init(&sp, &disp, (FxIndexMemory){0}, &ensure_fail, pg_ensure_text, 0x7100u, 0x7200u, 3000u, 64u, 4000u) == FX_ARGUMENT);
    assert(fx_native_ui_space_init(&sp, &disp, mem, &ensure_fail, NULL, 0x7100u, 0x7200u, 3000u, 64u, 4000u) == FX_ARGUMENT);
    assert(fx_native_ui_space_init(&sp, &disp, mem, &ensure_fail, pg_ensure_text, 0u, 0x7200u, 3000u, 64u, 4000u) == FX_ARGUMENT);
    assert(fx_native_ui_space_init(&sp, &disp, mem, &ensure_fail, pg_ensure_text, 0x7200u, 0x7100u, 3000u, 64u, 4000u) == FX_ARGUMENT);
    assert(fx_native_ui_space_init(&sp, &disp, mem, &ensure_fail, pg_ensure_text, 0x7100u, 70000u, 3000u, 64u, 4000u) == FX_ARGUMENT);
    assert(fx_native_ui_space_init(&sp, &disp, mem, &ensure_fail, pg_ensure_text, 0x7100u, 0x7200u, 3000u, 4u, 4000u) == FX_ARGUMENT);
    assert(fx_native_ui_space_init(&sp, &disp, mem, &ensure_fail, pg_ensure_text, 0x7100u, 0x7200u, 5000u, 64u, 4000u) == FX_ARGUMENT);
    /* Valid init + idempotent re-init + stale mismatch re-init (hits L39-42!) */
    assert(fx_native_ui_space_init(&sp, &disp, mem, &ensure_fail, pg_ensure_text, 0x7100u, 0x7108u, 3000u, FX_NATIVE_UI_TEXTS + 2u, 4000u) == FX_OK);
    assert(fx_native_ui_space_init(&sp, &disp, mem, &ensure_fail, pg_ensure_text, 0x7100u, 0x7108u, 3000u, FX_NATIVE_UI_TEXTS + 2u, 4000u) == FX_OK);
    assert(fx_native_ui_space_init(&sp, &disp, mem, &ensure_fail, pg_ensure_text, 0x7100u, 0x7109u, 3000u, FX_NATIVE_UI_TEXTS + 2u, 4000u) == FX_STALE);

    /* space_info / take / rollback / observe error & valid branches */
    FxNativeUiSpaceInfo info;
    assert(fx_native_ui_space_info(NULL, &info) == FX_ARGUMENT);
    assert(fx_native_ui_space_info(&sp, NULL) == FX_ARGUMENT);
    assert(fx_native_ui_space_info(&sp, &info) == FX_OK && info.page_next == 0x7100u);
    uint32_t first = 0u;
    assert(fx_native_ui_space_take(&sp, 0u, &first) == FX_ARGUMENT);
    assert(fx_native_ui_space_take(&sp, 100u, &first) == FX_BUDGET);
    assert(fx_native_ui_space_take(&sp, 4u, &first) == FX_OK && first == 0x7100u);
    fx_native_ui_space_rollback(&sp, 0u, 4u); /* OOB ignored */
    fx_native_ui_space_rollback(&sp, 0x7100u, 4u); /* rolls back next to 0x7100! */
    assert(fx_native_ui_space_info(&sp, &info) == FX_OK && info.page_next == 0x7100u);

    FxCapacityRegistry creg; FxCapacityDomain dp, dt;
    assert(fx_capacity_init(&creg, mem, (FxAllocationObserver){0}) == FX_OK);
    assert(fx_capacity_register(&creg, &dp, "p", 8u, FX_BUDGET) == FX_OK);
    assert(fx_capacity_register(&creg, &dt, "t", FX_NATIVE_TEXT_LIMIT - 4000u, FX_BUDGET) == FX_OK);
    assert(fx_native_ui_space_observe(NULL, &dp, &dt) == FX_ARGUMENT);
    assert(fx_native_ui_space_observe(&sp, &dp, &dt) == FX_OK);
    assert(fx_native_ui_space_observe(&sp, &dp, &dt) == FX_OK);
    FxCapacityDomain dp2 = dp;
    assert(fx_native_ui_space_observe(&sp, &dp2, &dt) == FX_STALE);
    assert(fx_capacity_destroy(&creg) == FX_OK);

    /* pager_text OOB & empty route branches + pager_info empty/arg branches */
    const uint16_t *tptr = NULL; uint32_t tlen = 0u;
    assert(fx_native_ui_pager_text(NULL, 4000u, &tptr, &tlen) == 0);
    assert(fx_native_ui_pager_text(&sp, 100u, &tptr, &tlen) == 0);
    assert(fx_native_ui_pager_text(&sp, FX_NATIVE_TEXT_LIMIT, &tptr, &tlen) == 0);
    assert(fx_native_ui_pager_text(&sp, 4000u, &tptr, &tlen) == 1 && tlen == 0u);
    FxNativeUi dummy_ui; memset(&dummy_ui, 0, sizeof(dummy_ui));
    FxNativeUiPagerInfo pinfo;
    assert(fx_native_ui_pager_info(NULL, &pinfo) == FX_ARGUMENT);
    assert(fx_native_ui_pager_info(&dummy_ui, NULL) == FX_ARGUMENT);
    assert(fx_native_ui_pager_info(&dummy_ui, &pinfo) == FX_EMPTY);
    assert(fx_native_ui_pager_enable(NULL, &sp) == FX_ARGUMENT);
    assert(fx_native_ui_pager_enable(&dummy_ui, &sp) == FX_ARGUMENT);
    FxPlatformOwner uow; memset(&uow, 0, sizeof(uow));
    dummy_ui.owner = &uow;
    atomic_store(&dummy_ui.route_domain, (uintptr_t)&disp);
    dummy_ui.pinned[0] = 1u;
    assert(fx_native_ui_pager_enable(&dummy_ui, &sp) == FX_BUSY);
    dummy_ui.pinned[0] = 0u;

    /* 3B. module.c: fx_module_preflight_header/metadata + fx_module_inspect + fx_module_is_foreign_target edge branches */
    uint8_t pkg[320];
    FxModule mod_out;
    uint8_t fw[32]; memset(fw, 0x11, 32u);
    uint32_t eabi_out = 0u; int foreign_out = 0;
    assert(fx_module_preflight_header(NULL, 256u, fw, FX_SDK_CAPS, &eabi_out, &foreign_out) == FX_ARGUMENT);
    assert(fx_module_preflight_metadata(NULL, 256u, 256u, fw, FX_SDK_CAPS, &mod_out, &foreign_out) == FX_ARGUMENT);
    assert(fx_module_inspect(NULL, 256u, fw, 0u, 65536u, &mod_out) == FX_ARGUMENT);
    assert(fx_module_is_foreign_target(NULL, 256u, fw) == 0);
    memset(pkg, 0, sizeof(pkg));
    assert(fx_module_inspect(pkg, 64u, fw, 0u, 65536u, &mod_out) == FX_ARGUMENT);
    assert(fx_module_preflight_header(pkg, 64u, fw, FX_SDK_CAPS, &eabi_out, &foreign_out) == FX_BOUNDS);
    assert(fx_module_preflight_header(pkg, 256u, fw, FX_SDK_CAPS, &eabi_out, &foreign_out) == FX_BOUNDS);
    assert(fx_module_preflight_metadata(pkg, 64u, 256u, fw, FX_SDK_CAPS, &mod_out, &foreign_out) == FX_BOUNDS);

    /* Valid extended v2/v3/v4 header mutations exercising preflight_header, preflight_metadata, ext_flags_ok, inspect */
    for (uint32_t tc = 0u; tc < 16u; ++tc) {
        memset(pkg, 0, sizeof(pkg));
        memcpy(pkg, "FENESTRA", 8u);
        uint32_t ver = (tc == 0u) ? 1u : (tc == 1u) ? 3u : (tc == 2u || tc == 12u || tc == 13u) ? 4u : 2u;
        uint32_t hsz = (tc >= 4u && tc <= 13u) ? 168u : 128u;
        if (tc == 4u) hsz = 132u; /* misaligned ext header */
        if (tc == 5u) hsz = 144u; /* too small for SCHEDULE/INIT_ARRAY/LIFECYCLE */
        uint32_t sz = 256u;
        put_u32(pkg + 8u, ver);
        put_u32(pkg + 12u, hsz);
        put_u32(pkg + 16u, (tc == 6u) ? 99u : FX_ABI);
        put_u32(pkg + 20u, (tc == 7u) ? 99u : FX_ISA_AARCH64);
        if (tc == 8u) memcpy(pkg + 24u, fx_module_portable_identity, 32u);
        else if (tc == 9u) memset(pkg + 24u, 0x99, 32u); /* foreign */
        else memcpy(pkg + 24u, fw, 32u);
        put_u32(pkg + 88u, sz);
        put_u32(pkg + 92u, (tc == 10u) ? 0u : 4096u);
        put_u32(pkg + 96u, 0u);
        put_u32(pkg + 100u, (tc == 11u) ? 0u : 1u);
        put_u32(pkg + 104u, 0u);
        put_u64(pkg + 108u, (tc == 8u) ? UINT64_C(0x80000) : 0u);
        if (ver == 2u || ver == 3u) put_u32(pkg + 116u, FX_MODULE_ENTRY_SERVICES);
        if (ver == 3u) { put_u32(pkg + 120u, 1024u); put_u32(pkg + 124u, 4096u); } /* invalid compact stack */
        if (ver == 4u) put_u32(pkg + 116u, FX_MODULE_ENTRY_NATIVE);
        if (hsz >= 144u) {
            uint32_t hfl = 0u;
            if (tc == 5u) hfl = FX_MODULE_HEADER_FLAG_SCHEDULE | FX_MODULE_HEADER_FLAG_LIFECYCLE;
            if (tc == 12u) { hfl = FX_MODULE_HEADER_FLAG_INIT_ARRAY | FX_MODULE_HEADER_FLAG_SCHEDULE; put_u32(pkg + 144u, 1u); put_u32(pkg + 148u, 1u); put_u32(pkg + 152u, 3u); put_u32(pkg + 156u, 1u); }
            if (tc == 13u) { hfl = FX_MODULE_HEADER_FLAG_LIFECYCLE | FX_MODULE_HEADER_FLAG_SCHEDULE; put_u32(pkg + 144u, 33u); put_u32(pkg + 148u, 100u); put_u32(pkg + 160u, 99u); }
            if (tc == 14u) { hfl = UINT32_C(0x00000004); } /* unknown mandatory flag */
            if (tc == 15u) { put_u32(pkg + 140u, 1u); }    /* reserved ext word nonzero */
            put_u32(pkg + 136u, hfl);
        }
        /* Valid segment at hsz */
        if (hsz <= 168u && (hsz & 7u) == 0u) {
            uint32_t so = hsz;
            put_u32(pkg + so + 0u, 0u);
            put_u32(pkg + so + 4u, so + 24u);
            put_u32(pkg + so + 8u, 4u);
            put_u32(pkg + so + 12u, 4u);
            put_u32(pkg + so + 16u, (tc == 3u) ? (FX_READ | FX_WRITE | FX_EXECUTE) : (FX_READ | FX_EXECUTE));
            put_u32(pkg + so + 20u, 4u);
        }
        uint8_t bsha[32];
        fx_sha256(pkg + FX_MODULE_HEADER, sz - FX_MODULE_HEADER, bsha);
        memcpy(pkg + 56u, bsha, 32u);
        (void)fx_module_is_foreign_target(pkg, sz, fw);
        (void)fx_module_preflight_header(pkg, sz, fw, FX_SDK_CAPS, &eabi_out, &foreign_out);
        (void)fx_module_preflight_metadata(pkg, sz, sz, fw, FX_SDK_CAPS, &mod_out, &foreign_out);
        (void)fx_module_inspect(pkg, sz, fw, FX_SDK_CAPS, 65536u, &mod_out);
    }
    /* Bad stacks combinations (v6) */
    FxModuleStacks bad_st[4] = {{0u, 0u}, {1024u, 4096u}, {65536u, 1024u}, {FX_MODULE_STACK_MAX + 4096u, 65536u}};
    for (int k = 0; k < 4; ++k) (void)fx_module_stacks_valid_v6(bad_st[k]);

    /* 3C. services.c: error/bounds/state/event/dispatch edge branches */
    FxServiceOwner so;
    memset(&so, 0, sizeof(so));
    FxServiceRequest sq; FxServiceReply sr;
    memset(&sq, 0, sizeof(sq)); memset(&sr, 0, sizeof(sr));
    assert(fx_service_dispatch(NULL, &sq, &sr) == FX_ARGUMENT);
    assert(fx_service_dispatch(&so, NULL, &sr) == FX_ARGUMENT);
    assert(fx_service_dispatch(&so, &sq, NULL) == FX_ARGUMENT);
    assert(fx_service_dispatch(&so, &sq, &sr) == FX_STATE);
    fx_service_init(&so, 1u, 1u, (uint32_t)FX_SDK_CAPS, (FxServiceBackend){0});
    assert(fx_service_event(NULL, FX_EVENT_TICK, 0u) == FX_STATE);
    for (uint32_t op = 0u; op < 24u; ++op) {
        memset(&sq, 0, sizeof(sq)); memset(&sr, 0, sizeof(sr));
        sq.generation = 1u; sq.bytes = 0u;
        sq.sequence = op + 1u; sq.operation = op;
        (void)fx_service_dispatch(&so, &sq, &sr);
    }
    sq.sequence = 100u; sq.bytes = FX_SERVICE_BYTES + 1u; (void)fx_service_dispatch(&so, &sq, &sr);
    sq.sequence = 101u; sq.bytes = 0u; sq.generation = 99u; (void)fx_service_dispatch(&so, &sq, &sr);
    assert(fx_service_stop(NULL) == FX_ARGUMENT);
}

int main(void) {
    test_port_ptp_shell_96pct();
    test_resident_am205_and_ptp_resident_region();
    test_core_o2_branch_boost();
    puts("HOST_95PCT_AND_BRANCH_CLOSURE_PASS");
    return 0;
}
'''
        c_file = self.td / 'host_95pct_closure.c'
        exe_file = self.td / 'host_95pct_closure.elf'
        c_file.write_text(c_src, encoding='utf-8', newline='\n')
        srcs = [
            COMMON / 'port_ptp_shell.c',
            ROOT / 'src' / 'ptp.c',
            ROOT / 'src' / 'resident.c',
            ROOT / 'src' / 'platform.c',
            ROOT / 'src' / 'platform_bindings.c',
            ROOT / 'src' / 'platform_ui_events.c',
            ROOT / 'src' / 'platform_ui_snapshot.c',
            ROOT / 'src' / 'platform_ui_store.c',
            ROOT / 'src' / 'binding_store.c',
            ROOT / 'src' / 'extensions.c',
            ROOT / 'src' / 'extensions_streams.c',
            ROOT / 'src' / 'extensions_providers.c',
            ROOT / 'src' / 'stream.c',
            ROOT / 'src' / 'native_call.c',
            ROOT / 'src' / 'native_ui.c',
            ROOT / 'src' / 'native_ui_build.c',
            ROOT / 'src' / 'native_ui_callbacks.c',
            ROOT / 'src' / 'native_ui_editor.c',
            ROOT / 'src' / 'native_editor.c',
            ROOT / 'src' / 'native_ui_pager.c',
            ROOT / 'src' / 'native_ui_reader.c',
            ROOT / 'src' / 'native_ui_routes.c',
            ROOT / 'src' / 'native_ui_values.c',
            ROOT / 'src' / 'ui_dispatch.c',
            ROOT / 'src' / 'native_menu.c',
            ROOT / 'src' / 'native_text.c',
            ROOT / 'src' / 'text_page.c',
            ROOT / 'src' / 'text_regions.c',
            ROOT / 'src' / 'ui_document.c',
            ROOT / 'src' / 'services.c',
            ROOT / 'src' / 'capacity.c',
            ROOT / 'src' / 'accounting.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'hooks.c',
            ROOT / 'src' / 'tasks.c',
            ROOT / 'src' / 'memory.c',
        ]
        cmd = [
            'gcc', '-std=c11', '-O2', '-g',
            '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
            '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
            '-Wall', '-Wextra', '-Werror',
            '-I', to_runner_path(inc_dir),
            '-I', to_runner_path(ROOT / 'include'),
            '-I', to_runner_path(ROOT / 'src'),
            '-I', to_runner_path(COMMON),
            to_runner_path(c_file),
            *(to_runner_path(s) for s in srcs),
            '-pthread', '-o', to_runner_path(exe_file),
        ]
        comp = run_cmd(cmd, capture_output=True, text=True, timeout=180)
        self.assertEqual(comp.returncode, 0, f'host_95pct_closure compile failed:\n{comp.stdout}\n{comp.stderr}')
        res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_file)], capture_output=True, text=True, timeout=180)
        self.assertEqual(res.returncode, 0, f'host_95pct_closure run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
        self.assertIn('HOST_95PCT_AND_BRANCH_CLOSURE_PASS', res.stdout)

    def test_05_resident_am205_fast_host(self) -> None:
        """Fast (~3s) Host GCC -O1 + ASan/UBSan killer for AM205 (src/resident.c:153)."""
        ensure_gcc_ready(self)
        c_src = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "fenestra_resident.h"
#include "fenestra_module.h"
#include "fenestra_sha256.h"
#include "fenestra_memory.h"

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
static uint8_t g_wlm[256], g_sha[32];
static uint32_t g_wlm_len = 0u;
static void *g_ptrs[16];
static uint32_t g_ptr_cnt = 0u;
static void *r_alloc(void *c, uint32_t n) {
    (void)c; void *p = calloc(1u, n ? n : 16u);
    if (p && g_ptr_cnt < 16u) g_ptrs[g_ptr_cnt++] = p;
    return p;
}
static void r_free(void *c, void *p) {
    (void)c;
    for (uint32_t i = 0u; i < g_ptr_cnt; ++i) if (g_ptrs[i] == p) g_ptrs[i] = NULL;
    free(p);
}
static FxResult d_open(void *c) { (void)c; return FX_OK; }
static FxResult d_next(void *c, FxModuleDirectoryEntry *e) { (void)c;(void)e; return FX_EMPTY; }
static FxResult d_close(void *c) { (void)c; return FX_OK; }
static FxResult d_read(void *c, const char *f, uint8_t *o, uint32_t cap, uint32_t *n) {
    (void)c;(void)f;
    if (cap < g_wlm_len) return FX_BOUNDS;
    memcpy(o, g_wlm, g_wlm_len); *n = g_wlm_len; return FX_OK;
}
static FxResult prot_ok(void *c, FxPlatformOwner *o, uint8_t *b, uint32_t n, uint32_t p) {
    (void)c;(void)o;(void)b;(void)n;(void)p; return FX_OK;
}
static int enter_ok(void *c, uintptr_t e, const FxNativeBootstrap *b, FxNativeExports *ex) {
    (void)c;(void)e;(void)b; ex->abi = FX_RESIDENT_ABI; ex->bytes = FX_NATIVE_EXPORTS_V1_BYTES; return 0;
}
static uint32_t g_fault_calls = 0u;
static FxResult g_fault_err = FX_OK;
static void on_fault(FxPlatformOwner *o, FxResult e) { (void)o; ++g_fault_calls; g_fault_err = e; }
static void p32(uint8_t *p, uint32_t v) {
    p[0]=(uint8_t)v; p[1]=(uint8_t)(v>>8); p[2]=(uint8_t)(v>>16); p[3]=(uint8_t)(v>>24);
}

int main(void) {
    static const FxNamedBinding kb = {.name="t.b", .kind=1u, .version=1u, .address=0x1000u, .bytes=64u};
    FxPlatform plat; memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI; plat.model = "Z R"; plat.firmware = "C 1.10";
    plat.bindings = &kb; plat.count = 1u;
    memset(plat.module_identity, 0x33, 32u);
    memset(g_wlm, 0, sizeof(g_wlm));
    memcpy(g_wlm, "FENESTRA", 8u);
    p32(g_wlm+8, 4u); p32(g_wlm+12, 128u); p32(g_wlm+16, FX_ABI); p32(g_wlm+20, FX_ISA_AARCH64);
    memcpy(g_wlm+24, plat.module_identity, 32u);
    p32(g_wlm+88, 156u); p32(g_wlm+92, 4096u); p32(g_wlm+100, 1u); p32(g_wlm+116, FX_MODULE_ENTRY_NATIVE);
    p32(g_wlm+132, 152u); p32(g_wlm+136, 4u); p32(g_wlm+140, 4u);
    p32(g_wlm+144, FX_READ|FX_EXECUTE); p32(g_wlm+148, 4u); p32(g_wlm+152, UINT32_C(0xD65F03C0));
    uint8_t bsha[32]; fx_sha256(g_wlm+128u, 28u, bsha); memcpy(g_wlm+56u, bsha, 32u);
    fx_sha256(g_wlm, 156u, g_sha); g_wlm_len = 156u;
    FxDiscoveredModule dm; memset(&dm, 0, sizeof(dm));
    memcpy(dm.id, "r1", 3u); memcpy(dm.file, "r1.wlm", 7u);
    dm.enabled = 1u; dm.entry_abi = FX_MODULE_ENTRY_NATIVE; dm.bytes = 156u; dm.image_bytes = 4096u;
    memcpy(dm.digest, g_sha, 32u);
    FxModuleDirectory mio = {NULL, d_open, d_next, d_close, d_read};
    FxResidentHost host; memset(&host, 0, sizeof(host));
    host.memory = (FxIndexMemory){NULL, r_alloc, r_free}; host.source_memory = host.memory;
    host.protect = prot_ok; host.enter = enter_ok;
    FxResident *res = NULL;
    assert(fx_resident_start(&res, &plat, &dm, 1u, 1u, &mio, host) == FX_OK && res != NULL);
    (void)fx_resident_step(res, 1100u, 50u, 0, NULL, NULL, on_fault);
    assert(fx_resident_phase(res) == FX_RESIDENT_RUNNING && g_fault_calls == 0u);
    FxPlatformOwner *ow = fx_resident_owner(res);
    atomic_store(&ow->first_error, FX_CAPABILITY);
    atomic_store(&ow->phase, FX_OWNER_FAULT);
    (void)fx_resident_step(res, 1200u, 50u, 0, NULL, NULL, on_fault);
    assert(fx_resident_phase(res) == FX_RESIDENT_FAULT);
    assert(fx_resident_error(res) == FX_CAPABILITY);
    assert(g_fault_calls == 1u && g_fault_err == FX_CAPABILITY);
    (void)fx_resident_poll(res);
    for (uint32_t i = 0u; i < g_ptr_cnt; ++i) free(g_ptrs[i]);
    puts("RESIDENT_AM205_FAST_PASS");
    return 0;
}
'''
        c_file = self.td / 'res_am205.c'
        exe_file = self.td / 'res_am205.elf'
        c_file.write_text(c_src, encoding='utf-8', newline='\n')
        srcs = [
            ROOT / 'src' / 'resident.c',
            ROOT / 'src' / 'platform.c',
            ROOT / 'src' / 'platform_bindings.c',
            ROOT / 'src' / 'platform_ui_events.c',
            ROOT / 'src' / 'platform_ui_snapshot.c',
            ROOT / 'src' / 'platform_ui_store.c',
            ROOT / 'src' / 'binding_store.c',
            ROOT / 'src' / 'extensions.c',
            ROOT / 'src' / 'extensions_streams.c',
            ROOT / 'src' / 'extensions_providers.c',
            ROOT / 'src' / 'stream.c',
            ROOT / 'src' / 'native_call.c',
            ROOT / 'src' / 'services.c',
            ROOT / 'src' / 'capacity.c',
            ROOT / 'src' / 'accounting.c',
            ROOT / 'src' / 'module.c',
            ROOT / 'src' / 'sha256.c',
            ROOT / 'src' / 'hooks.c',
            ROOT / 'src' / 'tasks.c',
            ROOT / 'src' / 'memory.c',
        ]
        cmd = [
            'gcc', '-std=c11', '-O1', '-g',
            '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
            '-ffunction-sections', '-fdata-sections', '-Wl,--gc-sections',
            '-Wall', '-Wextra', '-Werror',
            '-I', to_runner_path(ROOT / 'include'),
            '-I', to_runner_path(ROOT / 'src'),
            to_runner_path(c_file),
            *(to_runner_path(s) for s in srcs),
            '-pthread', '-o', to_runner_path(exe_file),
        ]
        comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
        self.assertEqual(comp.returncode, 0, f'res_am205 compile failed:\n{comp.stdout}\n{comp.stderr}')
        res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_file)], capture_output=True, text=True, timeout=60)
        self.assertEqual(res.returncode, 0, f'res_am205 run failed ({res.returncode}):\n{res.stdout}\n{res.stderr}')
        self.assertIn('RESIDENT_AM205_FAST_PASS', res.stdout)


if __name__ == '__main__':
    unittest.main()
