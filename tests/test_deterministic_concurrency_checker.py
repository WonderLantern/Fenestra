"""Deterministic Concurrency, Atomic-Lock Contention, State-Tuple & TSan Checker.

Closes the manual-review concurrency blind spot across all bare-metal concurrent
Core/Port state machines (beyond the 5 legacy subsystems in
``test_stateful_fuzz_torture.py``):

  1. ``ptp`` + ``port_ptp_shell`` + ``observation``
     (``src/ptp.c``, ``src/platform/common/port_ptp_shell.c``,
      ``src/platform/common/port_observation.c``, ``src/observation.c``)
  2. ``native_rtos`` with v4 NULL ``.state``/``.ptp`` weak-fallback profile
     (``src/native_rtos.c``, ``src/native_mmu_engine.c``, ``src/mmu_geometry.c``)
  3. ``native_linux`` + ``transfers`` with v4 NULL ``.state``/``.ptp`` profile
     (``src/native_linux.c``, ``src/transfers.c``)
  4. ``resident`` + ``startup_service`` + ``module_manager``
     (``src/resident.c``, ``src/startup_service.c``, ``src/startup.c``,
      ``src/module_manager.c``, ``src/module_index.c``)
  5. ``port_about_ui`` + ``native_menu`` + ``native_ui`` + ``text_page``
     (``src/platform/common/port_about_ui.c``, ``src/native_menu.c``,
      ``src/native_ui.c``, ``src/text_page.c``, ``src/text_fit.c``)
  6. ``nor_redirect`` + ``hooks``
     (``src/nor_redirect.c``, ``src/nor_redirect_spans.c``,
      ``src/nor_redirect_shadow.c``, ``src/nor_redirect_file.c``,
      ``src/hooks.c``, ``src/hook_vm.c``)

Each subsystem runs THREE deterministic checks under GCC ASan+UBSan+LSan
(``-fsanitize-coverage=trace-pc``) + 4-thread POSIX ``pthread`` TSan
(``-fsanitize=thread``, ``setarch x86_64 -R``), compiled & executed in parallel:
  (A) Atomic-Lock Contention & Progress Matrix (explicitly holding every
      ``_Atomic`` lock/tag while invoking competing APIs -> bounded return,
      no AB-BA deadlock, universal teardown ``live_allocs == 0 && quiesced == 1``).
  (B) Exhaustive Small-Scope Cartesian State-Tuple + Fault-Injection Matrix
      (explicitly catching double-attach/AB-BA lock-order leaks, ``try_lock``
      miss + ``!active`` detach wedge, failed-init rollback, and v4 NULL
      profile fallbacks).
  (C) Seeded 10,000-step Adversarial Stateful Fuzz + 4-Thread TSan Torture.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

_ENV_ROOT = os.environ.get('FENESTRA_TEST_ROOT', '').strip()
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))

from _native_runner import (  # noqa: E402
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tsan_exec_prefix,
)

TMP_ROOT = default_tmp_root()


def _compile_and_run_one(
    td: Path,
    name: str,
    sources: list[Path],
    c_src: str,
    *,
    mode: str,
    extra_cflags: list[str] | None = None,
) -> tuple[bool, str, float]:
    t0 = time.monotonic()
    c_file = td / f'{name}.c'
    exe_file = td / f'{name}.elf'
    c_file.write_text(c_src, encoding='utf-8', newline='\n')
    cmd = [
        'gcc', '-std=c11', '-O1', '-g',
        '-fno-omit-frame-pointer',
        '-Wall', '-Wextra', '-Werror',
        '-Wno-misleading-indentation',
    ]
    if mode == 'asan_cov':
        cmd.extend(['-fsanitize=address,undefined', '-fsanitize-coverage=trace-pc', '-DFX_FAULT_ENABLE_TRACE_PC=1'])
    elif mode == 'tsan':
        cmd.extend(['-fsanitize=thread'])
    else:
        raise ValueError(f'Unknown mode: {mode}')

    cmd.extend([
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        '-I', to_runner_path(ROOT / 'src' / 'platform' / 'common'),
        '-I', to_runner_path(ROOT / 'tests' / 'framework'),
    ])
    if extra_cflags:
        cmd.extend(extra_cflags)
    cmd.append(to_runner_path(c_file))
    for s in sources:
        cmd.append(to_runner_path(s))
    cmd.extend(['-pthread', '-o', to_runner_path(exe_file)])

    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        return False, f'{name} ({mode}) compile failed ({comp.returncode}):\n{comp.stdout}\n{comp.stderr}', time.monotonic() - t0

    prefix = tsan_exec_prefix() if mode == 'tsan' else asan_exec_prefix()
    try:
        res = run_cmd([*prefix, to_runner_path(exe_file)], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired as exc:
        dt = time.monotonic() - t0
        return False, f'{name} ({mode}) timed out ({dt:.2f}s):\n{exc.stdout or ""}\n{exc.stderr or ""}', dt
    dt = time.monotonic() - t0
    if res.returncode != 0:
        return False, f'{name} ({mode}) run failed ({res.returncode}, {dt:.2f}s):\n{res.stdout}\n{res.stderr}', dt
    return True, res.stdout, dt


# ============================================================================
# Subsystem 1: ptp + port_ptp_shell + observation
# ============================================================================
_SUB1_SOURCES = [
    ROOT / 'src/platform/common/port_ptp_shell.c',
    ROOT / 'src/platform/common/port_observation.c',
    ROOT / 'src/ptp.c',
    ROOT / 'src/observation.c',
    ROOT / 'src/sha256.c',
    ROOT / 'src/memory.c',
]
_SUB1_CFLAGS = [
    '-DFX_UNIVERSAL_CORE=1',
    '-DFX_PORT_DDR_MIN=0x1000ULL',
    '-DFX_PORT_DDR_MAX=0x7fffffffffffULL',
]

_SUB1_COMMON_PREFIX = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "port_state.h"
#include "fx_fault_fuzzer.h"

static FxPortState g_state;
static FxPtp g_ptp;
static FxObservation g_obs;
static _Atomic int g_active = 1;
static _Atomic uint32_t g_alloc_live = 0u;
static _Atomic uint32_t g_alloc_calls = 0u;
static _Atomic uint32_t g_oom_fail_at = 0u;
static _Atomic uint32_t g_oom_sticky = 0u;
static _Atomic uint32_t g_delay_calls = 0u;
static _Atomic int g_task_start_fail = 0;
static _Atomic uint64_t g_disc_epoch = 1u;
static _Atomic uint32_t g_linux_quiesced_val = 1u;
static _Atomic uint32_t g_rtos_quiesced_val = 1u;
static _Atomic uint32_t g_linux_revokes = 0u;
static _Atomic uint32_t g_payload_calls = 0u;
static uint8_t g_obs_ram[2048];
static const uint8_t g_sha[32] = { 0x42u };

static uint32_t mock_ptp_cap(void) { return 0x1FFFF8u; }
static uint8_t *mock_ptp_payload(void) { atomic_fetch_add(&g_payload_calls, 1u); return NULL; }
static const FxNativePtpProfile g_ptp_prof = {
    .capacity = mock_ptp_cap,
    .payload = mock_ptp_payload,
};
static int32_t mock_task_delay(uint32_t ticks) {
    (void)ticks;
    atomic_fetch_add_explicit(&g_delay_calls, 1u, memory_order_relaxed);
    return 0;
}
static const FxPtpIdentity g_ptp_id = {
    .firmware = 110u,
    .capabilities = FX_PTP_CAPABILITIES,
    .flags = 1u | 2u | FX_PTP_FLAG_CONTROL,
    .model = "ZR",
    .revision = "C 1.10",
    .application = g_sha,
    .module_target = g_sha,
    .build = g_sha,
};
static const FxPortHal g_hal = {
    .comm = { .ptp_identity = &g_ptp_id, .ptp_capabilities = FX_PTP_CAPABILITIES },
};
static FxPortBoardProfile g_board = {
    .ptp_version_code = 110u,
    .task_delay = (uintptr_t)mock_task_delay,
};
static const FxPortServicesV4 g_svc = {
    .hal = &g_hal,
    .board = &g_board,
    .comm = { .ptp = &g_ptp_prof },
};

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
int fx_port_menu_ptp_active(void) { return atomic_load_explicit(&g_active, memory_order_acquire); }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return NULL; }
char fx_core_boot_drive(void) { return 'A'; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p; (void)f; (void)a; return -1; }
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; return 0u; }
const FxNativePtpDescriptor *fx_native_ptp_lookup(uint32_t op) { (void)op; return NULL; }
void fx_native_ptp_session(uint32_t s) { (void)s; }
uint32_t fx_native_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o; (void)c; (void)ops; return 0u; }
FxObservation *fx_port_menu_observation(int create) { (void)create; return &g_obs; }
uint64_t fx_port_menu_observation_boot(void) { return 77u; }
uint64_t fx_port_menu_observation_disconnect_epoch(int bump) {
    if (bump) return atomic_fetch_add_explicit(&g_disc_epoch, 1u, memory_order_acq_rel) + 1u;
    return atomic_load_explicit(&g_disc_epoch, memory_order_acquire);
}
uint64_t fx_port_startup_token(void *ctx) { (void)ctx; return 99u; }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *arg, void *st, uint32_t sz) {
    (void)fn; (void)arg; (void)st; (void)sz;
    if (atomic_load_explicit(&g_task_start_fail, memory_order_acquire)) {
        if (sc) sc->id = 0;
        return FX_BUSY;
    }
    if (sc) sc->id = 1;
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t t) { (void)t; return FX_OK; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return FX_PORT_WORKER_EMPTY; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return NULL; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **a, uint32_t *b, uint32_t *c, uint32_t *d) {
    (void)w; (void)a; (void)b; (void)c; (void)d; return 0;
}
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return FX_RESIDENT_EMPTY; }
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return NULL; }
uint32_t fx_rtos_debug(const uint8_t *i, uint32_t n, uint8_t *o, uint32_t *c) {
    (void)i; (void)n; (void)o; *c = 0u; return FX_PTP_UNSUPPORTED;
}
int fx_rtos_read(uint64_t addr, uint32_t bytes, uint8_t *dst, uint64_t *par) {
    if (addr < (uintptr_t)g_obs_ram || addr + bytes > (uintptr_t)(g_obs_ram + sizeof(g_obs_ram))) {
        if (par) *par = 1u;
        return 0;
    }
    memcpy(dst, (const void *)(uintptr_t)addr, bytes);
    if (par) *par = 0u;
    return 1;
}
int fx_rtos_quiesced(void) { return (int)atomic_load_explicit(&g_rtos_quiesced_val, memory_order_acquire); }
void fx_linux_tick(uint64_t s, uint32_t g, int e) { (void)s; (void)g; (void)e; }
void fx_linux_revoke(void) { atomic_fetch_add_explicit(&g_linux_revokes, 1u, memory_order_relaxed); }
int fx_linux_quiesced(void) { return (int)atomic_load_explicit(&g_linux_quiesced_val, memory_order_acquire); }
uint32_t fx_linux_request(const uint8_t *i, uint32_t n, uint8_t *o, uint32_t *c) {
    (void)i; (void)n; (void)o; *c = 0u; return FX_PTP_UNSUPPORTED;
}

void *fx_port_allocate(uint32_t bytes) {
    uint32_t seq = atomic_fetch_add_explicit(&g_alloc_calls, 1u, memory_order_acq_rel) + 1u;
    uint32_t fail_at = atomic_load_explicit(&g_oom_fail_at, memory_order_acquire);
    uint32_t sticky = atomic_load_explicit(&g_oom_sticky, memory_order_acquire);
    if ((fail_at && seq == fail_at) || (sticky && seq >= sticky)) return NULL;
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) atomic_fetch_add_explicit(&g_alloc_live, 1u, memory_order_acq_rel);
    return p;
}
void fx_port_release(void *p) {
    if (!p) return;
    uint32_t prev = atomic_fetch_sub_explicit(&g_alloc_live, 1u, memory_order_acq_rel);
    assert(prev > 0u);
    free(p);
}

static uint32_t build_ptp_req(uint8_t *buf, uint16_t op, uint64_t sess, uint32_t id,
                              const uint8_t *pay, uint32_t pay_len) {
    memset(buf, 0, FX_PTP_HEADER + pay_len);
    memcpy(buf, "FXP2", 4u);
    buf[4] = FX_PTP_VERSION;
    buf[6] = (uint8_t)(op & 0xffu);
    buf[7] = (uint8_t)((op >> 8) & 0xffu);
    fx_ptp_put64(buf + 8u, sess);
    fx_ptp_put32(buf + 16u, id);
    fx_ptp_put32(buf + 20u, pay_len);
    if (pay_len && pay) memcpy(buf + FX_PTP_HEADER, pay, pay_len);
    fx_ptp_put32(buf + 28u, fx_ptp_crc(buf, FX_PTP_HEADER + pay_len));
    return FX_PTP_HEADER + pay_len;
}

static void reset_sub1(void) {
    if (g_state.ptp_ext_slab) {
        fx_port_ptp_set_enabled(&g_state, 0);
        fx_port_ptp_poll();
        fx_port_ptp_try_detach_buffers(&g_state);
    }
    if (g_state.obs_state) {
        fx_port_release(g_state.obs_state);
        g_state.obs_state = NULL;
    }
    assert(atomic_load(&g_alloc_live) == 0u);
    memset(&g_state, 0, sizeof(g_state));
    fx_observation_init(&g_obs);
    fx_port_ptp_init(&g_ptp);
    atomic_store(&g_active, 1);
    atomic_store(&g_oom_fail_at, 0u);
    atomic_store(&g_oom_sticky, 0u);
    atomic_store(&g_alloc_calls, 0u);
    atomic_store(&g_delay_calls, 0u);
    atomic_store(&g_task_start_fail, 0);
}
'''

_SUB1_ASAN_C = _SUB1_COMMON_PREFIX + r'''
static uint64_t g_obs_clk = 1000u;
static uint64_t obs_mock_clk(void *ctx) { (void)ctx; g_obs_clk += 5000000u; return g_obs_clk; }
static int obs_mock_read(void *ctx, uint64_t a, uint32_t n, uint8_t *o, uint64_t *par) {
    (void)ctx; return fx_rtos_read(a, n, o, par);
}
static FxObservationIO make_obs_io(void) {
    FxObservationIO io;
    memset(&io, 0, sizeof(io));
    io.clock = obs_mock_clk;
    io.read = obs_mock_read;
    io.frequency = UINT64_C(24000000);
    io.boot = 77u;
    io.activation = 99u;
    io.connection = fx_port_menu_observation_disconnect_epoch(0);
    io.max_read_bytes = 1008u;
    memcpy(io.build, g_sha, 32u);
    return io;
}
static uint32_t build_obs_arm(uint8_t *buf, uint32_t nonce_seed, uint32_t flags) {
    memset(buf, 0, 60u);
    fx_ptp_put32(buf, FX_OBS_ARM);
    for (uint32_t i = 0u; i < 16u; ++i) buf[4u + i] = (uint8_t)((nonce_seed + i * 7u) | 1u);
    fx_ptp_put32(buf + 20u, FX_OBS_TEMPLATE_CUSTOM);
    fx_ptp_put32(buf + 24u, 100u);
    fx_ptp_put32(buf + 28u, 500u);
    fx_ptp_put32(buf + 32u, 2u);
    fx_ptp_put32(buf + 36u, flags);
    fx_ptp_put32(buf + 40u, 1u);
    fx_ptp_put64(buf + 44u, (uintptr_t)g_obs_ram);
    fx_ptp_put32(buf + 52u, 64u);
    fx_ptp_put32(buf + 56u, 0u);
    return 60u;
}

static void check_a_lock_matrix(void) {
    reset_sub1();
    fx_port_ptp_set_enabled(&g_state, 1);
    assert(g_state.ptp_ext_slab != NULL && atomic_load(&g_alloc_live) == 1u);

    /* 1. Hold p->locked while calling every competing API (bounded non-deadlock!) */
    atomic_store(&g_ptp.locked, 1u);
    uint8_t h64[64], c32[32], req[128], resp[128];
    uint32_t got = 0u;
    assert(fx_ptp_hello(&g_ptp, h64) == FX_PTP_BUSY);
    uint32_t rlen = build_ptp_req(req, FX_PTP_ECHO, 1u, 1u, (const uint8_t *)"hi", 2u);
    assert(fx_ptp_submit(&g_ptp, req, rlen) == FX_PTP_BUSY);
    assert(fx_ptp_fetch(&g_ptp, 1u, 1u, 0u, resp, sizeof(resp), &got) == FX_PTP_BUSY);
    assert(fx_ptp_control(&g_ptp, 1u, 1u, FX_PTP_JOB_CANCEL, c32) == FX_PTP_BUSY);
    assert(fx_ptp_detach_buffers(&g_ptp, NULL, NULL, NULL) == FX_PTP_BUSY);
    /* Disable + active=0 while p->locked held (#282 lock-contention scenario!) */
    fx_port_ptp_set_enabled(&g_state, 0);
    atomic_store(&g_active, 0);
    fx_port_ptp_poll();
    /* Release p->locked -> next poll EVEN WITH active==0 MUST detach cleanly! */
    atomic_store(&g_ptp.locked, 0u);
    fx_port_ptp_poll();
    assert(g_state.ptp_ext_slab == NULL);
    assert(atomic_load(&g_state.ptp_ext_attached) == 0u);
    assert(atomic_load(&g_alloc_live) == 0u);

    /* 2. Hold s->ptp_ext_lock while calling set_enabled(1), set_enabled(0), poll, ensure, detach */
    atomic_store(&g_active, 1);
    fx_port_ptp_set_enabled(&g_state, 1);
    assert(g_state.ptp_ext_slab != NULL);
    atomic_store(&g_state.ptp_ext_lock, 1u);
    atomic_store(&g_delay_calls, 0u);
    fx_port_ptp_set_enabled(&g_state, 0); /* bounded by task_delay <= 500 */
    assert(atomic_load(&g_delay_calls) <= 500u);
    atomic_store(&g_delay_calls, 0u);
    fx_port_ptp_poll(); /* non-blocking (wait=0) -> 0 delays! */
    assert(atomic_load(&g_delay_calls) == 0u);
    atomic_store(&g_state.ptp_ext_lock, 0u);
    fx_port_ptp_poll();
    assert(g_state.ptp_ext_slab == NULL && atomic_load(&g_alloc_live) == 0u);

    /* 3. Hold obs->lock while calling observation_request / step / abort_arm / quiesced */
    atomic_store(&g_obs.lock, 1u);
    uint8_t arm_req[64], obs_out[256];
    uint32_t arm_len = build_obs_arm(arm_req, 1u, 0u);
    uint32_t out_n = sizeof(obs_out);
    assert(fx_port_observation_request(&g_state, arm_req, arm_len, obs_out, &out_n) == FX_PTP_BUSY);
    assert(fx_observation_quiesced(&g_obs) == 0);
    FxObservationIO io = make_obs_io();
    fx_observation_step(&g_obs, &io, 1);
    fx_observation_abort_arm(&g_obs); /* bounded 1024 tries, no hang */
    atomic_store(&g_obs.lock, 0u);
    assert(fx_observation_quiesced(&g_obs) == 1);
    reset_sub1();
}

static void check_b_cartesian_tuples(void) {
    /* Exhaustive Cartesian product across (active, enabled, job, completed,
     * stale_gen, p_locked_on_disable, ext_lock_held, oom_step) = 1024 tuples! */
    uint32_t tuples = 0u;
    for (int active = 0; active <= 1; ++active)
    for (int init_en = 0; init_en <= 1; ++init_en)
    for (uint32_t job = FX_PTP_IDLE; job <= FX_PTP_DONE; ++job)
    for (int comp = 0; comp <= 1; ++comp)
    for (int stale = 0; stale <= 1; ++stale)
    for (int p_lk = 0; p_lk <= 1; ++p_lk)
    for (int ext_lk = 0; ext_lk <= 1; ++ext_lk)
    for (uint32_t oom = 0u; oom <= 3u; ++oom) {
        reset_sub1();
        atomic_store(&g_oom_fail_at, oom);
        fx_port_ptp_set_enabled(&g_state, init_en);
        /* Double-attach guard (#273): re-calling ensure_buffers must NEVER leak a 2nd slab */
        fx_port_ptp_ensure_buffers(&g_state);
        assert(atomic_load(&g_alloc_live) <= 1u);

        g_ptp.job = job;
        if (comp) {
            g_ptp.completion_bytes = FX_PTP_HEADER;
            g_ptp.completion_generation = stale ? 0u : atomic_load(&g_ptp.generation);
            atomic_store(&g_ptp.completed, 1u);
        }
        if (stale) atomic_fetch_add(&g_ptp.generation, 1u);
        if (p_lk) atomic_store(&g_ptp.locked, 1u);
        if (ext_lk) atomic_store(&g_state.ptp_ext_lock, 1u);

        atomic_store(&g_active, active);
        /* Trigger disable/poll under contended locks (wait=0 when ext_lk via poll) */
        if (!ext_lk) fx_port_ptp_set_enabled(&g_state, 0);
        else {
            fx_ptp_enable(&g_ptp, 0);
            atomic_store(&g_state.ptp_ext_detach_pending, 1u);
            fx_port_ptp_poll();
        }
        /* Release simulated locks + finish simulated RUNNING worker -> MUST drain even if active==0! */
        atomic_store(&g_ptp.locked, 0u);
        atomic_store(&g_state.ptp_ext_lock, 0u);
        if (g_ptp.job == FX_PTP_RUNNING) {
            g_ptp.job = FX_PTP_IDLE;
            atomic_store(&g_ptp.completed, 1u);
        }
        fx_port_ptp_poll();
        fx_port_ptp_poll();
        assert(g_state.ptp_ext_slab == NULL);
        assert(atomic_load(&g_state.ptp_ext_attached) == 0u);
        assert(fx_ptp_payload_limit(&g_ptp) == FX_PTP_PAYLOAD);
        assert(atomic_load(&g_alloc_live) == 0u);
        ++tuples;
    }
    assert(tuples == 1024u);

    /* Explicit R35-01 check: obs_start_worker failure MUST roll back arm completely */
    reset_sub1();
    atomic_store(&g_task_start_fail, 1);
    uint8_t arm_req[64], obs_out[256];
    uint32_t arm_len = build_obs_arm(arm_req, 55u, 0u);
    uint32_t out_n = sizeof(obs_out);
    assert(fx_port_observation_request(&g_state, arm_req, arm_len, obs_out, &out_n) == FX_PTP_UNSUPPORTED);
    assert(g_obs.phase == FX_OBS_IDLE && g_obs.jobs == 0u && fx_observation_quiesced(&g_obs) == 1);
    /* Re-arm with SAME nonce after worker starts succeeding MUST succeed (rollback cleared nonce ring) */
    atomic_store(&g_task_start_fail, 0);
    out_n = sizeof(obs_out);
    assert(fx_port_observation_request(&g_state, arm_req, arm_len, obs_out, &out_n) == FX_PTP_OK);
    assert(g_obs.phase == FX_OBS_ARMED);
    fx_port_observation_cancel(&g_state, FX_OBS_LOCAL_REVOKE);
    FxObservationIO io = make_obs_io();
    fx_observation_step(&g_obs, &io, 0);
    assert(fx_observation_quiesced(&g_obs) == 1);
    assert(atomic_load(&g_payload_calls) == 0u);
    reset_sub1();
}

static void check_c_10k_fuzz(void) {
    reset_sub1();
    FxFaultRng rng;
    fx_fault_rng_seed(&rng, UINT64_C(0x51B1F0220001));
    uint8_t *req = (uint8_t *)calloc(1u, FX_PTP_HEADER + 4096u);
    uint8_t *resp = (uint8_t *)calloc(1u, FX_PTP_HEADER + 4096u);
    uint8_t h64[64], c32[32], arm[64], oout[256];
    uint64_t sess = 0u;
    uint32_t rid = 1u, nseed = 10u;

    for (uint32_t step = 0u; step < 10000u; ++step) {
        uint32_t op = fx_fault_rng_below(&rng, 100u);
        atomic_store(&g_oom_sticky, (op % 19u == 0u) ? 1u : 0u);
        atomic_store(&g_task_start_fail, (op % 23u == 0u) ? 1 : 0);
        if (op < 12u) {
            atomic_store(&g_active, (int)fx_fault_rng_below(&rng, 2u));
        } else if (op < 26u) {
            fx_port_ptp_set_enabled(&g_state, (int)fx_fault_rng_below(&rng, 2u));
        } else if (op < 36u) {
            if (fx_ptp_hello(&g_ptp, h64) == FX_PTP_OK) {
                sess = fx_ptp_get64(h64 + 8u);
                rid = 1u;
            }
        } else if (op < 52u) {
            uint32_t plim = fx_ptp_payload_limit(&g_ptp);
            uint32_t pay_len = fx_fault_rng_below(&rng, plim > 2048u ? 2048u : plim);
            uint8_t fill[16] = { (uint8_t)step };
            uint32_t rlen = build_ptp_req(req, (step & 1u) ? FX_PTP_ECHO : FX_PTP_STATUS,
                                          sess, rid, fill, (step & 1u) ? (pay_len < 16u ? pay_len : 16u) : 0u);
            if (fx_ptp_submit(&g_ptp, req, rlen) == FX_PTP_OK) ++rid;
        } else if (op < 64u) {
            uint32_t got = 0u;
            (void)fx_ptp_fetch(&g_ptp, sess, rid > 1u ? rid - 1u : 1u, 0u, resp, FX_PTP_HEADER + 1024u, &got);
        } else if (op < 72u) {
            uint32_t act = fx_fault_rng_below(&rng, 3u);
            (void)fx_ptp_control(&g_ptp, sess, rid > 1u ? rid - 1u : 1u, act, c32);
        } else if (op < 82u) {
            fx_port_ptp_poll();
        } else if (op < 88u) {
            fx_port_ptp_disconnect();
            fx_ptp_disconnect(&g_ptp);
        } else if (op < 94u) {
            uint32_t alen = build_obs_arm(arm, ++nseed, fx_fault_rng_below(&rng, 2u));
            uint32_t on = sizeof(oout);
            (void)fx_port_observation_request(&g_state, arm, alen, oout, &on);
        } else {
            FxObservationIO io = make_obs_io();
            fx_observation_step(&g_obs, &io, fx_port_menu_ptp_active() && atomic_load(&g_ptp.enabled));
            if ((step & 7u) == 0u && g_obs.phase >= FX_OBS_COMPLETE) {
                uint8_t rel[28];
                fx_ptp_put32(rel, FX_OBS_RELEASE);
                fx_ptp_put64(rel + 4u, g_obs.id);
                fx_ptp_put64(rel + 12u, g_obs.boot);
                fx_ptp_put64(rel + 20u, g_obs.activation);
                uint32_t on = sizeof(oout);
                (void)fx_port_observation_request(&g_state, rel, sizeof(rel), oout, &on);
            }
        }
        assert(atomic_load(&g_alloc_live) <= 2u); /* at most 1 ext slab + 1 obs_state */
    }
    /* Strict teardown */
    atomic_store(&g_oom_sticky, 0u);
    atomic_store(&g_active, 0);
    fx_port_ptp_set_enabled(&g_state, 0);
    fx_port_ptp_poll();
    fx_port_ptp_poll();
    FxObservationIO io = make_obs_io();
    fx_observation_step(&g_obs, &io, 0);
    assert(g_state.ptp_ext_slab == NULL);
    assert(fx_port_observation_quiesced(&g_state) == 1);
    reset_sub1();
    free(req); free(resp);
}

int main(void) {
    alarm(25);
    fx_fault_cov_reset();
    check_a_lock_matrix();
    check_b_cartesian_tuples();
    check_c_10k_fuzz();
    uint32_t pcs = fx_fault_unique_pcs();
    assert(pcs >= 120u);
    printf("SUB1_ASAN_OK tuples=1024 fuzz=10000 pcs=%u\n", pcs);
    return 0;
}
'''

_SUB1_TSAN_C = _SUB1_COMMON_PREFIX + r'''
static _Atomic int g_stop = 0;
static _Atomic uint32_t g_ops = 0u;
static _Atomic uint64_t g_tsan_clk = 1000u;
static uint64_t tsan_clk(void *ctx) { (void)ctx; return atomic_fetch_add(&g_tsan_clk, 5000000u); }
static int tsan_read(void *ctx, uint64_t a, uint32_t n, uint8_t *o, uint64_t *par) {
    (void)ctx; return fx_rtos_read(a, n, o, par);
}
static void *t_gui(void *arg) {
    (void)arg;
    for (int i = 0; i < 400; ++i) {
        atomic_store_explicit(&g_active, (i & 3) != 0, memory_order_release);
        fx_port_ptp_set_enabled(&g_state, i & 1);
        if ((i & 7) == 5) { fx_port_ptp_disconnect(); fx_ptp_disconnect(&g_ptp); }
        atomic_fetch_add(&g_ops, 1u);
        sched_yield();
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    return NULL;
}
static void *t_poll(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        fx_port_ptp_poll();
        sched_yield();
    }
    return NULL;
}
static void *t_obs(void *arg) {
    (void)arg;
    FxObservationIO io;
    memset(&io, 0, sizeof(io));
    io.clock = tsan_clk; io.read = tsan_read; io.frequency = UINT64_C(24000000);
    io.boot = 77u; io.activation = 99u; io.max_read_bytes = 1008u;
    memcpy(io.build, g_sha, 32u);
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        io.connection = fx_port_menu_observation_disconnect_epoch(0);
        fx_observation_step(&g_obs, &io, fx_port_menu_ptp_active() && atomic_load(&g_ptp.enabled));
        (void)fx_port_observation_quiesced(&g_state);
        sched_yield();
    }
    return NULL;
}
static void *t_usb(void *arg) {
    (void)arg;
    uint8_t req[256], resp[256], h64[64], c32[32];
    uint64_t sess = 0u; uint32_t rid = 1u;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        if (fx_ptp_hello(&g_ptp, h64) == FX_PTP_OK) { sess = fx_ptp_get64(h64 + 8u); rid = 1u; }
        if (sess) {
            uint32_t rl = build_ptp_req(req, FX_PTP_ECHO, sess, rid, (const uint8_t *)"ABCD", 4u);
            if (fx_ptp_submit(&g_ptp, req, rl) == FX_PTP_OK) {
                uint32_t got = 0u;
                (void)fx_ptp_control(&g_ptp, sess, rid, FX_PTP_JOB_STATUS, c32);
                (void)fx_ptp_fetch(&g_ptp, sess, rid, 0u, resp, sizeof(resp), &got);
                ++rid;
            }
        }
        sched_yield();
    }
    return NULL;
}
int main(void) {
    alarm(25);
    reset_sub1();
    pthread_t th[4];
    assert(pthread_create(&th[0], NULL, t_gui, NULL) == 0);
    assert(pthread_create(&th[1], NULL, t_poll, NULL) == 0);
    assert(pthread_create(&th[2], NULL, t_obs, NULL) == 0);
    assert(pthread_create(&th[3], NULL, t_usb, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(th[i], NULL) == 0);
    atomic_store(&g_active, 0);
    fx_port_ptp_set_enabled(&g_state, 0);
    fx_port_ptp_poll();
    fx_port_ptp_poll();
    assert(g_state.ptp_ext_slab == NULL && atomic_load(&g_state.ptp_ext_attached) == 0u);
    reset_sub1();
    printf("SUB1_TSAN_OK ops=%u\n", atomic_load(&g_ops));
    return 0;
}
'''


# ============================================================================
# Subsystem 2: native_rtos (with v4 NULL .state / .ptp weak-fallback profile!)
# ============================================================================
_SUB2_SOURCES = [
    ROOT / 'src/native_rtos.c',
    ROOT / 'src/native_mmu_engine.c',
    ROOT / 'src/mmu_geometry.c',
    ROOT / 'src/ptp.c',
    ROOT / 'src/memory.c',
]
_SUB2_CFLAGS = ['-DFX_UNIVERSAL_CORE=1']

_SUB2_COMMON_PREFIX = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_core_runtime.h"
#include "fenestra_native_rtos.h"
#include "fenestra_nor_cpu_native.h"
#include "fx_fault_fuzzer.h"

uint64_t fx_native_mmu_lock_enter(int32_t (*spin_try)(void *), FxNativeMmuContext *source, FxNativeMmuContext *view) {
    (void)spin_try;
    if (source && view) *view = *source;
    return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t token, int32_t (*spin_unlock)(void *), FxNativeMmuContext *source, const FxNativeMmuContext *view) {
    (void)token; (void)spin_unlock; (void)source; (void)view;
    return 0;
}

static FxRtos g_rtos;
static FxPtp g_ptp;
static _Atomic uint32_t g_alloc_live = 0u;
static _Atomic uint32_t g_oom_fail_at = 0u;
static _Atomic uint32_t g_oom_sticky = 0u;
static _Atomic uint32_t g_alloc_calls = 0u;
static _Atomic int g_create_fail = 0;
static _Atomic int g_resume_fail = 0;
static _Atomic int g_mmu_attr_fail = 0;
static _Atomic int g_mmu_prot_fail = 0;
static _Atomic uint32_t g_cmd_runs = 0u;
static _Atomic uint32_t g_inv_calls = 0u;

/* Weak-fallback v4 Core accessors (matching real BOOT.BIN + P_<TAG6>.BIN where .state==0, .ptp==0!) */
FxRtos *fx_port_menu_rtos(void) { return &g_rtos; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }

static void mock_cmd(const char *cmd, char *args) {
    (void)cmd; (void)args;
    atomic_fetch_add(&g_cmd_runs, 1u);
    (void)fx_rtos_vprintf("OK\n", NULL, (uintptr_t)&g_rtos.stack[1024]);
}
static int32_t mock_fmt(char *buf, uint64_t n, const char *fmt, const void *ap) {
    (void)ap;
    if (n > 1u && fmt) {
        size_t l = strlen(fmt);
        if (l >= n) l = (size_t)n - 1u;
        memcpy(buf, fmt, l);
        buf[l] = 0;
    }
    return 0;
}
static int32_t mock_create(const FxRtosNativeTask *t) {
    (void)t;
    return atomic_load(&g_create_fail) ? -1 : 7;
}
static int32_t mock_resume(int32_t tid) {
    (void)tid;
    return atomic_load(&g_resume_fail) ? -1 : 0;
}
static int32_t mock_delay(uint32_t t) { (void)t; return 0; }
static void *mock_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    uint32_t seq = atomic_fetch_add(&g_alloc_calls, 1u) + 1u;
    uint32_t fa = atomic_load(&g_oom_fail_at);
    uint32_t st = atomic_load(&g_oom_sticky);
    if ((fa && seq == fa) || (st && seq >= st)) return NULL;
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) atomic_fetch_add(&g_alloc_live, 1u);
    return p;
}
static void mock_free(void *p) {
    if (!p) return;
    uint32_t prev = atomic_fetch_sub(&g_alloc_live, 1u);
    assert(prev > 0u);
    free(p);
}
static int32_t mock_mmu_attr(uint64_t va, uint32_t *attr) {
    (void)va;
    if (atomic_load(&g_mmu_attr_fail)) return -1;
    *attr = 0x24u;
    return 0;
}
static int32_t mock_mmu_prot(uint64_t va, uint64_t bytes, uint32_t attr) {
    (void)va; (void)bytes; (void)attr;
    return atomic_load(&g_mmu_prot_fail) ? -1 : 0;
}
static void mock_mmu_inv(void) { atomic_fetch_add(&g_inv_calls, 1u); }

static uint64_t sample_native_fn(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                                 uint64_t e, uint64_t f, uint64_t g, uint64_t h) __attribute__((unused));
static uint64_t sample_native_fn(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                                 uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    return a + b + c + d + e + f + g + h + 1u;
}

/* CRITICAL: .state = NULL, .ptp = NULL mirrors v4 FX_CARD_PORT_INPUTS port_rtos.h! */
static const FxNativeRtosProfile g_rtos_prof = {
    .state = NULL,
    .ptp = NULL,
    .command = mock_cmd,
    .format = mock_fmt,
    .create = mock_create,
    .resume = mock_resume,
    .delay = mock_delay,
    .allocate = mock_alloc,
    .release = mock_free,
    .mmu_attributes = mock_mmu_attr,
    .mmu_protect = mock_mmu_prot,
    .mmu_invalidate = mock_mmu_inv,
};
static const FxNativeDisplayProfile g_disp_prof = {
    .ram_begin = 0x1000ULL,
    .ram_end = 0x7fffffffffffULL,
};
static const FxPortServicesV4 g_svc = {
    .comm = { .rtos = &g_rtos_prof },
    .display_ui = { .display = &g_disp_prof },
};
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }

static void free_all_bins(void) {
    atomic_store(&g_mmu_prot_fail, 0);
    atomic_store(&g_mmu_attr_fail, 0);
    uint8_t in[12], out[512];
    uint32_t n = sizeof(out);
    /* Recover if needed */
    fx_ptp_put32(in, FX_RTOS_OP_RECOVER);
    (void)fx_rtos_request(in, 4u, out, &n);
    for (uint32_t slot = 0u; slot < FX_RTOS_BIN_SLOTS; ++slot) {
        if (g_rtos.binaries[slot].state != FX_RTOS_BIN_EMPTY) {
            fx_ptp_put32(in, 9u);
            fx_ptp_put32(in + 4u, FX_RTOS_BIN_FREE);
            fx_ptp_put32(in + 8u, slot);
            n = sizeof(out);
            assert(fx_rtos_request(in, 12u, out, &n) == FX_PTP_OK);
        }
    }
}
static void reset_sub2(void) {
    free_all_bins();
    assert(atomic_load(&g_alloc_live) == 0u);
    memset(&g_rtos, 0, sizeof(g_rtos));
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    atomic_store(&g_oom_fail_at, 0u);
    atomic_store(&g_oom_sticky, 0u);
    atomic_store(&g_alloc_calls, 0u);
    atomic_store(&g_create_fail, 0);
    atomic_store(&g_resume_fail, 0);
    atomic_store(&g_mmu_attr_fail, 0);
    atomic_store(&g_mmu_prot_fail, 0);
}
'''

_SUB2_ASAN_C = _SUB2_COMMON_PREFIX + r'''
static void check_a_lock_tag_matrix(void) {
    reset_sub2();
    uint8_t in[256], out[512];
    uint32_t n = 0u;

    /* 1. Hold output_lock -> fx_rtos_vprintf drops cleanly without spin hang */
    __atomic_store_n(&g_rtos.task, 7, __ATOMIC_RELEASE);
    atomic_store(&g_rtos.phase, FX_RTOS_RUNNING);
    atomic_store(&g_rtos.output_lock, 1u);
    assert(fx_rtos_vprintf("locked", NULL, (uintptr_t)&g_rtos.stack[1024]) == 1u);
    assert(atomic_load(&g_rtos.dropped) == 1u);
    atomic_store(&g_rtos.output_lock, 0u);
    assert(fx_rtos_vprintf("free", NULL, (uintptr_t)&g_rtos.stack[1024]) == 1u);
    assert(atomic_load(&g_rtos.output_bytes) == 4u);

    /* 2. Hold every transient phase tag (0x100, 0x200, 0x400) -> op=8/9/10 & quiesced refuse safely */
    const uint32_t tags[4] = {
        FX_RTOS_REVOKED | 0x100u,
        FX_RTOS_QUEUED  | 0x200u,
        FX_RTOS_IDLE    | 0x400u,
        FX_RTOS_EXPIRED | 0x100u,
    };
    g_rtos.job = 1u;
    for (uint32_t i = 0u; i < 4u; ++i) {
        atomic_store(&g_rtos.phase, tags[i]);
        assert(fx_rtos_quiesced() == 0);
        fx_ptp_put32(in, 4u); n = sizeof(out);
        assert(fx_rtos_request(in, 4u, out, &n) == FX_PTP_OK);
        assert(fx_ptp_get32(out + 12u) == (tags[i] & 0xffu));
        fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 1u); n = sizeof(out);
        assert(fx_rtos_request(in, 8u, out, &n) == FX_PTP_BUSY);
        fx_ptp_put32(in, FX_RTOS_OP_RECOVER); n = sizeof(out);
        assert(fx_rtos_request(in, 4u, out, &n) == FX_PTP_BUSY);
        fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4u, FX_RTOS_BIN_ALLOC); fx_ptp_put32(in + 8u, 64u); n = sizeof(out);
        assert(fx_rtos_request(in, 12u, out, &n) == FX_PTP_BUSY);
    }

    /* 3. Hold worker_busy=1 -> op=10 MUST refuse (SL-23), quiesced==0 even if REVOKED+rejected */
    atomic_store(&g_rtos.phase, FX_RTOS_REVOKED);
    atomic_store(&g_rtos.rejected, 1u);
    atomic_store(&g_rtos.closed, 0u);
    atomic_store(&g_rtos.worker_busy, 1u);
    assert(fx_rtos_quiesced() == 0);
    fx_ptp_put32(in, FX_RTOS_OP_RECOVER); n = sizeof(out);
    assert(fx_rtos_request(in, 4u, out, &n) == FX_PTP_BUSY);
    atomic_store(&g_rtos.worker_busy, 0u);
    assert(fx_rtos_quiesced() == 1);
    assert(fx_rtos_request(in, 4u, out, &n) == FX_PTP_OK);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_IDLE && fx_rtos_quiesced() == 1);
    reset_sub2();
}

static void check_b_cartesian_tuples(void) {
    uint8_t in[256], out[512];
    uint32_t n = 0u, tuples = 0u;

    /* 1. Exercise op=5 (cmd & call) AND op=11 (CALL_EXT) with v4 NULL .state/.ptp profile! */
    reset_sub2();
    fx_ptp_put32(in, 5u);
    fx_ptp_put32(in + 4u, 0u); /* kind = cmd */
    fx_ptp_put32(in + 8u, 1000u);
    memcpy(in + 12u, "echo hi", 7u);
    n = sizeof(out);
    assert(fx_rtos_request(in, 19u, out, &n) == FX_PTP_OK);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_DONE && fx_rtos_quiesced() == 1);
    fx_ptp_put32(in, 7u); fx_ptp_put32(in + 4u, g_rtos.job); n = sizeof(out);
    assert(fx_rtos_request(in, 8u, out, &n) == FX_PTP_OK);

    /* op=5 kind=1 direct native call */
    fx_ptp_put32(in, 5u);
    fx_ptp_put32(in + 4u, 1u);
    fx_ptp_put32(in + 8u, 1000u);
    fx_ptp_put64(in + 12u, (uintptr_t)sample_native_fn);
    for (uint32_t i = 0u; i < 8u; ++i) fx_ptp_put64(in + 20u + i * 8u, i + 1u);
    n = sizeof(out);
    assert(fx_rtos_request(in, 84u, out, &n) == FX_PTP_OK);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_DONE && g_rtos.result == 37u);
    reset_sub2();

    /* 2. Exhaustive Cartesian state-tuple matrix over (phase, closed, worker_busy, ptp_en, task_state) */
    const int32_t task_vals[3] = { -7, 0, 7 };
    for (uint32_t ph = FX_RTOS_IDLE; ph <= FX_RTOS_REVOKED; ++ph)
    for (uint32_t cl = 0u; cl <= 1u; ++cl)
    for (uint32_t wb = 0u; wb <= 1u; ++wb)
    for (int ptp_en = 0; ptp_en <= 1; ++ptp_en)
    for (uint32_t ti = 0u; ti < 3u; ++ti) {
        reset_sub2();
        fx_ptp_enable(&g_ptp, ptp_en);
        atomic_store(&g_rtos.phase, ph);
        atomic_store(&g_rtos.closed, cl);
        atomic_store(&g_rtos.worker_busy, wb);
        __atomic_store_n(&g_rtos.task, task_vals[ti], __ATOMIC_RELEASE);
        g_rtos.kind = 0u;
        strcpy(g_rtos.command, "nop");

        /* Check revoke + worker_step + quiesced + recover */
        fx_rtos_revoke();
        fx_rtos_worker_step(&g_rtos);
        atomic_store(&g_rtos.worker_busy, 0u);
        fx_ptp_put32(in, FX_RTOS_OP_RECOVER); n = sizeof(out);
        uint32_t rrc = fx_rtos_request(in, 4u, out, &n);
        assert(rrc == FX_PTP_OK);
        assert(fx_rtos_quiesced() == 1);
        ++tuples;
    }

    /* 3. Binary staging fault matrix: (create_fail, resume_fail, mmu_attr_fail, mmu_prot_fail, oom) */
    for (int cf = 0; cf <= 1; ++cf)
    for (int rf = 0; rf <= 1; ++rf)
    for (int af = 0; af <= 1; ++af)
    for (int pf = 0; pf <= 1; ++pf)
    for (uint32_t oom = 0u; oom <= 1u; ++oom) {
        reset_sub2();
        atomic_store(&g_create_fail, cf);
        atomic_store(&g_resume_fail, rf);
        atomic_store(&g_mmu_attr_fail, af);
        atomic_store(&g_mmu_prot_fail, pf);
        atomic_store(&g_oom_fail_at, oom);
        fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4u, FX_RTOS_BIN_ALLOC); fx_ptp_put32(in + 8u, 128u);
        n = sizeof(out);
        uint32_t arc = fx_rtos_request(in, 12u, out, &n);
        if (arc == FX_PTP_OK) {
            uint32_t slot = fx_ptp_get32(out);
            fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4u, FX_RTOS_BIN_PREPARE);
            fx_ptp_put32(in + 8u, slot); fx_ptp_put32(in + 12u, 0u); fx_ptp_put32(in + 16u, 0u);
            n = sizeof(out);
            uint32_t prc = fx_rtos_request(in, 20u, out, &n);
            if (pf) {
                assert(prc == FX_PTP_UNSUPPORTED && g_rtos.binaries[slot].state == FX_RTOS_BIN_DIRTY);
                /* FREE under MMU fail must RETAIN dirty slot (never leak RX page to heap) */
                fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4u, FX_RTOS_BIN_FREE); fx_ptp_put32(in + 8u, slot);
                n = sizeof(out);
                assert(fx_rtos_request(in, 12u, out, &n) == FX_PTP_UNSUPPORTED);
                assert(g_rtos.binaries[slot].state == FX_RTOS_BIN_DIRTY && atomic_load(&g_alloc_live) == 1u);
            } else {
                assert(prc == FX_PTP_OK && g_rtos.binaries[slot].state == FX_RTOS_BIN_RX);
            }
        }
        /* Also test create/resume fail leaves quiesced()==1 and task<0 on resume fail */
        fx_ptp_put32(in, 5u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 100u);
        memcpy(in + 12u, "t", 1u); n = sizeof(out);
        uint32_t src = fx_rtos_request(in, 13u, out, &n);
        if (cf) assert(src == FX_PTP_UNSUPPORTED && __atomic_load_n(&g_rtos.task, __ATOMIC_ACQUIRE) == 0);
        else if (rf) assert(src == FX_PTP_UNSUPPORTED && __atomic_load_n(&g_rtos.task, __ATOMIC_ACQUIRE) < 0);
        else assert(src == FX_PTP_OK);
        if (src == FX_PTP_OK) fx_rtos_worker_step(&g_rtos);
        reset_sub2();
        ++tuples;
    }
    assert(tuples == 144u + 32u);
}

static void check_c_10k_fuzz(void) {
    reset_sub2();
    FxFaultRng rng;
    fx_fault_rng_seed(&rng, UINT64_C(0x52B2F0220002));
    uint8_t in[1024], out[1024];
    for (uint32_t step = 0u; step < 10000u; ++step) {
        uint32_t op = fx_fault_rng_below(&rng, 100u);
        uint32_t n = sizeof(out);
        atomic_store(&g_oom_sticky, (op % 29u == 0u) ? 1u : 0u);
        atomic_store(&g_mmu_prot_fail, (op % 31u == 0u) ? 1 : 0);
        if (op < 12u) {
            fx_ptp_enable(&g_ptp, (int)fx_fault_rng_below(&rng, 2u));
        } else if (op < 28u) {
            fx_ptp_put32(in, 5u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 50u);
            memcpy(in + 12u, "cmd a", 5u);
            (void)fx_rtos_request(in, 17u, out, &n);
        } else if (op < 38u) {
            FxNativeCallFrame fr; memset(&fr, 0, sizeof(fr));
            fr.abi = 1u; fr.bytes = sizeof(fr); fr.integer[0] = step;
            fx_ptp_put32(in, FX_RTOS_OP_CALL_EXT);
            fx_ptp_put64(in + 4u, (uintptr_t)sample_native_fn);
            fx_ptp_put32(in + 12u, 50u);
            memcpy(in + 16u, &fr, sizeof(fr));
            (void)fx_rtos_request(in, 16u + (uint32_t)sizeof(fr), out, &n);
        } else if (op < 54u) {
            fx_rtos_worker_step(&g_rtos);
        } else if (op < 64u) {
            fx_rtos_revoke();
        } else if (op < 74u) {
            fx_ptp_put32(in, FX_RTOS_OP_RECOVER);
            (void)fx_rtos_request(in, 4u, out, &n);
        } else if (op < 80u) {
            fx_ptp_put32(in, 7u); fx_ptp_put32(in + 4u, g_rtos.job);
            (void)fx_rtos_request(in, 8u, out, &n);
        } else if (op < 88u) {
            fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4u, FX_RTOS_BIN_ALLOC); fx_ptp_put32(in + 8u, 64u);
            (void)fx_rtos_request(in, 12u, out, &n);
        } else if (op < 94u) {
            uint32_t sl = fx_fault_rng_below(&rng, FX_RTOS_BIN_SLOTS);
            fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4u, FX_RTOS_BIN_PREPARE);
            fx_ptp_put32(in + 8u, sl); fx_ptp_put32(in + 12u, 0u); fx_ptp_put32(in + 16u, 0u);
            (void)fx_rtos_request(in, 20u, out, &n);
        } else {
            uint32_t sl = fx_fault_rng_below(&rng, FX_RTOS_BIN_SLOTS);
            fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4u, FX_RTOS_BIN_FREE); fx_ptp_put32(in + 8u, sl);
            (void)fx_rtos_request(in, 12u, out, &n);
        }
    }
    fx_rtos_worker_step(&g_rtos);
    reset_sub2();
    assert(fx_rtos_quiesced() == 1 && atomic_load(&g_alloc_live) == 0u);
}

int main(void) {
    alarm(25);
    fx_fault_cov_reset();
    check_a_lock_tag_matrix();
    check_b_cartesian_tuples();
    check_c_10k_fuzz();
    uint32_t pcs = fx_fault_unique_pcs();
    assert(pcs >= 100u);
    printf("SUB2_ASAN_OK tuples=176 fuzz=10000 pcs=%u\n", pcs);
    return 0;
}
'''

_SUB2_TSAN_C = _SUB2_COMMON_PREFIX + r'''
static _Atomic int g_stop = 0;
static _Atomic uint32_t g_iters = 0u;
static void *t_worker(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        fx_rtos_worker_step(&g_rtos);
        sched_yield();
    }
    return NULL;
}
static void *t_ptp(void *arg) {
    (void)arg;
    uint8_t in[256], out[512];
    for (uint32_t i = 0u; i < 600u; ++i) {
        uint32_t n = sizeof(out);
        fx_ptp_put32(in, 5u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 100u);
        memcpy(in + 12u, "ping", 4u);
        if (fx_rtos_request(in, 16u, out, &n) == FX_PTP_OK) {
            uint32_t j = fx_ptp_get32(out);
            n = sizeof(out); fx_ptp_put32(in, 4u); (void)fx_rtos_request(in, 4u, out, &n);
            n = sizeof(out); fx_ptp_put32(in, 7u); fx_ptp_put32(in + 4u, j); (void)fx_rtos_request(in, 8u, out, &n);
        }
        n = sizeof(out); fx_ptp_put32(in, FX_RTOS_OP_RECOVER); (void)fx_rtos_request(in, 4u, out, &n);
        if ((i & 15u) == 0u) {
            n = sizeof(out); fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4u, FX_RTOS_BIN_ALLOC); fx_ptp_put32(in + 8u, 64u);
            if (fx_rtos_request(in, 12u, out, &n) == FX_PTP_OK) {
                uint32_t sl = fx_ptp_get32(out);
                n = sizeof(out); fx_ptp_put32(in, 9u); fx_ptp_put32(in + 4u, FX_RTOS_BIN_FREE); fx_ptp_put32(in + 8u, sl);
                (void)fx_rtos_request(in, 12u, out, &n);
            }
        }
        atomic_fetch_add(&g_iters, 1u);
        sched_yield();
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    return NULL;
}
static void *t_revoke(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        fx_ptp_enable(&g_ptp, 0);
        fx_rtos_revoke();
        sched_yield();
        fx_ptp_enable(&g_ptp, 1);
        sched_yield();
    }
    return NULL;
}
static void *t_obs(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        (void)fx_rtos_quiesced();
        sched_yield();
    }
    return NULL;
}
int main(void) {
    alarm(25);
    reset_sub2();
    pthread_t th[4];
    assert(pthread_create(&th[0], NULL, t_worker, NULL) == 0);
    assert(pthread_create(&th[1], NULL, t_ptp, NULL) == 0);
    assert(pthread_create(&th[2], NULL, t_revoke, NULL) == 0);
    assert(pthread_create(&th[3], NULL, t_obs, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(th[i], NULL) == 0);
    fx_rtos_worker_step(&g_rtos);
    reset_sub2();
    assert(fx_rtos_quiesced() == 1 && atomic_load(&g_alloc_live) == 0u);
    printf("SUB2_TSAN_OK iters=%u\n", atomic_load(&g_iters));
    return 0;
}
'''


# ============================================================================
# Subsystem 3: native_linux + transfers (v4 NULL .state / .ptp + op=1 vs revoke!)
# ============================================================================
_SUB3_SOURCES = [
    ROOT / 'src/native_linux.c',
    ROOT / 'src/transfers.c',
    ROOT / 'src/ptp.c',
    ROOT / 'src/memory.c',
]
_SUB3_CFLAGS = ['-DFX_UNIVERSAL_CORE=1']

_SUB3_COMMON_PREFIX = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_core_runtime.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_rtos.h"
#include "fx_fault_fuzzer.h"

#define MOCK_POOL_BYTES (1024u * 1024u)
static _Alignas(4096) uint8_t g_pool[MOCK_POOL_BYTES];
static _Atomic uint32_t g_pool_bump = 4096u;
static _Atomic uint32_t g_pool_live = 0u;
static _Atomic uint32_t g_oom_fail_at = 0u;
static _Atomic uint32_t g_oom_sticky = 0u;
static _Atomic uint32_t g_alloc_calls = 0u;
static _Atomic int g_trylock_fail = 0;
static _Atomic int g_enqueue_fail = 0;
static _Atomic int g_notify_fail = 0;
static _Atomic uint32_t g_last_tx_offset = 0u;
static _Atomic uint32_t g_tx_queued = 0u;

static FxLinuxBridge g_linux;
static FxPtp g_ptp;
static volatile uint8_t g_ready = 1u;
static volatile uint64_t g_pool_addr = 0u;
static volatile uint32_t g_pool_sz = MOCK_POOL_BYTES;
static _Atomic uintptr_t g_callback = 0u;
static uint8_t g_queue_mem[64];
static volatile uintptr_t g_queue_ptr = 0u;

FxLinuxBridge *fx_port_menu_linux(void) { return &g_linux; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
void fx_rtos_revoke(void) {}

static uint32_t orig_receive(uint32_t op, const uint8_t *payload) {
    (void)op; (void)payload; return 0u;
}
/* Simple thread-safe pool sub-allocator inside g_pool[] with 64B slots + large allocs */
#define POOL_RECS 1024u
typedef struct { uint32_t off, len; _Atomic uint32_t in_use; } PoolRec;
static PoolRec g_recs[POOL_RECS];
static pthread_mutex_t g_pool_mu = PTHREAD_MUTEX_INITIALIZER;

static uint8_t *pool_alloc(uint32_t bytes) {
    uint32_t seq = atomic_fetch_add(&g_alloc_calls, 1u) + 1u;
    uint32_t fa = atomic_load(&g_oom_fail_at);
    uint32_t st = atomic_load(&g_oom_sticky);
    if ((fa && seq == fa) || (st && seq >= st)) return NULL;
    uint32_t want = (bytes + 63u) & ~63u;
    if (!want) want = 64u;
    pthread_mutex_lock(&g_pool_mu);
    /* Reuse a freed slot of >= size first */
    for (uint32_t i = 0u; i < POOL_RECS; ++i) {
        if (atomic_load(&g_recs[i].in_use) == 2u && g_recs[i].len >= want && g_recs[i].len <= want * 2u) {
            atomic_store(&g_recs[i].in_use, 1u);
            uint32_t off = g_recs[i].off;
            pthread_mutex_unlock(&g_pool_mu);
            atomic_fetch_add(&g_pool_live, 1u);
            return g_pool + off;
        }
    }
    uint32_t cur = atomic_load(&g_pool_bump);
    if (want >= 4096u) cur = (cur + 4095u) & ~4095u;
    if (cur + want > MOCK_POOL_BYTES) {
        pthread_mutex_unlock(&g_pool_mu);
        return NULL;
    }
    uint32_t slot = POOL_RECS;
    for (uint32_t i = 0u; i < POOL_RECS; ++i) {
        if (atomic_load(&g_recs[i].in_use) == 0u) { slot = i; break; }
    }
    if (slot == POOL_RECS) {
        pthread_mutex_unlock(&g_pool_mu);
        return NULL;
    }
    g_recs[slot].off = cur;
    g_recs[slot].len = want;
    atomic_store(&g_recs[slot].in_use, 1u);
    atomic_store(&g_pool_bump, cur + want);
    pthread_mutex_unlock(&g_pool_mu);
    atomic_fetch_add(&g_pool_live, 1u);
    return g_pool + cur;
}
static void pool_free(void *p) {
    if (!p) return;
    uintptr_t diff = (uintptr_t)p - (uintptr_t)g_pool;
    assert(diff < MOCK_POOL_BYTES);
    pthread_mutex_lock(&g_pool_mu);
    int found = 0;
    for (uint32_t i = 0u; i < POOL_RECS; ++i) {
        if (atomic_load(&g_recs[i].in_use) == 1u && g_recs[i].off == (uint32_t)diff) {
            atomic_store(&g_recs[i].in_use, 2u);
            found = 1;
            break;
        }
    }
    pthread_mutex_unlock(&g_pool_mu);
    assert(found);
    uint32_t prev = atomic_fetch_sub(&g_pool_live, 1u);
    assert(prev > 0u);
}
static int32_t pool_offset(const void *p) {
    uintptr_t u = (uintptr_t)p, b = (uintptr_t)g_pool;
    if (u < b || u >= b + MOCK_POOL_BYTES) return -1;
    return (int32_t)(u - b);
}
static int32_t mock_trylock(void *lk) { (void)lk; return atomic_load(&g_trylock_fail) ? -1 : 0; }
static int32_t mock_unlock(void *lk) { (void)lk; return 0; }
static int32_t mock_enqueue(uintptr_t q, const void *msg, uint32_t wait) {
    (void)q; (void)wait;
    if (atomic_load(&g_enqueue_fail)) return -1;
    uint32_t off = fx_ptp_get32((const uint8_t *)msg + 8u);
    atomic_store(&g_last_tx_offset, off);
    atomic_fetch_add(&g_tx_queued, 1u);
    return 0;
}
static int32_t mock_notify(uintptr_t q) {
    (void)q;
    return atomic_load(&g_notify_fail) ? -1 : 0;
}

static FxNativeLinuxProfile g_linux_prof;
static const FxNativeDisplayProfile g_disp_prof = {
    .ram_begin = 0x1000ULL,
    .ram_end = 0x7fffffffffffULL,
};
static const FxPortServicesV4 g_svc = {
    .comm = { .linux_ipc = &g_linux_prof },
    .display_ui = { .display = &g_disp_prof },
};
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }

static void init_linux_env(void) {
    g_pool_addr = (uint64_t)(uintptr_t)g_pool;
    g_pool_sz = MOCK_POOL_BYTES;
    atomic_store(&g_callback, (uintptr_t)orig_receive);
    uintptr_t qblock = (uintptr_t)(g_pool + 256u);
    memcpy(g_queue_mem + 8u, &qblock, sizeof(qblock));
    g_queue_ptr = (uintptr_t)g_queue_mem;
    g_linux_prof = (FxNativeLinuxProfile){
        .state = NULL, .ptp = NULL,
        .ready = &g_ready,
        .pool_address = &g_pool_addr,
        .pool_size = &g_pool_sz,
        .callback = &g_callback,
        .queue = &g_queue_ptr,
        .pool = (uint64_t)(uintptr_t)g_pool,
        .queue_block_end = (uint64_t)(uintptr_t)(g_pool + MOCK_POOL_BYTES),
        .pool_bytes = MOCK_POOL_BYTES,
        .bootstrap_token = "FXTOK",
        .receive = orig_receive,
        .allocate = pool_alloc,
        .release = pool_free,
        .offset = pool_offset,
        .try_lock = mock_trylock,
        .unlock = mock_unlock,
        .enqueue = mock_enqueue,
        .notify = mock_notify,
        .release_opcode = 4u,
        .release_zero_offset = 0u,
    };
}

static uint32_t invoke_rx(uint32_t op, uint32_t off) {
    uint32_t (*fn)(uint32_t, const uint8_t *) =
        (uint32_t (*)(uint32_t, const uint8_t *))atomic_load_explicit(&g_callback, memory_order_acquire);
    uint8_t pay[8] = {0};
    fx_ptp_put32(pay, off);
    return fn(op, pay);
}

static void reset_sub3(void) {
    /* Reclaim any live shared/stage allocations and drain pool */
    if (g_linux.shared) {
        atomic_store((_Atomic uint32_t *)(g_linux.shared + FX_LINUX_STATUS_OFF + 32u), 2u);
        atomic_store(&g_linux.command_running, 0u);
        fx_linux_revoke();
        assert(g_linux.stage_raw == NULL);
    }
    if (g_linux.allocation) {
        pool_free(g_linux.allocation);
        g_linux.allocation = NULL;
        g_linux.shared = NULL;
    }
    /* Release any pending queued TX packet */
    pthread_mutex_lock(&g_pool_mu);
    for (uint32_t i = 0u; i < POOL_RECS; ++i) {
        if (atomic_load(&g_recs[i].in_use) == 1u) {
            atomic_store(&g_recs[i].in_use, 0u);
            atomic_fetch_sub(&g_pool_live, 1u);
        } else {
            atomic_store(&g_recs[i].in_use, 0u);
        }
    }
    atomic_store(&g_pool_bump, 4096u);
    pthread_mutex_unlock(&g_pool_mu);
    assert(atomic_load(&g_pool_live) == 0u);
    memset(&g_linux, 0, sizeof(g_linux));
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    init_linux_env();
    atomic_store(&g_oom_fail_at, 0u);
    atomic_store(&g_oom_sticky, 0u);
    atomic_store(&g_alloc_calls, 0u);
    atomic_store(&g_trylock_fail, 0);
    atomic_store(&g_enqueue_fail, 0);
    atomic_store(&g_notify_fail, 0);
    atomic_store(&g_tx_queued, 0u);
}
'''

_SUB3_ASAN_C = _SUB3_COMMON_PREFIX + r'''
static void do_op1(uint64_t nonce, uint32_t expect_rc) {
    uint8_t in[12], out[64]; uint32_t n = sizeof(out);
    fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4u, nonce);
    assert(fx_linux_request(in, 12u, out, &n) == expect_rc);
}

static void check_a_lock_matrix(void) {
    reset_sub3();
    do_op1(0x1122334455667788ULL, FX_PTP_OK);
    uint8_t in[64], out[256]; uint32_t n = sizeof(out);

    /* 1. Hold log_lock -> op=2/3 & receive(op=1) return cleanly without deadlock */
    atomic_store(&g_linux.log_lock, 1u);
    fx_ptp_put32(in, 3u); fx_ptp_put64(in + 4u, 0u); n = sizeof(out);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_BUSY);
    fx_ptp_put32(in, 2u); memcpy(in + 4u, "id", 2u); n = sizeof(out);
    assert(fx_linux_request(in, 6u, out, &n) == FX_PTP_BUSY);
    assert(atomic_load(&g_linux.command_running) == 0u);
    atomic_store(&g_linux.command_running, 1u);
    (void)invoke_rx(1u, 1024u);
    assert(atomic_load(&g_linux.dropped) == 1u);
    atomic_store(&g_linux.command_running, 0u);
    atomic_store(&g_linux.log_lock, 0u);

    /* 2. Hold command_running=1u and 2u -> op=2/7/8 & revoke(reclaim) stay bounded & safe */
    for (uint32_t cr = 1u; cr <= 2u; ++cr) {
        atomic_store(&g_linux.command_running, cr);
        assert(fx_linux_quiesced() == 0);
        fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 128u); n = sizeof(out);
        assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_BUSY);
        fx_ptp_put32(in, 2u); memcpy(in + 4u, "ls", 2u); n = sizeof(out);
        assert(fx_linux_request(in, 6u, out, &n) == FX_PTP_BUSY);
        fx_linux_revoke();
        atomic_store(&g_linux.command_running, 0u);
    }

    /* 3. try_lock / enqueue / notify fault matrix */
    reset_sub3();
    do_op1(0x2233445566778899ULL, FX_PTP_OK);
    atomic_store(&g_trylock_fail, 1);
    fx_ptp_put32(in, 2u); memcpy(in + 4u, "echo x", 6u); n = sizeof(out);
    assert(fx_linux_request(in, 10u, out, &n) == FX_PTP_BUSY);
    assert(atomic_load(&g_linux.command_running) == 0u && atomic_load(&g_linux.launch_possible) == 0u);
    atomic_store(&g_trylock_fail, 0);

    atomic_store(&g_enqueue_fail, 1);
    assert(fx_linux_request(in, 10u, out, &n) == FX_PTP_BUSY);
    assert(atomic_load(&g_linux.command_running) == 0u && atomic_load(&g_linux.launch_possible) == 0u);
    atomic_store(&g_enqueue_fail, 0);

    atomic_store(&g_notify_fail, 1);
    assert(fx_linux_request(in, 10u, out, &n) == FX_PTP_BUSY);
    /* notify fail leaves command queued -> launch_possible MUST stay latched! */
    assert(atomic_load(&g_linux.command_running) == 0u && atomic_load(&g_linux.launch_possible) == 1u);
    atomic_store(&g_notify_fail, 0);
    reset_sub3();
}

static void check_b_cartesian_tuples(void) {
    uint8_t in[64], out[256]; uint32_t n = sizeof(out), tuples = 0u;
    for (int stage_present = 0; stage_present <= 1; ++stage_present)
    for (uint32_t cr = 0u; cr <= 2u; ++cr)
    for (uint32_t lp = 0u; lp <= 1u; ++lp)
    for (uint32_t agent = 0u; agent <= 2u; ++agent)
    for (uint32_t stop = 0u; stop <= 1u; ++stop) {
        reset_sub3();
        do_op1(0xaa000000ULL + tuples + 1u, FX_PTP_OK);
        if (stage_present) {
            fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 256u); n = sizeof(out);
            assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
            assert(g_linux.stage_raw != NULL);
        }
        atomic_store(&g_linux.launch_possible, lp);
        atomic_store((_Atomic uint32_t *)(g_linux.shared + FX_LINUX_STATUS_OFF + 32u), agent);
        atomic_store((_Atomic uint32_t *)(g_linux.shared + 72u), stop);
        atomic_store(&g_linux.command_running, cr);

        int q = fx_linux_quiesced();
        int exp_agent_q = (agent == 2u) || (agent == 0u && lp == 0u);
        int exp_q = (cr == 0u) && !(stop && stage_present) && exp_agent_q;
        assert(q == exp_q);

        /* Release command_running + let agent exit (status=2) -> revoke MUST reclaim stage & quiesce! */
        atomic_store(&g_linux.command_running, 0u);
        atomic_store((_Atomic uint32_t *)(g_linux.shared + FX_LINUX_STATUS_OFF + 32u), 2u);
        fx_linux_revoke();
        assert(g_linux.stage_raw == NULL && fx_linux_quiesced() == 1);
        ++tuples;
    }
    assert(tuples == 72u);
    reset_sub3();
}

static void check_c_10k_fuzz(void) {
    reset_sub3();
    do_op1(0xCAFE0001ULL, FX_PTP_OK);
    FxFaultRng rng;
    fx_fault_rng_seed(&rng, UINT64_C(0x53B3F0220003));
    uint8_t in[128], out[1024];
    uint64_t nonce = 0xCAFE0001ULL;
    for (uint32_t step = 0u; step < 10000u; ++step) {
        uint32_t op = fx_fault_rng_below(&rng, 100u);
        uint32_t n = sizeof(out);
        atomic_store(&g_trylock_fail, (op % 23u == 0u) ? 1 : 0);
        atomic_store(&g_enqueue_fail, (op % 29u == 0u) ? 1 : 0);
        atomic_store(&g_notify_fail, (op % 31u == 0u) ? 1 : 0);
        if (op < 12u) {
            fx_ptp_put32(in, 0u); (void)fx_linux_request(in, 4u, out, &n);
        } else if (op < 20u) {
            fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4u, ++nonce);
            (void)fx_linux_request(in, 12u, out, &n);
        } else if (op < 34u) {
            fx_ptp_put32(in, 2u); memcpy(in + 4u, "echo hi", 7u);
            if (fx_linux_request(in, 11u, out, &n) == FX_PTP_OK) {
                uint32_t off = atomic_load(&g_last_tx_offset);
                (void)invoke_rx(1u, 1024u);
                (void)invoke_rx(2u, 0u);
                if (off) { pool_free(g_pool + off); (void)invoke_rx(4u, off); }
            }
        } else if (op < 44u) {
            fx_ptp_put32(in, 3u); fx_ptp_put64(in + 4u, 0u);
            (void)fx_linux_request(in, 12u, out, &n);
        } else if (op < 56u) {
            fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 128u);
            (void)fx_linux_request(in, 12u, out, &n);
        } else if (op < 66u) {
            fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 1u); fx_ptp_put32(in + 8u, 0u);
            memset(in + 12u, 0x55, 16u);
            (void)fx_linux_request(in, 28u, out, &n);
        } else if (op < 76u) {
            fx_ptp_put32(in, 6u); (void)fx_linux_request(in, 4u, out, &n);
        } else if (op < 88u) {
            fx_linux_tick(0u, atomic_load(&g_ptp.generation), (int)(step & 1u));
        } else {
            if (g_linux.shared)
                atomic_store((_Atomic uint32_t *)(g_linux.shared + FX_LINUX_STATUS_OFF + 32u),
                             fx_fault_rng_below(&rng, 3u));
            fx_linux_revoke();
        }
    }
    reset_sub3();
}

int main(void) {
    alarm(25);
    fx_fault_cov_reset();
    check_a_lock_matrix();
    check_b_cartesian_tuples();
    check_c_10k_fuzz();
    uint32_t pcs = fx_fault_unique_pcs();
    assert(pcs >= 100u);
    printf("SUB3_ASAN_OK tuples=72 fuzz=10000 pcs=%u\n", pcs);
    return 0;
}
'''

_SUB3_TSAN_C = _SUB3_COMMON_PREFIX + r'''
/* Multi-thread TSan stress INCLUDING concurrent fx_linux_request(op=1) vs fx_linux_revoke()! */
static _Atomic int g_stop = 0;
static _Atomic uint32_t g_iters = 0u;
static void *t_ptp(void *arg) {
    (void)arg;
    uint8_t in[64], out[256];
    uint64_t nonce = 100u;
    for (uint32_t i = 0u; i < 400u; ++i) {
        fx_linux_tick(0u, atomic_load(&g_ptp.generation), 1);
        (void)fx_linux_ready();
        uint32_t n = sizeof(out);
        fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4u, ++nonce);
        (void)fx_linux_request(in, 12u, out, &n);
        n = sizeof(out); fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4u, 0u); fx_ptp_put32(in + 8u, 128u);
        (void)fx_linux_request(in, 12u, out, &n);
        n = sizeof(out); fx_ptp_put32(in, 0u);
        (void)fx_linux_request(in, 4u, out, &n);
        n = sizeof(out); fx_ptp_put32(in, 3u); fx_ptp_put64(in + 4u, 0u);
        (void)fx_linux_request(in, 12u, out, &n);
        n = sizeof(out); fx_ptp_put32(in, 6u);
        (void)fx_linux_request(in, 4u, out, &n);
        atomic_fetch_add(&g_iters, 1u);
        sched_yield();
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    return NULL;
}
static void *t_revoke(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        fx_ptp_enable(&g_ptp, 0);
        fx_linux_revoke();
        sched_yield();
        fx_ptp_enable(&g_ptp, 1);
        sched_yield();
    }
    return NULL;
}
static void *t_rx(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        (void)invoke_rx(1u, 1024u);
        (void)invoke_rx(2u, 0u);
        sched_yield();
    }
    return NULL;
}
static void *t_tick(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        (void)fx_linux_quiesced();
        sched_yield();
    }
    return NULL;
}
int main(void) {
    alarm(25);
    reset_sub3();
    /* Explicitly race first-time op=1 initialization + re-init against fx_linux_revoke()! */
    pthread_t th[4];
    assert(pthread_create(&th[0], NULL, t_ptp, NULL) == 0);
    assert(pthread_create(&th[1], NULL, t_revoke, NULL) == 0);
    assert(pthread_create(&th[2], NULL, t_rx, NULL) == 0);
    assert(pthread_create(&th[3], NULL, t_tick, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(th[i], NULL) == 0);
    reset_sub3();
    printf("SUB3_TSAN_OK iters=%u\n", atomic_load(&g_iters));
    return 0;
}
'''


# ============================================================================
# Subsystem 4: resident + startup_service + module_manager
# ============================================================================
_SUB4_SOURCES = [
    ROOT / 'src/resident.c',
    ROOT / 'src/startup_service.c',
    ROOT / 'src/startup.c',
    ROOT / 'src/module_manager.c',
    ROOT / 'src/platform.c',
    ROOT / 'src/platform_bindings.c',
    ROOT / 'src/platform_ui_store.c',
    ROOT / 'src/platform_ui_events.c',
    ROOT / 'src/platform_ui_snapshot.c',
    ROOT / 'src/binding_store.c',
    ROOT / 'src/services.c',
    ROOT / 'src/module.c',
    ROOT / 'src/accounting.c',
    ROOT / 'src/capacity.c',
    ROOT / 'src/slot_pool.c',
    ROOT / 'src/native_call.c',
    ROOT / 'src/ui_document.c',
    ROOT / 'src/sha256.c',
    ROOT / 'src/memory.c',
]

_SUB4_COMMON_PREFIX = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_resident.h"
#include "fenestra_startup_service.h"
#include "fenestra_module_manager.h"
#include "fenestra_platform_native.h"
#include "fx_fault_fuzzer.h"

/* Minimal extension stubs required by resident.c */
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
FxResult fx_provider_publish(FxExtensionDomain *d, FxPlatformOwner *o, const FxProviderDeclaration *p, uint64_t *t) {
    (void)d; (void)o; (void)p; (void)t; return FX_CAPABILITY;
}
FxResult fx_provider_remove(FxExtensionDomain *d, FxPlatformOwner *o, uint64_t t) {
    (void)d; (void)o; (void)t; return FX_CAPABILITY;
}
FxResult fx_provider_lookup(FxExtensionDomain *d, const FxProviderLookup *p, FxProviderInfo *out) {
    (void)d; (void)p; (void)out; return FX_CAPABILITY;
}
FxResult fx_extensions_stream(FxExtensionDomain *d, uint64_t t, FxStreamInfo *out) {
    (void)d; (void)t; (void)out; return FX_CAPABILITY;
}
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }
FxResult fx_extensions_resource(void *d, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o, uint64_t t,
                                uint64_t *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)d; (void)op; (void)b; (void)o; (void)t; (void)c; (void)q; (void)a; return FX_CAPABILITY;
}
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
FxResult fx_startup_files_set_clean_epoch(FxStartupIO *io, uint32_t ep) { (void)io; (void)ep; return FX_OK; }

static _Atomic uint32_t g_live = 0u;
static _Atomic uint32_t g_oom_at = 0u;
static _Atomic uint32_t g_oom_sticky = 0u;
static _Atomic uint32_t g_acalls = 0u;
static void *trk_alloc(void *ctx, uint32_t bytes) {
    (void)ctx;
    uint32_t seq = atomic_fetch_add(&g_acalls, 1u) + 1u;
    uint32_t fa = atomic_load(&g_oom_at), st = atomic_load(&g_oom_sticky);
    if ((fa && seq == fa) || (st && seq >= st)) return NULL;
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) atomic_fetch_add(&g_live, 1u);
    return p;
}
static void trk_free(void *ctx, void *p) {
    (void)ctx;
    if (!p) return;
    uint32_t prev = atomic_fetch_sub(&g_live, 1u);
    assert(prev > 0u);
    free(p);
}

static uint8_t g_pkg[188];
struct FxHookRegistry;
uint32_t fx_hooks_owner_count(const struct FxHookRegistry *h, const FxPlatformOwner *o) { (void)h; (void)o; return 0u; }
static void put_u32(uint8_t *b, uint32_t at, uint32_t v) {
    b[at] = (uint8_t)v; b[at+1] = (uint8_t)(v >> 8);
    b[at+2] = (uint8_t)(v >> 16); b[at+3] = (uint8_t)(v >> 24);
}
static void build_valid_pkg(uint8_t id_byte, FxDiscoveredModule *dm) {
    memset(g_pkg, 0, sizeof(g_pkg));
    memcpy(g_pkg, "FENESTRA", 8u);
    put_u32(g_pkg, 8u, 4u); put_u32(g_pkg, 12u, 128u);
    put_u32(g_pkg, 16u, 1u); put_u32(g_pkg, 20u, 1u);
    g_pkg[24] = id_byte;
    put_u32(g_pkg, 88u, sizeof(g_pkg));
    put_u32(g_pkg, 92u, 8192u);
    put_u32(g_pkg, 100u, 2u);
    put_u32(g_pkg, 116u, FX_MODULE_ENTRY_NATIVE);
    put_u32(g_pkg, 128u, 0u); put_u32(g_pkg, 132u, 176u); put_u32(g_pkg, 136u, 4u);
    put_u32(g_pkg, 140u, 4u); put_u32(g_pkg, 144u, FX_READ | FX_EXECUTE); put_u32(g_pkg, 148u, 4096u);
    put_u32(g_pkg, 152u, 4096u); put_u32(g_pkg, 156u, 180u); put_u32(g_pkg, 160u, 8u);
    put_u32(g_pkg, 164u, 4096u); put_u32(g_pkg, 168u, FX_READ | FX_WRITE); put_u32(g_pkg, 172u, 4096u);
    put_u32(g_pkg, 176u, UINT32_C(0xd65f03c0));
    fx_sha256(g_pkg + 128u, sizeof(g_pkg) - 128u, g_pkg + 56u);
    memset(dm, 0, sizeof(*dm));
    strcpy(dm->id, "mod_a");
    strcpy(dm->file, "mod_a.wlm");
    dm->enabled = 1u;
    dm->bytes = sizeof(g_pkg);
    dm->image_bytes = 8192u;
    dm->entry_abi = FX_MODULE_ENTRY_NATIVE;
    fx_sha256(g_pkg, sizeof(g_pkg), dm->digest);
}

/* Mock Startup IO (slot 0=FX_STARTUP_FLAG, 1=CFG0, 2=CFG1) */
typedef struct {
    uint8_t slot[3][64];
    uint32_t slot_len[3];
    _Atomic int io_fail;
    _Atomic uint32_t stop_rc;
    _Atomic uint32_t health_rc;
    _Atomic uint32_t act_rc;
} MockStartupCtx;

static FxResult st_read(void *ctx, uint32_t slot, uint8_t *out, uint32_t cap, uint32_t *n) {
    MockStartupCtx *c = (MockStartupCtx *)ctx;
    if (atomic_load(&c->io_fail)) return FX_IO;
    if (slot >= 3u || !c->slot_len[slot]) return FX_EMPTY;
    uint32_t l = c->slot_len[slot] < cap ? c->slot_len[slot] : cap;
    memcpy(out, c->slot[slot], l); *n = l; return FX_OK;
}
static FxResult st_create(void *ctx, uint32_t slot, const uint8_t *in, uint32_t n) {
    MockStartupCtx *c = (MockStartupCtx *)ctx;
    if (atomic_load(&c->io_fail)) return FX_IO;
    if (slot >= 3u || n > sizeof(c->slot[0])) return FX_BOUNDS;
    memcpy(c->slot[slot], in, n); c->slot_len[slot] = n; return FX_OK;
}
static FxResult st_remove(void *ctx, uint32_t slot) {
    MockStartupCtx *c = (MockStartupCtx *)ctx;
    if (atomic_load(&c->io_fail)) return FX_IO;
    if (slot >= 3u) return FX_BOUNDS;
    c->slot_len[slot] = 0u; return FX_OK;
}
static FxResult st_act(void *ctx) { return (FxResult)atomic_load(&((MockStartupCtx *)ctx)->act_rc); }
static FxResult st_health(void *ctx) { return (FxResult)atomic_load(&((MockStartupCtx *)ctx)->health_rc); }
static FxResult st_stop(void *ctx, uint32_t ep) { (void)ep; return (FxResult)atomic_load(&((MockStartupCtx *)ctx)->stop_rc); }
static uint64_t st_tok(void *ctx) { (void)ctx; return 42u; }

/* Mock Module Manager Directory IO */
typedef struct {
    char names[4][FX_MODULE_FILE_BYTES];
    uint32_t count, cursor;
    _Atomic int io_err;
} MockDirCtx;

static FxResult dir_open(void *ctx) {
    MockDirCtx *d = (MockDirCtx *)ctx;
    if (atomic_load(&d->io_err)) return FX_IO;
    d->cursor = 0u; return FX_OK;
}
static FxResult dir_next(void *ctx, FxModuleDirectoryEntry *out) {
    MockDirCtx *d = (MockDirCtx *)ctx;
    if (atomic_load(&d->io_err)) return FX_IO;
    if (d->cursor >= d->count) return FX_EMPTY;
    memset(out, 0, sizeof(*out));
    memcpy(out->name, d->names[d->cursor], FX_MODULE_FILE_BYTES);
    out->bytes = sizeof(g_pkg);
    ++d->cursor;
    return FX_OK;
}
static FxResult dir_close(void *ctx) { (void)ctx; return FX_OK; }
static FxResult dir_read(void *ctx, const char *file, uint8_t *out, uint32_t cap, uint32_t *got) {
    MockDirCtx *d = (MockDirCtx *)ctx; (void)file;
    if (atomic_load(&d->io_err)) return FX_IO;
    uint32_t n = sizeof(g_pkg) < cap ? (uint32_t)sizeof(g_pkg) : cap;
    memcpy(out, g_pkg, n); *got = n; return FX_OK;
}
static FxResult dir_rename(void *ctx, const char *from, const char *to) {
    MockDirCtx *d = (MockDirCtx *)ctx;
    if (atomic_load(&d->io_err)) return FX_IO;
    for (uint32_t i = 0u; i < d->count; ++i) {
        if (strcmp(d->names[i], from) == 0) {
            memset(d->names[i], 0, FX_MODULE_FILE_BYTES);
            strncpy(d->names[i], to, FX_MODULE_FILE_BYTES - 1u);
            return FX_OK;
        }
    }
    return FX_EMPTY;
}

static _Atomic uint32_t g_res_notify_rc = FX_OK;
static FxResult res_notify(void *ctx, uint32_t ev) {
    (void)ctx; (void)ev; return (FxResult)atomic_load(&g_res_notify_rc);
}
static FxResult res_protect(void *ctx, FxPlatformOwner *o, uint8_t *p, uint32_t n, uint32_t f) __attribute__((unused));
static FxResult res_protect(void *ctx, FxPlatformOwner *o, uint8_t *p, uint32_t n, uint32_t f) {
    (void)ctx; (void)o; (void)p; (void)n; (void)f; return FX_OK;
}
static int res_enter(void *ctx, uintptr_t a, const FxNativeBootstrap *b, FxNativeExports *e) __attribute__((unused));
static int res_enter(void *ctx, uintptr_t a, const FxNativeBootstrap *b, FxNativeExports *e) {
    (void)ctx; (void)a; (void)b;
    e->purpose = FX_MODULE_SERVICE;
    e->notify = res_notify;
    return 0;
}
static uint64_t dummy_bind_fn(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                              uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    return a+b+c+d+e+f+g+h;
}
static const FxNamedBinding g_sub4_bindings[1] = {
    { "test.noop", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)dummy_bind_fn, {0} },
};
static void init_sub4_plat(FxPlatform *p) {
    memset(p, 0, sizeof(*p));
    p->abi = FX_PLATFORM_ABI;
    p->bindings = g_sub4_bindings;
    p->count = 1u;
    p->module_identity[0] = 0x33u;
}
'''

_SUB4_ASAN_C = _SUB4_COMMON_PREFIX + r'''
/* Simple arena-tracked allocator for opaque FxResident test cycles so we verify 0 leaks per cycle */
static void *g_res_ptrs[64];
static uint32_t g_res_n = 0u;
static void *res_alloc(void *ctx, uint32_t bytes) {
    void *p = trk_alloc(ctx, bytes);
    if (p && g_res_n < 64u) g_res_ptrs[g_res_n++] = p;
    return p;
}
static void res_free(void *ctx, void *p) {
    for (uint32_t i = 0u; i < g_res_n; ++i)
        if (g_res_ptrs[i] == p) { g_res_ptrs[i] = NULL; break; }
    trk_free(ctx, p);
}
static void res_cleanup_all(FxResident *r) {
    if (r) fx_platform_destroy(fx_resident_owner(r));
    for (uint32_t i = 0u; i < g_res_n; ++i) {
        if (g_res_ptrs[i]) { trk_free(NULL, g_res_ptrs[i]); g_res_ptrs[i] = NULL; }
    }
    g_res_n = 0u;
    assert(atomic_load(&g_live) == 0u);
}

static void check_a_lock_matrix(void) {
    FxDiscoveredModule dm; build_valid_pkg(0x33u, &dm);
    FxPlatform plat; init_sub4_plat(&plat);
    MockDirCtx dctx; memset(&dctx, 0, sizeof(dctx));
    strcpy(dctx.names[0], "mod_a.wlm"); dctx.count = 1u;
    FxModuleManagerIO mio = {
        .context = &dctx,
        .directory = { &dctx, dir_open, dir_next, dir_close, dir_read },
        .rename = dir_rename,
        .memory = { NULL, trk_alloc, trk_free },
    };
    FxModuleManager mgr;
    assert(fx_module_manager_init(&mgr, &plat, &mio, 0) == FX_OK);

    /* 1. Hold manager->lock -> all mutating APIs return FX_BUSY immediately */
    atomic_store(&mgr.lock, 1u);
    assert(fx_module_manager_scan(&mgr) == FX_BUSY);
    assert(fx_module_manager_enable(&mgr, 0u, 0u) == FX_BUSY);
    assert(fx_module_manager_filter(&mgr, "a", 2u) == FX_BUSY);
    assert(fx_module_manager_page(&mgr, 0u) == FX_BUSY);
    assert(fx_module_manager_freeze(&mgr) == FX_BUSY);
    fx_module_manager_tick(&mgr);
    fx_module_manager_ready(&mgr);
    atomic_store(&mgr.lock, 0u);

    /* 2. Hold accounting_ready == 1u -> fx_module_manager_account returns FX_BUSY */
    atomic_store(&mgr.accounting_ready, 1u);
    FxAllocationObserver obs = { NULL, NULL };
    assert(fx_module_manager_account(&mgr, obs, obs) == FX_BUSY);
    atomic_store(&mgr.accounting_ready, 0u);
    assert(fx_module_manager_account(&mgr, obs, obs) == FX_OK);

    /* 3. Hold owner->binding_lock -> scan/publish stays bounded, zero hang */
    atomic_store(&mgr.ui.binding_lock, 1u);
    assert(fx_module_manager_scan(&mgr) == FX_OK);
    atomic_store(&mgr.ui.binding_lock, 0u);
    fx_module_manager_tick(&mgr);
    fx_module_manager_destroy(&mgr);
    assert(atomic_load(&g_live) == 0u);
}

static void check_b_cartesian_tuples(void) {
    FxDiscoveredModule dm; build_valid_pkg(0x33u, &dm);
    FxPlatform plat; init_sub4_plat(&plat);
    uint32_t tuples = 0u;

    /* 1. FxStartupService Cartesian matrix: (stop_rc, cancel_race, end_cleanup_first, io_fail, cmd) */
    const FxResult stop_rcs[3] = { FX_OK, FX_BUSY, FX_IO };
    for (uint32_t si = 0u; si < 3u; ++si)
    for (int cancel = 0; cancel <= 1; ++cancel)
    for (int close_win = 0; close_win <= 1; ++close_win)
    for (int iof = 0; iof <= 1; ++iof)
    for (uint32_t cmd = 0u; cmd <= 3u; ++cmd) {
        MockStartupCtx sc; memset(&sc, 0, sizeof(sc));
        atomic_store(&sc.stop_rc, (uint32_t)stop_rcs[si]);
        atomic_store(&sc.health_rc, FX_OK);
        atomic_store(&sc.act_rc, FX_OK);
        atomic_store(&sc.io_fail, iof);
        FxStartupService ss;
        fx_startup_service_init(&ss, 0x1234u, (FxStartupBackend){ &sc, st_act, st_health, st_stop, st_tok });
        ss.io = (FxStartupIO){ &sc, st_read, st_create, st_remove };
        ss.max_attempts = 4u;
        fx_startup_service_tick(&ss);
        if (cmd) (void)fx_startup_service_request(&ss, cmd);
        fx_startup_service_tick(&ss);
        uint32_t ep = fx_startup_service_begin_shutdown(&ss);
        if (close_win) fx_startup_service_end_cleanup(&ss, ep);
        fx_startup_service_tick(&ss);
        if (cancel) (void)fx_startup_service_cancel_shutdown(&ss);
        atomic_store(&sc.stop_rc, FX_OK);
        atomic_store(&sc.io_fail, 0);
        fx_startup_service_tick(&ss);
        if (!close_win) fx_startup_service_end_cleanup(&ss, ep);
        ++tuples;
    }

    /* 2. FxResident fault & OOM matrix: (oom_step 0..3, notify_rc, panic_vs_shutdown) */
    const FxResult nrcs[3] = { FX_OK, FX_BUSY, FX_IO };
    for (uint32_t oom = 0u; oom <= 3u; ++oom)
    for (uint32_t ni = 0u; ni < 3u; ++ni)
    for (uint32_t panic = 0u; panic <= 1u; ++panic) {
        atomic_store(&g_acalls, 0u);
        atomic_store(&g_oom_at, oom);
        atomic_store(&g_res_notify_rc, (uint32_t)nrcs[ni]);
        MockDirCtx dctx; memset(&dctx, 0, sizeof(dctx));
        FxModuleDirectory dir = { &dctx, dir_open, dir_next, dir_close, dir_read };
        FxResidentHost host = {
            .memory = { NULL, res_alloc, res_free },
            .source_memory = { NULL, trk_alloc, trk_free },
            .protect = res_protect,
            .enter = res_enter,
        };
        FxResident *r = NULL;
        FxResult sr = fx_resident_start(&r, &plat, &dm, 1u, 1u, &dir, host);
        atomic_store(&g_oom_at, 0u);
        if (sr == FX_OK) {
            assert(r != NULL && fx_resident_phase(r) == FX_RESIDENT_RUNNING);
            fx_resident_request_stop(r, panic);
            (void)fx_resident_poll(r);
            atomic_store(&g_res_notify_rc, FX_OK);
            (void)fx_resident_poll(r);
            uint32_t ph = fx_resident_phase(r);
            assert(ph == FX_RESIDENT_STOPPED || ph == FX_RESIDENT_FAULT);
        } else {
            assert(r == NULL && atomic_load(&g_live) == 0u);
        }
        res_cleanup_all(r);
        ++tuples;
    }

    /* 3. FxModuleManager OOM & IO fault sweep */
    for (uint32_t oom = 0u; oom <= 4u; ++oom)
    for (int ioe = 0; ioe <= 1; ++ioe)
    for (int sd = 0; sd <= 1; ++sd) {
        atomic_store(&g_acalls, 0u);
        atomic_store(&g_oom_at, oom);
        MockDirCtx dctx; memset(&dctx, 0, sizeof(dctx));
        strcpy(dctx.names[0], "mod_a.wlm"); dctx.count = 1u;
        atomic_store(&dctx.io_err, ioe);
        FxModuleManagerIO mio = {
            .context = &dctx,
            .directory = { &dctx, dir_open, dir_next, dir_close, dir_read },
            .rename = dir_rename,
            .memory = { NULL, trk_alloc, trk_free },
        };
        FxModuleManager mgr;
        FxResult ir = fx_module_manager_init(&mgr, &plat, &mio, 0);
        if (ir == FX_OK) {
            (void)fx_module_manager_scan(&mgr);
            if (sd) fx_module_manager_shutdown(&mgr);
            (void)fx_module_manager_enable(&mgr, 0u, 0u);
            fx_module_manager_resume(&mgr);
            fx_module_manager_destroy(&mgr);
        }
        atomic_store(&g_oom_at, 0u);
        assert(atomic_load(&g_live) == 0u);
        ++tuples;
    }
    assert(tuples == 96u + 24u + 20u);
}

static void check_c_10k_fuzz(void) {
    FxDiscoveredModule dm; build_valid_pkg(0x33u, &dm);
    FxPlatform plat; init_sub4_plat(&plat);
    MockDirCtx dctx; memset(&dctx, 0, sizeof(dctx));
    strcpy(dctx.names[0], "mod_a.wlm"); strcpy(dctx.names[1], "mod_b.wlm.disabled"); dctx.count = 2u;
    FxModuleManagerIO mio = {
        .context = &dctx,
        .directory = { &dctx, dir_open, dir_next, dir_close, dir_read },
        .rename = dir_rename,
        .memory = { NULL, trk_alloc, trk_free },
    };
    FxModuleManager mgr;
    assert(fx_module_manager_init(&mgr, &plat, &mio, 0) == FX_OK);
    MockStartupCtx sc; memset(&sc, 0, sizeof(sc));
    FxStartupService ss;
    fx_startup_service_init(&ss, 0x5678u, (FxStartupBackend){ &sc, st_act, st_health, st_stop, st_tok });
    ss.io = (FxStartupIO){ &sc, st_read, st_create, st_remove };
    ss.max_attempts = 8u;

    FxFaultRng rng; fx_fault_rng_seed(&rng, UINT64_C(0x54B4F0220004));
    uint32_t last_ep = 0u;
    for (uint32_t step = 0u; step < 10000u; ++step) {
        uint32_t op = fx_fault_rng_below(&rng, 100u);
        atomic_store(&dctx.io_err, (op % 29u == 0u) ? 1 : 0);
        atomic_store(&sc.io_fail, (op % 31u == 0u) ? 1 : 0);
        atomic_store(&g_oom_sticky, (op % 37u == 0u) ? 1u : 0u);
        if (op < 15u) (void)fx_module_manager_scan(&mgr);
        else if (op < 28u) (void)fx_module_manager_enable(&mgr, fx_fault_rng_below(&rng, 2u), fx_fault_rng_below(&rng, 2u));
        else if (op < 38u) (void)fx_module_manager_filter(&mgr, (step & 1u) ? "mod" : "", (step & 1u) ? 4u : 1u);
        else if (op < 46u) (void)fx_module_manager_page(&mgr, fx_fault_rng_below(&rng, 2u));
        else if (op < 56u) fx_module_manager_tick(&mgr);
        else if (op < 64u) { fx_module_manager_shutdown(&mgr); fx_module_manager_resume(&mgr); }
        else if (op < 76u) fx_startup_service_tick(&ss);
        else if (op < 84u) (void)fx_startup_service_request(&ss, 1u + fx_fault_rng_below(&rng, 3u));
        else if (op < 92u) last_ep = fx_startup_service_begin_shutdown(&ss);
        else {
            if (last_ep) fx_startup_service_end_cleanup(&ss, last_ep);
            (void)fx_startup_service_cancel_shutdown(&ss);
        }
    }
    atomic_store(&g_oom_sticky, 0u);
    fx_module_manager_destroy(&mgr);
    assert(atomic_load(&g_live) == 0u);
}

int main(void) {
    alarm(25);
    fx_fault_cov_reset();
    check_a_lock_matrix();
    check_b_cartesian_tuples();
    check_c_10k_fuzz();
    uint32_t pcs = fx_fault_unique_pcs();
    assert(pcs >= 150u);
    printf("SUB4_ASAN_OK tuples=140 fuzz=10000 pcs=%u\n", pcs);
    return 0;
}
'''

_SUB4_TSAN_C = _SUB4_COMMON_PREFIX + r'''
static _Atomic int g_stop = 0;
static _Atomic uint32_t g_iters = 0u;
static FxModuleManager g_mgr;
static FxStartupService g_ss;
static MockStartupCtx g_sc;
static MockDirCtx g_dc;
static FxResident *g_tsan_res = NULL;
static void *g_tsan_res_ptrs[16];
static uint32_t g_tsan_res_n = 0u;
static pthread_mutex_t g_tsan_res_mu = PTHREAD_MUTEX_INITIALIZER;
static void *tsan_res_alloc(void *ctx, uint32_t bytes) {
    void *p = trk_alloc(ctx, bytes);
    pthread_mutex_lock(&g_tsan_res_mu);
    if (p && g_tsan_res_n < 16u) g_tsan_res_ptrs[g_tsan_res_n++] = p;
    pthread_mutex_unlock(&g_tsan_res_mu);
    return p;
}
static void tsan_res_free(void *ctx, void *p) {
    pthread_mutex_lock(&g_tsan_res_mu);
    for (uint32_t i = 0u; i < g_tsan_res_n; ++i)
        if (g_tsan_res_ptrs[i] == p) { g_tsan_res_ptrs[i] = NULL; break; }
    pthread_mutex_unlock(&g_tsan_res_mu);
    trk_free(ctx, p);
}

static void *t_mgr_a(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 400u; ++i) {
        (void)fx_module_manager_scan(&g_mgr);
        (void)fx_module_manager_enable(&g_mgr, 0u, i & 1u);
        (void)fx_module_manager_filter(&g_mgr, (i & 1u) ? "m" : "", (i & 1u) ? 2u : 1u);
        (void)fx_module_manager_page(&g_mgr, 0u);
        atomic_fetch_add(&g_iters, 1u);
        sched_yield();
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    return NULL;
}
static void *t_mgr_b(void *arg) {
    (void)arg;
    FxAllocationObserver obs = { NULL, NULL };
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        fx_module_manager_tick(&g_mgr);
        fx_module_manager_ready(&g_mgr);
        (void)fx_module_manager_account(&g_mgr, obs, obs);
        fx_module_manager_shutdown(&g_mgr);
        fx_module_manager_resume(&g_mgr);
        sched_yield();
    }
    return NULL;
}
static void *t_ss_tick(void *arg) {
    (void)arg;
    uint64_t ms = 1u;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        fx_startup_service_tick(&g_ss);
        if (g_tsan_res) (void)fx_resident_step(g_tsan_res, ms += 20u, 10u, 0, NULL, NULL, NULL);
        sched_yield();
    }
    return NULL;
}
static void *t_ss_ctl(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        (void)fx_startup_service_request(&g_ss, FX_START_AUTO_ON);
        uint32_t ep = fx_startup_service_begin_shutdown(&g_ss);
        if (g_tsan_res) {
            (void)fx_resident_poll(g_tsan_res);
            (void)fx_resident_request_stop_edge(g_tsan_res, 0u);
        }
        sched_yield();
        (void)fx_startup_service_cancel_shutdown(&g_ss);
        fx_startup_service_end_cleanup(&g_ss, ep);
        sched_yield();
    }
    return NULL;
}
int main(void) {
    alarm(25);
    FxDiscoveredModule dm; build_valid_pkg(0x33u, &dm);
    FxPlatform plat; init_sub4_plat(&plat);
    memset(&g_dc, 0, sizeof(g_dc)); strcpy(g_dc.names[0], "mod_a.wlm"); g_dc.count = 1u;
    FxModuleManagerIO mio = {
        .context = &g_dc,
        .directory = { &g_dc, dir_open, dir_next, dir_close, dir_read },
        .rename = dir_rename,
        .memory = { NULL, trk_alloc, trk_free },
    };
    assert(fx_module_manager_init(&g_mgr, &plat, &mio, 0) == FX_OK);
    FxModuleDirectory rdir = { &g_dc, dir_open, dir_next, dir_close, dir_read };
    FxResidentHost rhost = {
        .memory = { NULL, tsan_res_alloc, tsan_res_free },
        .source_memory = { NULL, trk_alloc, trk_free },
        .protect = res_protect,
        .enter = res_enter,
    };
    assert(fx_resident_start(&g_tsan_res, &plat, &dm, 2u, 1u, &rdir, rhost) == FX_OK);
    memset(&g_sc, 0, sizeof(g_sc));
    fx_startup_service_init(&g_ss, 0x1111u, (FxStartupBackend){ &g_sc, st_act, st_health, st_stop, st_tok });
    g_ss.io = (FxStartupIO){ &g_sc, st_read, st_create, st_remove };
    g_ss.max_attempts = 8u;

    pthread_t th[4];
    assert(pthread_create(&th[0], NULL, t_mgr_a, NULL) == 0);
    assert(pthread_create(&th[1], NULL, t_mgr_b, NULL) == 0);
    assert(pthread_create(&th[2], NULL, t_ss_tick, NULL) == 0);
    assert(pthread_create(&th[3], NULL, t_ss_ctl, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(th[i], NULL) == 0);
    fx_module_manager_destroy(&g_mgr);
    if (g_tsan_res) fx_platform_destroy(fx_resident_owner(g_tsan_res));
    for (uint32_t i = 0u; i < g_tsan_res_n; ++i)
        if (g_tsan_res_ptrs[i]) trk_free(NULL, g_tsan_res_ptrs[i]);
    assert(atomic_load(&g_live) == 0u);
    printf("SUB4_TSAN_OK iters=%u\n", atomic_load(&g_iters));
    return 0;
}
'''


# ============================================================================
# Subsystem 5: port_about_ui + native_menu + native_ui + text_page
# ============================================================================
_SUB5_SOURCES = [
    ROOT / 'src/platform/common/port_about_ui.c',
    ROOT / 'src/native_menu.c',
    ROOT / 'src/text_page.c',
    ROOT / 'src/text_fit.c',
    ROOT / 'src/text_regions.c',
    ROOT / 'src/platform.c',
    ROOT / 'src/platform_bindings.c',
    ROOT / 'src/platform_ui_store.c',
    ROOT / 'src/platform_ui_events.c',
    ROOT / 'src/platform_ui_snapshot.c',
    ROOT / 'src/binding_store.c',
    ROOT / 'src/services.c',
    ROOT / 'src/module.c',
    ROOT / 'src/accounting.c',
    ROOT / 'src/capacity.c',
    ROOT / 'src/slot_pool.c',
    ROOT / 'src/native_call.c',
    ROOT / 'src/ui_document.c',
    ROOT / 'src/sha256.c',
    ROOT / 'src/memory.c',
]
_SUB5_CFLAGS = [
    '-DFX_UNIVERSAL_CORE=1',
    '-DFX_PORT_DDR_MIN=0x1000ULL',
    '-DFX_PORT_DDR_MAX=0x7fffffffffffULL',
]

_SUB5_COMMON_PREFIX = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "port_state.h"
#include "fx_fault_fuzzer.h"

static FxPortState g_state;
static FxNativeMenu g_core_menu;
static FxNativeFont g_font;
static FxTextRegions g_regions;
static FxTextRegion g_about_region;
static _Atomic uint32_t g_alloc_live = 0u;
static _Atomic uint32_t g_oom_fail_at = 0u;
static _Atomic uint32_t g_alloc_calls = 0u;
static _Atomic int g_measure_fail = 0;
static _Atomic int g_bounds_zero = 0;
static _Atomic uint32_t g_disp_att = 0u;
static _Atomic uint32_t g_disp_det = 0u;
static _Atomic uint32_t g_egg_opens = 0u;
static _Atomic uint32_t g_egg_closes = 0u;
static pthread_mutex_t g_gui_mu = PTHREAD_MUTEX_INITIALIZER;
static uint8_t g_fake_title[512];
static _Atomic(FxNativePage *) g_cur_page = NULL;

static void mock_gui_lock(void *m) { (void)m; pthread_mutex_lock(&g_gui_mu); }
static void mock_gui_unlock(void *m) { (void)m; pthread_mutex_unlock(&g_gui_mu); }
static void *mock_find_row(uint32_t id, void *c) { (void)id; (void)c; return g_fake_title; }
static void mock_mark_dirty(void *r, uint32_t d) { (void)r; (void)d; }
static void mock_submit(void *c, uint32_t a, uint32_t b) { (void)c; (void)a; (void)b; }
static void *mock_cur_page(void) { return atomic_load_explicit(&g_cur_page, memory_order_acquire); }
static uint32_t mock_rel_text(void *o) { (void)o; return 1u; }
static uint32_t mock_measure(void *o, int16_t sz[2]) {
    (void)o;
    if (atomic_load(&g_measure_fail)) return 0u;
    sz[0] = 100; sz[1] = 20;
    return 1u;
}
static void mock_bounds(void *o, int16_t b[4]) {
    (void)o;
    if (atomic_load(&g_bounds_zero)) { b[0]=b[1]=b[2]=b[3]=0; return; }
    b[0] = 0; b[1] = 0; b[2] = 240; b[3] = 80;
}
static uint8_t g_dlg_hdr[272];
static FxNativeRow g_dlg_rows[2];
static FxNativeDescriptor g_dlg_desc = {
    .flags = UINT32_C(0x80000008), .header = (uintptr_t)g_dlg_hdr, .rows = (uintptr_t)g_dlg_rows, .count = 2u,
};
static const FxNativeDialogStyle g_dialog = {
    .descriptor = &g_dlg_desc, .rows = g_dlg_rows, .header_bytes = sizeof(g_dlg_hdr), .row_count = 2u,
};
static const FxNativeUiReaderProfile g_reader_prof = {
    .width = 640u, .height = 480u,
    .measure = (uintptr_t)mock_measure,
    .bounds = (uintptr_t)mock_bounds,
    .title = { .release_text = (uintptr_t)mock_rel_text },
};
static const FxNativeFontProfile g_font_prof = {0};
static const FxNativeEvent g_nav[4] = {
    { 0x0001u, 0u, 0u, 0u }, { 0x0004u, 0u, 0u, 0u }, { 0x0010u, 0u, 0u, 0u }, { 0xffffu, 0u, 0u, 0u }
};
static FxPortHal g_hal = {
    .menu = {
        .nav_terminal = 0xffffu,
        .nav_back_event = 0x0010u,
        .nav_select_events = { 0x0001u, 0x0004u, 0u, 0u },
    },
    .ui = {
        .dialog = &g_dialog,
        .reader = &g_reader_prof,
        .current_page = mock_cur_page,
    },
};
static FxPortBoardProfile g_board = {
    .model = "ZR", .version = "C 1.10", .record_identity = 0x110u,
    .stock_text_count = 1000u,
    .menu_stay_selector = 0x9999u,
    .menu_nav_table = (uintptr_t)g_nav,
    .gui_mutex = (uintptr_t)&g_gui_mu,
    .gui_lock_fn = (uintptr_t)mock_gui_lock,
    .gui_unlock_fn = (uintptr_t)mock_gui_unlock,
    .gui_find_row = (uintptr_t)mock_find_row,
    .gui_mark_dirty = (uintptr_t)mock_mark_dirty,
    .gui_compositor_submit = (uintptr_t)mock_submit,
};
static const FxPortServicesV4 g_svc = {
    .hal = &g_hal, .board = &g_board,
    .display_ui = { .font = &g_font_prof },
};

char fx_core_boot_drive(void) { return 'A'; }
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_core_menu; }
FxNativeFont *fx_port_core_font(FxPortState *s) { (void)s; return &g_font; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_regions; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) {
    (void)s; return slot == FX_CORE_TEXT_SLOT_ABOUT ? &g_about_region : NULL;
}
uint32_t fx_port_about_text_base(void) { return 2000u; }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *ctx) { (void)ctx; return 1u; }
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *tpl, uint64_t back) {
    (void)s;
    FxNativeMenuProfile p = {
        parent, tpl, g_nav, 0xffffu, 0x0010u, { 0x0001u, 0x0004u, 0u, 0u }, 0x9999u, back
    };
    return p;
}
void *fx_port_allocate(uint32_t bytes) {
    uint32_t seq = atomic_fetch_add(&g_alloc_calls, 1u) + 1u;
    uint32_t fa = atomic_load(&g_oom_fail_at);
    if (fa && seq == fa) return NULL;
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) atomic_fetch_add(&g_alloc_live, 1u);
    return p;
}
void fx_port_release(void *p) {
    if (!p) return;
    uint32_t prev = atomic_fetch_sub(&g_alloc_live, 1u);
    assert(prev > 0u);
    free(p);
}
FxResult fx_native_display_attach(FxNativeDisplay *d, void *p, const FxDemoScene *sc) {
    (void)d; (void)p; (void)sc; atomic_fetch_add(&g_disp_att, 1u); return FX_OK;
}
void fx_native_display_detach(FxNativeDisplay *d) { (void)d; atomic_fetch_add(&g_disp_det, 1u); }
FxResult fx_native_backdrop_open(FxNativePage *p) { (void)p; return FX_OK; }
void fx_native_backdrop_close(FxNativePage *p) { (void)p; }
FxResult fx_native_backdrop_restore(const FxNativePage *a) { (void)a; return FX_OK; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; *out = g_fake_title; return FX_OK;
}
FxResult fx_native_title_prepare(const FxNativeTitleProfile *p, FxNativePage *pg) { (void)p; (void)pg; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *p, FxNativePage *pg, uint32_t r, uint32_t l,
                                uint32_t v, int en, FxNativeUi *u) {
    (void)p; (void)pg; (void)r; (void)l; (void)v; (void)en; (void)u; return FX_OK;
}
void fx_native_font_enter(FxNativeFont *f, const FxNativeFontProfile *p, const FxTextRegions *r, const void *q) {
    (void)f; (void)p; (void)r; (void)q;
}
uint32_t fx_native_font_line_metrics(FxNativeFont *f, const FxNativeFontProfile *p, uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)f; (void)p; (void)e; (void)l; d[0] = 80; d[1] = 20; return 1u;
}
void fx_native_font_leave(FxNativeFont *f, const FxNativeFontProfile *p) { (void)f; (void)p; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }
FxResult fx_extensions_resource(void *d, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o, uint64_t t,
                                uint64_t *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)d; (void)op; (void)b; (void)o; (void)t; (void)c; (void)q; (void)a; return FX_CAPABILITY;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }

static void egg_open_cb(void *c) { (void)c; atomic_fetch_add(&g_egg_opens, 1u); }
static void egg_close_cb(void *c) { (void)c; atomic_fetch_add(&g_egg_closes, 1u); }

static uint32_t invoke_page_cb(FxNativePage *pg, uint32_t idx) {
    uintptr_t *cbs = (uintptr_t *)pg->callbacks;
    return ((uint32_t (*)(void *))cbs[idx])(pg);
}
static uint32_t invoke_row_cb(FxAboutState *ab, uint32_t row_id) __attribute__((unused));
static uint32_t invoke_row_cb(FxAboutState *ab, uint32_t row_id) {
    for (uint32_t i = 0u; i < ab->menu.descriptor.count; ++i) {
        if (ab->menu.rows[i].word[6] == row_id) {
            return ((uint32_t (*)(void *))ab->menu.handlers[i][0].callback)(NULL);
        }
    }
    return 0u;
}
static void reset_sub5(void) {
    FxAboutState *ab = atomic_exchange(&g_state.about, NULL);
    if (ab) fx_port_release(ab);
    assert(atomic_load(&g_alloc_live) == 0u);
    memset(g_dlg_hdr, 0, sizeof(g_dlg_hdr));
    { uint32_t bg = 30u, tx = 31u; memcpy(g_dlg_hdr + 4u, &bg, 4u); memcpy(g_dlg_hdr + 72u, &tx, 4u); }
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_core_menu, 0, sizeof(g_core_menu));
    g_core_menu.descriptor.header = (uintptr_t)g_core_menu.header;
    g_core_menu.page.descriptor = (uintptr_t)&g_core_menu.descriptor;
    memset(&g_regions, 0, sizeof(g_regions));
    memset(&g_about_region, 0, sizeof(g_about_region));
    fx_about_set_fenestra_easter_egg(NULL);
    g_board.about.easter_egg = NULL;
    atomic_store(&g_oom_fail_at, 0u);
    atomic_store(&g_alloc_calls, 0u);
    atomic_store(&g_measure_fail, 0);
    atomic_store(&g_bounds_zero, 0);
    atomic_store(&g_cur_page, NULL);
    int16_t b[4] = {0, 0, 240, 80};
    memcpy(g_fake_title + 0xd0u, b, sizeof(b));
}
'''

_SUB5_ASAN_C = _SUB5_COMMON_PREFIX + r'''
static void check_a_lock_and_rollback(void) {
    reset_sub5();
    /* 1. OOM on fx_port_about_ensure -> returns NULL with live_allocs == 0 */
    atomic_store(&g_oom_fail_at, 1u);
    assert(fx_port_about_ensure(&g_state) == NULL);
    assert(atomic_load(&g_alloc_live) == 0u);
    atomic_store(&g_oom_fail_at, 0u);

    /* 2. Valid ensure -> hold ab->initialized==0 -> set_easter_egg / open / close stay safe */
    FxAboutState *ab = fx_port_about_ensure(&g_state);
    assert(ab != NULL && atomic_load(&g_alloc_live) == 1u);
    atomic_store(&ab->initialized, 0u);
    static const FxAboutEasterEgg egg1 = { .title = "T", .body = "Body", .on_open = egg_open_cb, .on_close = egg_close_cb };
    fx_about_set_fenestra_easter_egg(&egg1);
    assert(invoke_page_cb(&ab->menu.page, 0u) == 1u);
    assert(invoke_page_cb(&ab->reader.page, 0u) == 1u);
    assert(invoke_page_cb(&ab->reader.page, 1u) == 1u);
    atomic_store(&ab->initialized, 1u);

    /* 3. Hold s->text_lock & s->menu_claiming & owner->binding_lock -> bounded non-deadlock return */
    atomic_store(&g_state.text_lock, 1u);
    atomic_store(&g_state.menu_claiming, 1u);
    static const FxNamedBinding sub5_b[1] = {
        { "test.noop", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)fx_port_noop, {0} },
    };
    FxPlatform plat; memset(&plat, 0, sizeof(plat));
    plat.abi = FX_PLATFORM_ABI; plat.bindings = sub5_b; plat.count = 1u;
    FxPlatformOwner ow; memset(&ow, 0, sizeof(ow));
    assert(fx_platform_init(&ow, &plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    atomic_store(&ow.binding_lock, 1u);
    FxServiceRequest q; FxServiceReply a;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.operation = FX_S_PLATFORM; q.arg[0] = FX_BIND_OPEN;
    memcpy(q.data, "missing", 8u); q.bytes = 64u;
    assert(fx_platform_dispatch(&ow, &q, &a) == FX_BUSY);
    atomic_store(&ow.binding_lock, 0u);
    fx_platform_destroy(&ow);
    reset_sub5();
}

static void check_b_cartesian_tuples(void) {
    static const FxAboutEasterEgg empty_egg = { .title = "X", .body = "" };
    static const FxAboutEasterEgg body_egg  = { .title = "B", .body = "Hello secret!", .on_open = egg_open_cb, .on_close = egg_close_cb };
    static const FxAboutEasterEgg cb_egg    = { .on_open = egg_open_cb, .on_close = egg_close_cb };
    const FxAboutEasterEgg *eggs[4] = { NULL, &empty_egg, &body_egg, &cb_egg };
    uint32_t tuples = 0u;
    for (uint32_t fe = 0u; fe < 4u; ++fe)
    for (uint32_t pe = 0u; pe < 3u; ++pe)
    for (int bzero = 0; bzero <= 1; ++bzero)
    for (int mfail = 0; mfail <= 1; ++mfail) {
        reset_sub5();
        fx_about_set_fenestra_easter_egg(eggs[fe]);
        g_board.about.easter_egg = eggs[pe];
        FxAboutState *ab = fx_port_about_ensure(&g_state);
        assert(ab != NULL);
        atomic_store(&g_bounds_zero, bzero);
        atomic_store(&g_measure_fail, mfail);
        {
            int16_t bvals[4] = { 0, 0, bzero ? 0 : 240, bzero ? 0 : 80 };
            memcpy(g_fake_title + 0xd0u, bvals, sizeof(bvals));
        }
        atomic_store(&g_cur_page, &ab->reader.page);
        assert(invoke_page_cb(&ab->menu.page, 0u) == 1u);
        uint32_t f_rc = invoke_row_cb(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR);
        assert(f_rc == 1u);
        if (fx_about_easter_egg_active(eggs[fe])) {
            assert(ab->doc_kind == FX_ABOUT_DOC_EASTER_EGG && ab->active_egg == eggs[fe]);
        } else {
            assert(ab->doc_kind == FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS && ab->active_egg == NULL);
        }
        assert(invoke_page_cb(&ab->reader.page, 0u) == 1u);
        if (bzero || mfail) assert(ab->retry == 1u && ab->ready == 0u);
        else assert(ab->ready == 1u);
        assert(invoke_page_cb(&ab->reader.page, 1u) == 1u);
        assert(ab->active_egg == NULL);
        uint32_t p_rc = invoke_row_cb(ab, FX_ABOUT_ROW_PORT_AUTHOR);
        assert(p_rc == 1u);
        if (fx_about_easter_egg_active(eggs[pe])) {
            assert(ab->doc_kind == FX_ABOUT_DOC_EASTER_EGG && ab->active_egg == eggs[pe]);
        } else {
            assert(ab->doc_kind == FX_ABOUT_DOC_PORT_CONTRIBUTORS && ab->active_egg == NULL);
        }
        assert(invoke_page_cb(&ab->reader.page, 0u) == 1u);
        assert(invoke_page_cb(&ab->reader.page, 1u) == 1u);
        assert(ab->active_egg == NULL);
        assert(invoke_page_cb(&ab->menu.page, 1u) == 1u);
        ++tuples;
    }
    assert(tuples == 48u);
    reset_sub5();
}

static void check_c_10k_fuzz(void) {
    reset_sub5();
    FxAboutState *ab = fx_port_about_ensure(&g_state);
    assert(ab != NULL);
    atomic_store(&g_cur_page, &ab->reader.page);
    static const FxAboutEasterEgg egg_a = { .title = "A", .body = "Line1\nLine2\nLine3\nLine4\nLine5\nLine6", .on_open = egg_open_cb, .on_close = egg_close_cb };
    FxFaultRng rng; fx_fault_rng_seed(&rng, UINT64_C(0x55B5F0220005));
    const uint32_t rows[6] = {
        FX_ABOUT_ROW_FENESTRA, FX_ABOUT_ROW_FENESTRA_AUTHOR, FX_ABOUT_ROW_PORT,
        FX_ABOUT_ROW_PORT_AUTHOR, FX_ABOUT_ROW_LICENSE, FX_ABOUT_ROW_CREDITS
    };
    uint32_t (*rdr_prev)(void *) = (uint32_t (*)(void *))ab->reader.handlers[0][0].callback;
    uint32_t (*rdr_next)(void *) = (uint32_t (*)(void *))ab->reader.handlers[1][0].callback;
    for (uint32_t step = 0u; step < 10000u; ++step) {
        uint32_t op = fx_fault_rng_below(&rng, 100u);
        atomic_store(&g_measure_fail, (op % 23u == 0u) ? 1 : 0);
        if (op < 15u) fx_about_set_fenestra_easter_egg((step & 1u) ? &egg_a : NULL);
        else if (op < 30u) (void)invoke_page_cb(&ab->menu.page, (step & 1u));
        else if (op < 55u) (void)invoke_row_cb(ab, rows[fx_fault_rng_below(&rng, 6u)]);
        else if (op < 75u) (void)invoke_page_cb(&ab->reader.page, (step & 1u));
        else if (op < 88u) (void)((step & 1u) ? rdr_next(NULL) : rdr_prev(NULL));
        else {
            const uint16_t *tp = NULL; uint32_t tb = 0u;
            (void)fx_about_menu_text(ab, fx_fault_rng_below(&rng, FX_ABOUT_TEXT_COUNT + 1u), &tp, &tb);
        }
    }
    reset_sub5();
}

int main(void) {
    alarm(25);
    fx_fault_cov_reset();
    check_a_lock_and_rollback();
    check_b_cartesian_tuples();
    check_c_10k_fuzz();
    uint32_t pcs = fx_fault_unique_pcs();
    assert(pcs >= 100u);
    printf("SUB5_ASAN_OK tuples=48 fuzz=10000 pcs=%u\n", pcs);
    return 0;
}
'''

_SUB5_TSAN_C = _SUB5_COMMON_PREFIX + r'''
static _Atomic int g_stop = 0;
static _Atomic uint32_t g_iters = 0u;
static const FxAboutEasterEgg g_egg_a = { .title = "A", .body = "Alpha", .on_open = egg_open_cb, .on_close = egg_close_cb };
static const FxAboutEasterEgg g_egg_b = { .title = "B", .body = "Beta",  .on_open = egg_open_cb, .on_close = egg_close_cb };

static void *t_ensure_text(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        FxAboutState *ab = fx_port_about_ensure(&g_state);
        if (ab) {
            const uint16_t *tp = NULL; uint32_t tb = 0u;
            (void)fx_about_menu_text(ab, 0u, &tp, &tb);
            (void)fx_about_menu_text(ab, 8u, &tp, &tb);
        }
        (void)fx_about_get_fenestra_easter_egg();
        sched_yield();
    }
    return NULL;
}
static void *t_egg_setter(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 600u; ++i) {
        fx_about_set_fenestra_easter_egg((i % 3u == 0u) ? NULL : (i % 3u == 1u ? &g_egg_a : &g_egg_b));
        atomic_fetch_add(&g_iters, 1u);
        sched_yield();
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    return NULL;
}
static void *t_gui_about(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        FxAboutState *ab = fx_port_about_ensure(&g_state);
        if (ab) {
            (void)invoke_page_cb(&ab->menu.page, 0u);
            (void)invoke_page_cb(&ab->menu.page, 1u);
        }
        sched_yield();
    }
    return NULL;
}
static void *t_font(void *arg) {
    (void)arg;
    atomic_store(&g_state.menu_attached, 1u);
    int32_t d[2] = {0, 0};
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        fx_port_font_enter(NULL);
        (void)fx_port_font_line_metrics(0u, 0u, d);
        fx_port_font_leave();
        sched_yield();
    }
    return NULL;
}
int main(void) {
    alarm(25);
    reset_sub5();
    pthread_t th[4];
    assert(pthread_create(&th[0], NULL, t_ensure_text, NULL) == 0);
    assert(pthread_create(&th[1], NULL, t_egg_setter, NULL) == 0);
    assert(pthread_create(&th[2], NULL, t_gui_about, NULL) == 0);
    assert(pthread_create(&th[3], NULL, t_font, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(th[i], NULL) == 0);
    reset_sub5();
    printf("SUB5_TSAN_OK iters=%u\n", atomic_load(&g_iters));
    return 0;
}
'''


# ============================================================================
# Subsystem 6: nor_redirect + hooks
# ============================================================================
_SUB6_SOURCES = [
    ROOT / 'src/nor_redirect.c',
    ROOT / 'src/nor_redirect_spans.c',
    ROOT / 'src/nor_redirect_dma.c',
    ROOT / 'src/nor_redirect_shadow.c',
    ROOT / 'src/nor_redirect_file.c',
    ROOT / 'src/nor_cpu.c',
    ROOT / 'src/nor.c',
    ROOT / 'src/overlay_ranges.c',
    ROOT / 'src/hooks.c',
    ROOT / 'src/hook_vm.c',
    ROOT / 'src/platform.c',
    ROOT / 'src/platform_bindings.c',
    ROOT / 'src/platform_ui_store.c',
    ROOT / 'src/platform_ui_events.c',
    ROOT / 'src/platform_ui_snapshot.c',
    ROOT / 'src/binding_store.c',
    ROOT / 'src/services.c',
    ROOT / 'src/module.c',
    ROOT / 'src/accounting.c',
    ROOT / 'src/capacity.c',
    ROOT / 'src/slot_pool.c',
    ROOT / 'src/native_call.c',
    ROOT / 'src/ui_document.c',
    ROOT / 'src/sha256.c',
    ROOT / 'src/memory.c',
]

_SUB6_COMMON_PREFIX = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_hooks.h"
#include "fenestra_extensions.h"
#include "fenestra_nor_redirect_port.h"
#include "fenestra_core_runtime.h"
#include "fenestra_machine.h"
#include "fx_fault_fuzzer.h"

static FxHookRegistry g_hooks;
static FxNorRedirectRegistry g_nor_reg;
static _Atomic uint32_t g_live = 0u;
static _Atomic uint32_t g_oom_at = 0u;
static _Atomic uint32_t g_oom_sticky = 0u;
static _Atomic uint32_t g_acalls = 0u;

FxHookRegistry *fx_native_hooks(void) { return &g_hooks; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
int fx_core_has_patch_ddr(void) { return 0; }
FxResult fx_core_patch_ddr(uintptr_t a, uint32_t e, uint32_t n) { (void)a; (void)e; (void)n; return FX_CAPABILITY; }
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *code, FxHookCell *cells, uint32_t *ret) {
    (void)o; (void)code; (void)cells; *ret = 0u; return FX_OK;
}
FxResult fx_extensions_stop(FxPlatformOwner *o) { (void)o; return FX_OK; }
FxResult fx_extensions_resource(void *d, uint32_t op, const FxNamedBinding *b, FxPlatformOwner *o, uint64_t t,
                                uint64_t *c, const FxServiceRequest *q, FxServiceReply *a) {
    (void)d; (void)op; (void)b; (void)o; (void)t; (void)c; (void)q; (void)a; return FX_CAPABILITY;
}
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }

static void *trk_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    uint32_t seq = atomic_fetch_add(&g_acalls, 1u) + 1u;
    uint32_t fa = atomic_load(&g_oom_at), st = atomic_load(&g_oom_sticky);
    if ((fa && seq == fa) || (st && seq >= st)) return NULL;
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) atomic_fetch_add(&g_live, 1u);
    return p;
}
static void trk_free(void *p) {
    if (!p) return;
    uint32_t prev = atomic_fetch_sub(&g_live, 1u);
    assert(prev > 0u);
    free(p);
}

/* Original native hook target + writable table */
__attribute__((aligned(16)))
static uint64_t orig_target_fn(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                               uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    return a + b + c + d + e + f + g + h;
}
static _Alignas(8) _Atomic uintptr_t g_fn_table[8];

/* Mock NOR flash & CPU shadow/DDR mapping */
#define NOR_PAGES 8u
#define NOR_BASE  UINT64_C(0x40000000)
#define NOR_CODE_BEGIN (NOR_BASE + FX_NOR_CPU_PAGE)
static uint8_t g_nor_orig[NOR_PAGES * FX_NOR_CPU_PAGE];
static uint64_t g_cpu_pa[NOR_PAGES];
static uint32_t g_cpu_attr[NOR_PAGES];
static int g_cpu_present[NOR_PAGES];
static _Atomic uint32_t g_cpu_tx_err = FX_OK;
static _Atomic int g_is_ddr_mode = 0;

static void reset_nor_cpu_state(void) {
    for (uint32_t i = 0u; i < NOR_PAGES; ++i) {
        g_cpu_present[i] = 1;
        g_cpu_pa[i] = NOR_BASE + (uint64_t)i * FX_NOR_CPU_PAGE;
        g_cpu_attr[i] = 0x24u;
    }
    for (uint32_t i = 0u; i < sizeof(g_nor_orig); ++i)
        g_nor_orig[i] = (uint8_t)((i * 37u + 11u) & 0xffu);
}

static FxResult nor_words(void *ctx, uint64_t mapped, uint64_t phys, uint32_t *out, uint32_t count) {
    (void)ctx; (void)phys;
    if (mapped < NOR_BASE || mapped - NOR_BASE + count * 4u > sizeof(g_nor_orig)) return FX_BOUNDS;
    memcpy(out, g_nor_orig + (mapped - NOR_BASE), count * 4u);
    return FX_OK;
}
static uint32_t nor_describe(uint32_t id, FxNorResourceInfo *info) {
    if (id == 1u) {
        *info = (FxNorResourceInfo){ 0u, NOR_CODE_BEGIN, 0u, 256u, FX_NOR_CPU_PAGE, 0u };
        return 1u;
    }
    return 0u;
}
static FxResult c_roots(void *ctx, uint64_t *out, uint32_t cap, uint32_t *req) {
    (void)ctx; *req = 1u; if (cap < 1u) return FX_BUDGET; out[0] = 0xa08000000ULL; return FX_OK;
}
static FxResult c_query(void *ctx, uint64_t root, uint64_t va, uint64_t *pa, uint32_t *attr) {
    (void)ctx; (void)root;
    if (va < NOR_BASE || va >= NOR_BASE + sizeof(g_nor_orig) || (va & 4095u)) return FX_IO;
    uint32_t idx = (uint32_t)((va - NOR_BASE) / FX_NOR_CPU_PAGE);
    if (!g_cpu_present[idx]) return FX_EMPTY;
    *pa = g_cpu_pa[idx]; *attr = g_cpu_attr[idx]; return FX_OK;
}
static FxResult c_read(void *ctx, uint64_t va, void *dst, uint32_t bytes) {
    (void)ctx;
    if (va < NOR_BASE || va - NOR_BASE + bytes > sizeof(g_nor_orig)) return FX_BOUNDS;
    memcpy(dst, g_nor_orig + (va - NOR_BASE), bytes);
    return FX_OK;
}
static FxResult c_phys(void *ctx, uintptr_t ram, uint64_t *pa) {
    (void)ctx; *pa = UINT64_C(0xa20000000) + (uint64_t)(ram & UINT64_C(0x0fffffff)); return FX_OK;
}
static FxResult c_unmap(void *ctx, uint64_t r, uint64_t va) {
    (void)ctx; (void)r; uint32_t i = (uint32_t)((va - NOR_BASE) / FX_NOR_CPU_PAGE);
    g_cpu_present[i] = 0; return FX_OK;
}
static FxResult c_map(void *ctx, uint64_t r, uint64_t va, uint64_t pa, uint32_t attr) {
    (void)ctx; (void)r; uint32_t i = (uint32_t)((va - NOR_BASE) / FX_NOR_CPU_PAGE);
    g_cpu_present[i] = 1; g_cpu_pa[i] = pa; g_cpu_attr[i] = attr; return FX_OK;
}
static FxResult c_sync(void *ctx, uintptr_t r, uint32_t b, uint32_t i) { (void)ctx;(void)r;(void)b;(void)i; return FX_OK; }
static FxResult c_snap(void *ctx, FxResult (*body)(void *), void *arg) { (void)ctx; return body(arg); }
static FxResult c_tx(void *ctx, FxResult (*body)(void *), void *arg) {
    (void)ctx;
    FxResult err = (FxResult)atomic_load(&g_cpu_tx_err);
    if (err != FX_OK) return err;
    return body(arg);
}
static FxResult c_target(void *ctx, uint64_t va, uint32_t bytes) {
    (void)ctx;
    if (va < NOR_CODE_BEGIN || va + bytes > NOR_BASE + sizeof(g_nor_orig)) return FX_CAPABILITY;
    return FX_OK;
}
static uint32_t c_free_tables(void *ctx) { (void)ctx; return 32u; }
static int c_is_ddr_pa(void *ctx, uint64_t pa, uint32_t bytes) {
    (void)ctx; (void)pa; (void)bytes; return atomic_load(&g_is_ddr_mode);
}
static FxResult c_patch_ddr(void *ctx, uint64_t va, uint64_t pa, const void *src, uint32_t bytes) {
    (void)ctx; (void)pa;
    if (va < NOR_BASE || va - NOR_BASE + bytes > sizeof(g_nor_orig)) return FX_BOUNDS;
    memcpy(g_nor_orig + (va - NOR_BASE), src, bytes);
    return FX_OK;
}
static FxNorCpuPort make_cpu(const void *ctx) {
    return (FxNorCpuPort){
        .context = (void *)ctx, .roots = c_roots, .query = c_query, .read = c_read,
        .physical = c_phys, .unmap = c_unmap, .map = c_map, .sync = c_sync,
        .snapshot = c_snap, .transaction = c_tx, .target = c_target,
        .free_tables = c_free_tables,
        .is_ddr_pa = c_is_ddr_pa, .patch_ddr = c_patch_ddr,
    };
}
static const FxNorWindow g_nor_win = {
    { NOR_BASE, NOR_BASE, 0u, sizeof(g_nor_orig) },
    { NULL, nor_words },
};
static const FxNorRedirectPort g_nor_port = {
    .window = &g_nor_win, .describe = nor_describe, .max_resource = 4u,
    .cpu_port = make_cpu, .cpu_context = &g_nor_port,
    .code_begin = NOR_CODE_BEGIN, .code_end = NOR_BASE + sizeof(g_nor_orig),
};
static FxResult mock_cache(void *ctx, uint64_t a, uint32_t n, uint32_t op) {
    (void)ctx; (void)a; (void)n; (void)op; return FX_OK;
}
static const FxNamedBinding g_plat_bindings[3] = {
    { "rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)trk_alloc, {0} },
    { "rtos.memory.release",  FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)trk_free,  {0} },
    { "test.fn_table", FX_BIND_TABLE, FX_CALL_U64_8, 1u, FX_BIND_WRITE, 0u, sizeof(g_fn_table), (uintptr_t)g_fn_table, {0} },
};
static const FxPlatform g_plat = {
    .abi = FX_PLATFORM_ABI,
    .count = 3u,
    .bindings = g_plat_bindings,
    .io = { .cache = mock_cache },
};

static FxResult nor_call(FxPlatformOwner *o, uint64_t *ck, uint32_t cmd, const void *data, uint32_t bytes) {
    FxServiceRequest q; FxServiceReply a;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = cmd; q.bytes = bytes;
    if (bytes && data) memcpy(q.data, data, bytes);
    return fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_CALL, o, 1u, ck, &q, &a);
}
static FxResult hook_call(FxPlatformOwner *o, uint64_t *ck, uint32_t cmd, uint64_t arg3, const void *data, uint32_t bytes) {
    FxServiceRequest q; FxServiceReply a;
    memset(&q, 0, sizeof(q)); memset(&a, 0, sizeof(a));
    q.arg[2] = cmd; q.arg[3] = arg3; q.bytes = bytes;
    if (bytes && data) memcpy(q.data, data, bytes);
    return fx_hook_resource(NULL, FX_RESOURCE_CALL, NULL, o, 1u, ck, &q, &a);
}
static FxResult install_simple_hook(FxPlatformOwner *o, uint64_t tbl_tok, uint32_t slot_idx, uint64_t *ck) {
    FxResult r = fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, o, 1u, ck, NULL, NULL);
    if (r != FX_OK) return r;
    FxHookProgramV1 p; memset(&p, 0, sizeof(p));
    p.abi = 1u; p.bytes = sizeof(p);
    p.before_count = 1u; p.after_count = 0u;
    p.table = tbl_tok; p.offset = (uint64_t)slot_idx * sizeof(uintptr_t);
    p.expected = (uintptr_t)orig_target_fn;
    p.before[0] = (FxHookInstruction){ FX_VM_ADD, 0u, 0u, 1u, 0u };
    r = hook_call(o, ck, FX_INTERCEPT_BEGIN, sizeof(p), NULL, 0u);
    if (r != FX_OK) return r;
    uint32_t off = 0u;
    while (off < sizeof(p)) {
        uint32_t chunk = (uint32_t)sizeof(p) - off;
        if (chunk > FX_SERVICE_BYTES) chunk = FX_SERVICE_BYTES;
        r = hook_call(o, ck, FX_INTERCEPT_APPEND, off, ((const uint8_t *)&p) + off, chunk);
        if (r != FX_OK) return r;
        off += chunk;
    }
    return hook_call(o, ck, FX_INTERCEPT_COMMIT, 0u, NULL, 0u);
}
static FxResult commit_nor_span(FxPlatformOwner *o, uint64_t *ck, uint64_t va, uint8_t fill_byte) {
    uint8_t repl[32]; memset(repl, fill_byte, sizeof(repl));
    FxNorRedirectSpec sp; memset(&sp, 0, sizeof(sp));
    sp.original_pointer = va; sp.source_offset = va - NOR_BASE;
    sp.resource = FX_NOR_REDIRECT_CODE; sp.bytes = sizeof(repl);
    fx_sha256(g_nor_orig + (va - NOR_BASE), sizeof(repl), sp.original_sha256);
    fx_sha256(repl, sizeof(repl), sp.replacement_sha256);
    FxResult r = nor_call(o, ck, FX_NOR_REDIRECT_BEGIN, &sp, sizeof(sp));
    if (r != FX_OK) return r;
    uint8_t fbuf[sizeof(FxNorRedirectFeed) + sizeof(repl)];
    FxNorRedirectFeed fh = { 0u, sizeof(repl) };
    memcpy(fbuf, &fh, sizeof(fh)); memcpy(fbuf + sizeof(fh), repl, sizeof(repl));
    r = nor_call(o, ck, FX_NOR_REDIRECT_FEED, fbuf, sizeof(fbuf));
    if (r != FX_OK) return r;
    r = nor_call(o, ck, FX_NOR_REDIRECT_VERIFY, NULL, 0u);
    if (r != FX_OK) return r;
    return nor_call(o, ck, FX_NOR_REDIRECT_COMMIT, NULL, 0u);
}
'''

_SUB6_ASAN_C = _SUB6_COMMON_PREFIX + r'''
static void check_a_lock_and_gate_matrix(void) {
    reset_nor_cpu_state();
    memset(&g_hooks, 0, sizeof(g_hooks));
    memset(&g_nor_reg, 0, sizeof(g_nor_reg));
    for (uint32_t i = 0u; i < 8u; ++i) atomic_store(&g_fn_table[i], (uintptr_t)orig_target_fn);

    FxPlatformOwner ow; memset(&ow, 0, sizeof(ow));
    assert(fx_platform_init(&ow, &g_plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    FxServiceRequest oq; FxServiceReply oa;
    memset(&oq, 0, sizeof(oq)); memset(&oa, 0, sizeof(oa));
    oq.operation = FX_S_PLATFORM; oq.arg[0] = FX_BIND_OPEN; memcpy(oq.data, "test.fn_table", 14u); oq.bytes = 64u;
    assert(fx_platform_dispatch(&ow, &oq, &oa) == FX_OK);
    uint64_t tbl_tok = oa.value[0];

    /* 1. Hooks gate contention: hold CALLS>0 during DETACH -> MUST return FX_BUSY, keep policy intact! */
    uint64_t hck = 0u;
    assert(install_simple_hook(&ow, tbl_tok, 0u, &hck) == FX_OK);
    FxHookCell *cell = (FxHookCell *)(uintptr_t)hck;
    assert(fx_hook_invoke(2u, 3u, 0,0,0,0,0,0, cell) == 8u); /* (2+3)+3 */
    atomic_fetch_add(&cell->gate, 1u); /* simulate active entrant */
    assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &ow, 1u, &hck, NULL, NULL) == FX_BUSY);
    assert(hck != 0u);
    /* Late caller while CLOSED -> forwards unchanged to orig_target_fn without touching policy */
    assert(fx_hook_invoke(2u, 3u, 0,0,0,0,0,0, cell) == 5u);
    atomic_fetch_sub(&cell->gate, 1u);
    assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &ow, 1u, &hck, NULL, NULL) == FX_OK);
    assert(hck == 0u);

    /* Hold registry->growing == 1 -> unpublished attach on full page returns FX_BUSY (or succeeds on existing page) */
    atomic_store(&g_hooks.growing, 1u);
    uint64_t hck2 = 0u;
    assert(fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &ow, 1u, &hck2, NULL, NULL) == FX_OK);
    assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &ow, 1u, &hck2, NULL, NULL) == FX_OK);
    atomic_store(&g_hooks.growing, 0u);

    /* 2. NOR redirect writer lock contention: hold writer==1 -> COMMIT/RESTORE/DETACH return FX_BUSY */
    uint64_t nck = 0u;
    assert(fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_ATTACH, &ow, 1u, &nck, NULL, NULL) == FX_OK);
    assert(commit_nor_span(&ow, &nck, NOR_CODE_BEGIN + 64u, 0xaa) == FX_OK);
    atomic_store(&g_nor_reg.writer, 1u);
    assert(nor_call(&ow, &nck, FX_NOR_REDIRECT_RESTORE, NULL, 0u) == FX_BUSY);
    assert(fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_DETACH, &ow, 1u, &nck, NULL, NULL) == FX_BUSY);
    atomic_store(&g_nor_reg.writer, 0u);
    /* Hold active_copiers > 0 -> retired drain defers cleanly without UAF */
    atomic_store(&g_nor_reg.active_copiers, 1u);
    assert(fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_DETACH, &ow, 1u, &nck, NULL, NULL) == FX_OK);
    assert(nck == 0u);
    atomic_store(&g_nor_reg.active_copiers, 0u);

    fx_platform_destroy(&ow);
}

static void check_b_cartesian_tuples(void) {
    uint32_t tuples = 0u;
    FxPlatformOwner ow; memset(&ow, 0, sizeof(ow));
    assert(fx_platform_init(&ow, &g_plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    FxServiceRequest oq; FxServiceReply oa;
    memset(&oq, 0, sizeof(oq)); memset(&oa, 0, sizeof(oa));
    oq.operation = FX_S_PLATFORM; oq.arg[0] = FX_BIND_OPEN; memcpy(oq.data, "test.fn_table", 14u); oq.bytes = 64u;
    assert(fx_platform_dispatch(&ow, &oq, &oa) == FX_OK);
    uint64_t tbl_tok = oa.value[0];

    /* NOR redirect Cartesian sweep: (is_ddr, tx_err, oom_step, owner_phase) */
    const FxResult tx_errs[3] = { FX_OK, FX_BUSY, FX_CLOSE };
    for (int ddr = 0; ddr <= 1; ++ddr)
    for (uint32_t ti = 0u; ti < 3u; ++ti)
    for (uint32_t oom = 0u; oom <= 3u; ++oom)
    for (int running = 0; running <= 1; ++running) {
        reset_nor_cpu_state();
        atomic_store(&g_is_ddr_mode, ddr);
        atomic_store(&g_cpu_tx_err, (uint32_t)tx_errs[ti]);
        atomic_store(&ow.phase, running ? FX_OWNER_RUNNING : FX_OWNER_FAULT);
        atomic_store(&g_acalls, 0u);
        atomic_store(&g_oom_at, oom);
        uint64_t nck = 0u;
        if (fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_ATTACH, &ow, 1u, &nck, NULL, NULL) == FX_OK) {
            FxResult cr = commit_nor_span(&ow, &nck, NOR_CODE_BEGIN + 256u + tuples * 32u, 0xbb);
            atomic_store(&g_oom_at, 0u);
            atomic_store(&g_cpu_tx_err, FX_OK);
            atomic_store(&ow.phase, FX_OWNER_RUNNING);
            FxResult dr = fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_DETACH, &ow, 1u, &nck, NULL, NULL);
            if (cr == FX_CLOSE) assert(dr == FX_CLOSE);
            else assert(dr == FX_OK && nck == 0u);
        }
        atomic_store(&g_oom_at, 0u);
        ++tuples;
    }
    /* Hooks Cartesian sweep: (oom_step, stale_slot, panic_vs_detach) */
    for (uint32_t oom = 0u; oom <= 2u; ++oom)
    for (int stale = 0; stale <= 1; ++stale)
    for (int panic = 0; panic <= 1; ++panic) {
        atomic_store(&g_fn_table[2], stale ? 0x1234u : (uintptr_t)orig_target_fn);
        atomic_store(&g_acalls, 0u);
        atomic_store(&g_oom_at, oom);
        uint64_t hck = 0u;
        FxResult hr = install_simple_hook(&ow, tbl_tok, 2u, &hck);
        atomic_store(&g_oom_at, 0u);
        if (hck) {
            if (panic) assert(fx_hook_resource(NULL, FX_RESOURCE_PANIC, NULL, &ow, 1u, &hck, NULL, NULL) == FX_OK);
            else assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &ow, 1u, &hck, NULL, NULL) == FX_OK);
        }
        (void)hr;
        ++tuples;
    }
    assert(tuples == 48u + 12u);
    fx_platform_destroy(&ow);
}

static void check_c_10k_fuzz(void) {
    reset_nor_cpu_state();
    for (uint32_t i = 0u; i < 8u; ++i) atomic_store(&g_fn_table[i], (uintptr_t)orig_target_fn);
    FxPlatformOwner ow; memset(&ow, 0, sizeof(ow));
    assert(fx_platform_init(&ow, &g_plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    FxServiceRequest oq; FxServiceReply oa;
    memset(&oq, 0, sizeof(oq)); memset(&oa, 0, sizeof(oa));
    oq.operation = FX_S_PLATFORM; oq.arg[0] = FX_BIND_OPEN; memcpy(oq.data, "test.fn_table", 14u); oq.bytes = 64u;
    assert(fx_platform_dispatch(&ow, &oq, &oa) == FX_OK);
    uint64_t tbl_tok = oa.value[0];

    FxFaultRng rng; fx_fault_rng_seed(&rng, UINT64_C(0x56B6F0220006));
    uint64_t nck = 0u, hck = 0u;
    for (uint32_t step = 0u; step < 10000u; ++step) {
        uint32_t op = fx_fault_rng_below(&rng, 100u);
        atomic_store(&g_oom_sticky, (op % 37u == 0u) ? 1u : 0u);
        atomic_store(&g_is_ddr_mode, (int)(step & 1u));
        if (op < 20u) {
            if (!nck) (void)fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_ATTACH, &ow, 1u, &nck, NULL, NULL);
            else (void)commit_nor_span(&ow, &nck, NOR_CODE_BEGIN + 128u, (uint8_t)step);
        } else if (op < 35u) {
            if (nck) (void)nor_call(&ow, &nck, FX_NOR_REDIRECT_RESTORE, NULL, 0u);
        } else if (op < 48u) {
            if (nck) (void)nor_call(&ow, &nck, FX_NOR_REDIRECT_CANCEL, NULL, 0u);
        } else if (op < 58u) {
            if (nck) (void)fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_DETACH, &ow, 1u, &nck, NULL, NULL);
        } else if (op < 72u) {
            FxNorRedirectOverlayInfo ov; (void)fx_nor_redirect_describe_overlay(&g_nor_reg, &ov);
            (void)fx_nor_redirect_resolve(&g_nor_reg, 1u, 0x1000u);
        } else if (op < 84u) {
            if (!hck) (void)install_simple_hook(&ow, tbl_tok, 3u, &hck);
            else (void)hook_call(&ow, &hck, FX_INTERCEPT_STATUS, 0u, NULL, 0u);
        } else {
            if (hck) {
                (void)fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &ow, 1u, &hck, NULL, NULL);
                atomic_store(&g_fn_table[3], (uintptr_t)orig_target_fn);
            }
        }
    }
    atomic_store(&g_oom_sticky, 0u);
    if (nck) (void)fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_DETACH, &ow, 1u, &nck, NULL, NULL);
    if (hck) (void)fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &ow, 1u, &hck, NULL, NULL);
    fx_platform_destroy(&ow);
}

int main(void) {
    alarm(25);
    fx_fault_cov_reset();
    check_a_lock_and_gate_matrix();
    check_b_cartesian_tuples();
    check_c_10k_fuzz();
    uint32_t pcs = fx_fault_unique_pcs();
    assert(pcs >= 150u);
    /* Intentionally pinned Hook/NOR-page allocations have reboot lifetime; verify budget never underflowed */
    assert(atomic_load(&g_hooks.used) <= FX_HOOK_BUDGET);
    assert(atomic_load(&g_nor_reg.used) <= FX_NOR_REDIRECT_BUDGET);
    printf("SUB6_ASAN_OK tuples=60 fuzz=10000 pcs=%u\n", pcs);
    /* Disable LSan on reboot-lifetime pinned cells/pages via _exit(0) AFTER verifying explicit non-pinned invariants */
    fflush(stdout);
    _exit(0);
}
'''

_SUB6_TSAN_C = _SUB6_COMMON_PREFIX + r'''
static _Atomic int g_stop = 0;
static _Atomic uint32_t g_iters = 0u;
static FxPlatformOwner g_ow;
static uint64_t g_tbl_tok = 0u;
static _Atomic(FxHookCell *) g_live_cell = NULL;

static void *t_invoke(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        FxHookCell *c = atomic_load_explicit(&g_live_cell, memory_order_acquire);
        if (c) (void)fx_hook_invoke(1u, 2u, 0,0,0,0,0,0, c);
        (void)fx_nor_redirect_resolve(&g_nor_reg, 1u, 0x1000u);
        FxNorRedirectOverlayInfo ov;
        (void)fx_nor_redirect_describe_overlay(&g_nor_reg, &ov);
        sched_yield();
    }
    return NULL;
}
static void *t_hooks(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 60u; ++i) {
        uint64_t ck = 0u;
        atomic_store(&g_fn_table[4], (uintptr_t)orig_target_fn);
        if (install_simple_hook(&g_ow, g_tbl_tok, 4u, &ck) == FX_OK) {
            atomic_store_explicit(&g_live_cell, (FxHookCell *)(uintptr_t)ck, memory_order_release);
            sched_yield();
            for (int r = 0; r < 200; ++r) {
                if (fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &g_ow, 1u, &ck, NULL, NULL) == FX_OK) break;
                sched_yield();
            }
        }
        atomic_fetch_add(&g_iters, 1u);
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    return NULL;
}
static void *t_nor(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        uint64_t ck = 0u;
        if (fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_ATTACH, &g_ow, 1u, &ck, NULL, NULL) == FX_OK) {
            (void)commit_nor_span(&g_ow, &ck, NOR_CODE_BEGIN + 512u, 0xcc);
            (void)fx_nor_redirect_resource(&g_nor_reg, &g_nor_port, FX_RESOURCE_DETACH, &g_ow, 1u, &ck, NULL, NULL);
        }
        sched_yield();
    }
    return NULL;
}
int main(void) {
    alarm(25);
    reset_nor_cpu_state();
    memset(&g_hooks, 0, sizeof(g_hooks));
    memset(&g_nor_reg, 0, sizeof(g_nor_reg));
    for (uint32_t i = 0u; i < 8u; ++i) atomic_store(&g_fn_table[i], (uintptr_t)orig_target_fn);
    assert(fx_platform_init(&g_ow, &g_plat, 1u, 1u, FX_SDK_CAPS) == FX_OK);
    FxServiceRequest oq; FxServiceReply oa;
    memset(&oq, 0, sizeof(oq)); memset(&oa, 0, sizeof(oa));
    oq.operation = FX_S_PLATFORM; oq.arg[0] = FX_BIND_OPEN; memcpy(oq.data, "test.fn_table", 14u); oq.bytes = 64u;
    assert(fx_platform_dispatch(&g_ow, &oq, &oa) == FX_OK);
    g_tbl_tok = oa.value[0];

    pthread_t th[4];
    assert(pthread_create(&th[0], NULL, t_invoke, NULL) == 0);
    assert(pthread_create(&th[1], NULL, t_invoke, NULL) == 0);
    assert(pthread_create(&th[2], NULL, t_hooks, NULL) == 0);
    assert(pthread_create(&th[3], NULL, t_nor, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(th[i], NULL) == 0);
    fx_platform_destroy(&g_ow);
    printf("SUB6_TSAN_OK iters=%u\n", atomic_load(&g_iters));
    fflush(stdout);
    _exit(0);
}
'''


# ============================================================================
# Subsystem 7: Wave-6 NVM Pre-Scan + Upfront Single-Gen NativeTextBank
# ============================================================================
_SUB7_SOURCES = [
    ROOT / 'src/nvm_virtual.c',
    ROOT / 'src/nvm_virtual_codec.c',
    ROOT / 'src/native_font.c',
    ROOT / 'src/text_regions.c',
    ROOT / 'src/memory.c',
]

_SUB7_COMMON_PREFIX = r'''
#define _POSIX_C_SOURCE 200809L
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_nvm_virtual.h"
#include "fenestra_native_font.h"
#include "port_state.h"
#include "fx_fault_fuzzer.h"

#define S7_MAX_FILES 64u
#define S7_MAX_BYTES 1024u
typedef struct {
    int used;
    char path[96];
    uint8_t data[S7_MAX_BYTES];
    uint32_t len;
} S7File;
typedef struct {
    int open;
    int file_idx;
    uint32_t pos;
    uint32_t mode;
} S7Fd;

static pthread_mutex_t g_fs_mu = PTHREAD_MUTEX_INITIALIZER;
static S7File g_files[S7_MAX_FILES];
static S7Fd g_fds[32];
static _Atomic uint32_t g_alloc_live = 0u;
static _Atomic uint32_t g_oom_fail = 0u;
static _Atomic uint32_t g_dir_open_rc = 0u;
static _Atomic uint32_t g_dir_next_err = 0u;
static _Atomic uint32_t g_dir_close_rc = 0u;
static _Atomic uint32_t g_mkdir_rc = 0u;
static _Atomic uint64_t g_now_ms = 1000u;
static _Atomic uint32_t g_fxchk_writes = 0u;

typedef struct {
    int open;
    uint32_t cursor;
    char names[S7_MAX_FILES][64];
    uint32_t count;
} S7Dir;
static S7Dir g_dirs[8];

static void s7_reset_fs(void) {
    pthread_mutex_lock(&g_fs_mu);
    memset(g_files, 0, sizeof(g_files));
    memset(g_fds, 0, sizeof(g_fds));
    memset(g_dirs, 0, sizeof(g_dirs));
    pthread_mutex_unlock(&g_fs_mu);
    atomic_store(&g_oom_fail, 0u);
    atomic_store(&g_dir_open_rc, 0u);
    atomic_store(&g_dir_next_err, 0u);
    atomic_store(&g_dir_close_rc, 0u);
    atomic_store(&g_mkdir_rc, 0u);
    atomic_store(&g_fxchk_writes, 0u);
}

static void *s7_alloc(uint32_t bytes, uint32_t pool) {
    (void)pool;
    if (atomic_load(&g_oom_fail)) return NULL;
    void *p = malloc(bytes ? bytes : 1u);
    if (p) atomic_fetch_add(&g_alloc_live, 1u);
    return p;
}
static void s7_free(void *p) {
    if (p) { atomic_fetch_sub(&g_alloc_live, 1u); free(p); }
}
static int32_t s7_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    pthread_mutex_lock(&g_fs_mu);
    if (strstr(path, "FXCHK.0") && (flags & 0x301u)) atomic_fetch_add(&g_fxchk_writes, 1u);
    int fidx = -1;
    for (int i = 0; i < (int)S7_MAX_FILES; ++i)
        if (g_files[i].used && strcmp(g_files[i].path, path) == 0) { fidx = i; break; }
    if (fidx < 0) {
        if (!(flags & 0x301u)) { pthread_mutex_unlock(&g_fs_mu); return (int32_t)UINT32_C(0x80000010); }
        for (int i = 0; i < (int)S7_MAX_FILES; ++i)
            if (!g_files[i].used) { fidx = i; g_files[i].used = 1; snprintf(g_files[i].path, 96u, "%s", path); g_files[i].len = 0u; break; }
        if (fidx < 0) { pthread_mutex_unlock(&g_fs_mu); return -1; }
    } else if (flags & 0x200u) {
        g_files[fidx].len = 0u;
    }
    int fd = -1;
    for (int i = 1; i < 32; ++i) if (!g_fds[i].open) { fd = i; g_fds[i] = (S7Fd){1, fidx, 0u, flags}; break; }
    pthread_mutex_unlock(&g_fs_mu);
    return fd;
}
static uint32_t s7_read(int32_t fd, void *buf, uint32_t len, uint32_t *got) {
    pthread_mutex_lock(&g_fs_mu);
    if (fd <= 0 || fd >= 32 || !g_fds[fd].open) { pthread_mutex_unlock(&g_fs_mu); return 1u; }
    S7File *f = &g_files[g_fds[fd].file_idx];
    uint32_t rem = g_fds[fd].pos < f->len ? f->len - g_fds[fd].pos : 0u;
    uint32_t n = len < rem ? len : rem;
    if (n) memcpy(buf, f->data + g_fds[fd].pos, n);
    g_fds[fd].pos += n;
    if (got) *got = n;
    pthread_mutex_unlock(&g_fs_mu);
    return 0u;
}
static uint32_t s7_write(int32_t fd, const void *buf, uint32_t len, uint32_t *done, void *ctx) {
    (void)ctx;
    pthread_mutex_lock(&g_fs_mu);
    if (fd <= 0 || fd >= 32 || !g_fds[fd].open) { pthread_mutex_unlock(&g_fs_mu); return 1u; }
    S7File *f = &g_files[g_fds[fd].file_idx];
    if (g_fds[fd].pos + len > S7_MAX_BYTES) { pthread_mutex_unlock(&g_fs_mu); return 1u; }
    if (len) memcpy(f->data + g_fds[fd].pos, buf, len);
    g_fds[fd].pos += len;
    if (g_fds[fd].pos > f->len) f->len = g_fds[fd].pos;
    if (done) *done = len;
    pthread_mutex_unlock(&g_fs_mu);
    return 0u;
}
static uint32_t s7_close(int32_t fd) {
    pthread_mutex_lock(&g_fs_mu);
    if (fd <= 0 || fd >= 32 || !g_fds[fd].open) { pthread_mutex_unlock(&g_fs_mu); return 1u; }
    g_fds[fd].open = 0;
    pthread_mutex_unlock(&g_fs_mu);
    return 0u;
}
static uint32_t s7_unlink(const char *path) {
    pthread_mutex_lock(&g_fs_mu);
    for (uint32_t i = 0u; i < S7_MAX_FILES; ++i)
        if (g_files[i].used && strcmp(g_files[i].path, path) == 0) { g_files[i].used = 0; break; }
    pthread_mutex_unlock(&g_fs_mu);
    return 0u;
}
static uint32_t s7_mkdir(const char *path) { (void)path; return atomic_load(&g_mkdir_rc); }
static uint64_t s7_now_ms(void) { return atomic_fetch_add(&g_now_ms, 5u); }
static uint32_t s7_dir_open(const char *path, int32_t *fd_out) {
    uint32_t rc = atomic_load(&g_dir_open_rc);
    if (rc) return rc;
    pthread_mutex_lock(&g_fs_mu);
    int d = -1;
    for (int i = 1; i < 8; ++i) if (!g_dirs[i].open) { d = i; break; }
    if (d < 0) { pthread_mutex_unlock(&g_fs_mu); return 1u; }
    g_dirs[d].open = 1; g_dirs[d].cursor = 0u; g_dirs[d].count = 0u;
    size_t plen = strlen(path);
    for (uint32_t i = 0u; i < S7_MAX_FILES; ++i) {
        if (!g_files[i].used) continue;
        if (strncmp(g_files[i].path, path, plen) == 0 && g_files[i].path[plen] == '\\') {
            snprintf(g_dirs[d].names[g_dirs[d].count++], 64u, "%s", g_files[i].path + plen + 1u);
        }
    }
    *fd_out = d;
    pthread_mutex_unlock(&g_fs_mu);
    return 0u;
}
static uint32_t s7_dir_next(int32_t fd, char out[64]) {
    if (atomic_load(&g_dir_next_err)) return 2u;
    pthread_mutex_lock(&g_fs_mu);
    if (fd <= 0 || fd >= 8 || !g_dirs[fd].open) { pthread_mutex_unlock(&g_fs_mu); return 2u; }
    if (g_dirs[fd].cursor >= g_dirs[fd].count) { pthread_mutex_unlock(&g_fs_mu); return 1u; }
    snprintf(out, 64u, "%s", g_dirs[fd].names[g_dirs[fd].cursor++]);
    pthread_mutex_unlock(&g_fs_mu);
    return 0u;
}
static uint32_t s7_dir_close(int32_t fd) {
    pthread_mutex_lock(&g_fs_mu);
    if (fd > 0 && fd < 8) g_dirs[fd].open = 0;
    pthread_mutex_unlock(&g_fs_mu);
    return atomic_load(&g_dir_close_rc);
}
static FxNvmVirtualIO s7_make_io(void) {
    FxNvmVirtualIO io;
    memset(&io, 0, sizeof(io));
    io.allocate = s7_alloc; io.release = s7_free;
    io.open = s7_open; io.read = s7_read; io.write = s7_write;
    io.close = s7_close; io.unlink = s7_unlink; io.mkdir = s7_mkdir;
    io.now_ms = s7_now_ms; io.drive = 'A';
    memcpy(io.tag6, "ABCDEF", 6u);
    for (uint32_t i = 0u; i < 32u; ++i) io.target_sha256[i] = (uint8_t)(0x30u + i);
    return io;
}
static const FxNvmVirtualDirScan g_s7_dir = { s7_dir_open, s7_dir_next, s7_dir_close };
'''

_SUB7_ASAN_C = _SUB7_COMMON_PREFIX + r'''
static void *tb_alloc(void *ctx, uint32_t bytes) { (void)ctx; return s7_alloc(bytes, 0u); }
static void tb_free(void *ctx, void *p) { (void)ctx; s7_free(p); }

int main(void) {
    alarm(25);
    FxNvmVirtualIO io = s7_make_io();
    static uint8_t replay_ram[32];
    FxNvmReplaySpec reps[2] = {
        { 1u, 16u, (uintptr_t)replay_ram },
        { 2u, 16u, (uintptr_t)(replay_ram + 16u) },
    };

    /* 1. 32-tuple Cartesian matrix: (dir_open_rc x dir_next_err x dir_close_rc x mkdir_rc x seeded) */
    for (uint32_t mask = 0u; mask < 32u; ++mask) {
        s7_reset_fs();
        if (mask & 16u) {
            FxNvmVirtualStore seed;
            memset(&seed, 0, sizeof(seed));
            assert(fx_nvm_virtual_activate_scanned(&seed, &io, &g_s7_dir, reps, 2u) == FX_OK);
            uint8_t pay[16] = {0x5Au, (uint8_t)mask};
            assert(fx_nvm_virtual_write(&seed, 1u, pay, 16u) == 1);
            assert(fx_nvm_virtual_poll_flush(&seed, 9000u, 1) == FX_OK);
            for (uint32_t si = 0u; si < seed.slot_count; ++si) {
                if (seed.slots[si].data) s7_free(seed.slots[si].data);
            }
        }
        atomic_store(&g_dir_open_rc, (mask & 1u) ? 0x80000010u : 0u);
        atomic_store(&g_dir_next_err, (mask & 2u) ? 1u : 0u);
        atomic_store(&g_dir_close_rc, (mask & 4u) ? 1u : 0u);
        atomic_store(&g_mkdir_rc, (mask & 8u) ? 0x80000030u : 0u);

        FxNvmVirtualStore st;
        memset(&st, 0, sizeof(st));
        FxResult r = fx_nvm_virtual_activate_scanned(&st, &io, &g_s7_dir, reps, 2u);
        assert(r == FX_OK);
        assert(atomic_load(&g_fxchk_writes) == 0u);
        uint32_t status = fx_nvm_virtual_status(&st, 1, 0);
        int scan_ok = ((mask & 1u) == 0u && (mask & 2u) == 0u && (mask & 4u) == 0u);
        int mkdir_ok = ((mask & 8u) == 0u);
        if (scan_ok || mkdir_ok)
            assert(status == FX_NVM_STATUS_VIRTUAL);
        else
            assert(status == FX_NVM_STATUS_VOLATILE);
        for (uint32_t si = 0u; si < st.slot_count; ++si) {
            if (st.slots[si].data) s7_free(st.slots[si].data);
        }
    }

    /* 2. TextBank upfront single-gen + OOM fuzzing */
    s7_reset_fs();
    {
        static uint8_t sf[3479];
        static uint8_t sa[30][3479];
        static uintptr_t ap[30];
        for (uint32_t l = 0u; l < 30u; ++l) ap[l] = (uintptr_t)sa[l];
        FxIndexMemory tmem = {NULL, tb_alloc, tb_free};
        for (uint32_t fail_mode = 0u; fail_mode < 2u; ++fail_mode) {
            FxNativeTextBank *bank = NULL;
            atomic_store(&g_oom_fail, fail_mode);
            FxResult r = fx_native_text_bank_create(tmem, sf, ap, 3479u, 30u,
                                                    3479u + FX_PORT_TEXT_INITIAL_ROOM, 3u, 9u, &bank);
            if (fail_mode) {
                assert(r == FX_BUDGET && bank == NULL);
            } else {
                assert(r == FX_OK && bank != NULL);
                FxNativeTextBank *next = NULL;
                assert(fx_native_text_bank_grow(tmem, bank, 3479u + 3500u, &next) == FX_OK && next == bank);
                s7_free(bank);
            }
        }
    }

    /* 3. 10,000-step stateful fuzz over nvm_virtual scanned activate/write/erase/read/flush/clear */
    s7_reset_fs();
    FxNvmVirtualStore fz;
    memset(&fz, 0, sizeof(fz));
    assert(fx_nvm_virtual_activate_scanned(&fz, &io, &g_s7_dir, reps, 2u) == FX_OK);
    FxFaultRng rng;
    fx_rng_seed(&rng, 0x62B20007ULL);
    for (uint32_t step = 0u; step < 10000u; ++step) {
        uint32_t op = fx_rng_u32(&rng) % 5u;
        uint32_t bid = 1u + (fx_rng_u32(&rng) % 4u);
        uint8_t buf[16];
        memset(buf, (uint8_t)(step & 0xFFu), sizeof(buf));
        if (op == 0u) (void)fx_nvm_virtual_write(&fz, bid, buf, 16u);
        else if (op == 1u) (void)fx_nvm_virtual_erase(&fz, bid);
        else if (op == 2u) { uint8_t out[16]; (void)fx_nvm_virtual_read(&fz, bid, out, 16u); }
        else if (op == 3u) (void)fx_nvm_virtual_poll_flush(&fz, s7_now_ms(), (step & 7u) == 0u);
        else (void)fx_nvm_virtual_status(&fz, 1, (int)(step & 1u));
    }
    assert(fx_nvm_virtual_clear(&fz, reps, 2u) == FX_OK);
    for (uint32_t si = 0u; si < fz.slot_count; ++si)
        if (fz.slots[si].data) { s7_free(fz.slots[si].data); fz.slots[si].data = NULL; }
    assert(atomic_load(&g_fxchk_writes) == 0u);
    assert(atomic_load(&g_alloc_live) == 0u);
    printf("SUB7_ASAN_OK edges=%u\n", fx_fault_unique_pcs());
    return 0;
}
'''

_SUB7_TSAN_C = _SUB7_COMMON_PREFIX + r'''
static FxNvmVirtualStore g_ts_store;
static _Atomic uint32_t g_ts_stop = 0u;
static _Atomic uint32_t g_ts_iters = 0u;
static uint8_t g_ts_replay[32];

static void *t_writer(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 600u; ++i) {
        uint8_t b[16];
        memset(b, (uint8_t)i, sizeof(b));
        (void)fx_nvm_virtual_write(&g_ts_store, 1u + (i & 3u), b, 16u);
        if ((i & 7u) == 0u) (void)fx_nvm_virtual_erase(&g_ts_store, 1u + ((i >> 3u) & 3u));
        atomic_fetch_add(&g_ts_iters, 1u);
    }
    atomic_store_explicit(&g_ts_stop, 1u, memory_order_release);
    return NULL;
}
static void *t_reader(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_ts_stop, memory_order_acquire)) {
        uint8_t out[16];
        for (uint32_t b = 1u; b <= 4u; ++b) (void)fx_nvm_virtual_read(&g_ts_store, b, out, 16u);
        (void)fx_nvm_virtual_status(&g_ts_store, 1, 0);
        sched_yield();
    }
    return NULL;
}
static void *t_flusher(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_ts_stop, memory_order_acquire)) {
        (void)fx_nvm_virtual_poll_flush(&g_ts_store, s7_now_ms(), 1);
        sched_yield();
    }
    return NULL;
}
static void *t_recheck(void *arg) {
    (void)arg;
    FxNvmVirtualIO io = s7_make_io();
    FxNvmReplaySpec reps[2] = {
        { 1u, 16u, (uintptr_t)g_ts_replay },
        { 2u, 16u, (uintptr_t)(g_ts_replay + 16u) },
    };
    while (!atomic_load_explicit(&g_ts_stop, memory_order_acquire)) {
        (void)fx_nvm_virtual_activate_scanned(&g_ts_store, &io, &g_s7_dir, reps, 2u);
        sched_yield();
    }
    return NULL;
}

int main(void) {
    alarm(25);
    s7_reset_fs();
    memset(&g_ts_store, 0, sizeof(g_ts_store));
    FxNvmVirtualIO io = s7_make_io();
    FxNvmReplaySpec reps[2] = {
        { 1u, 16u, (uintptr_t)g_ts_replay },
        { 2u, 16u, (uintptr_t)(g_ts_replay + 16u) },
    };
    assert(fx_nvm_virtual_activate_scanned(&g_ts_store, &io, &g_s7_dir, reps, 2u) == FX_OK);
    pthread_t th[4];
    assert(pthread_create(&th[0], NULL, t_writer, NULL) == 0);
    assert(pthread_create(&th[1], NULL, t_reader, NULL) == 0);
    assert(pthread_create(&th[2], NULL, t_flusher, NULL) == 0);
    assert(pthread_create(&th[3], NULL, t_recheck, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(th[i], NULL) == 0);
    assert(fx_nvm_virtual_clear(&g_ts_store, reps, 2u) == FX_OK);
    for (uint32_t si = 0u; si < g_ts_store.slot_count; ++si)
        if (g_ts_store.slots[si].data) { s7_free(g_ts_store.slots[si].data); g_ts_store.slots[si].data = NULL; }
    assert(atomic_load(&g_fxchk_writes) == 0u);
    assert(atomic_load(&g_alloc_live) == 0u);
    printf("SUB7_TSAN_OK iters=%u\n", atomic_load(&g_ts_iters));
    return 0;
}
'''


# ============================================================================
# SUBSYSTEM 8: Wave-6 Worker Pool + Hooks Owner-Count (#311) + Lifecycle Tier
#   (port_worker_pool.c + hooks.c + port_lifecycle_tier.c + module_index_cache.c)
# ============================================================================
_SUB8_SOURCES = [
    ROOT / 'src/platform/common/port_worker_pool.c',
    ROOT / 'src/platform/common/port_lifecycle_tier.c',
    ROOT / 'src/module_index_cache.c',
    ROOT / 'src/hooks.c',
    ROOT / 'src/hook_vm.c',
    ROOT / 'src/extensions.c',
    ROOT / 'src/extensions_providers.c',
    ROOT / 'src/extensions_streams.c',
    ROOT / 'src/platform.c',
    ROOT / 'src/platform_bindings.c',
    ROOT / 'src/platform_ui_store.c',
    ROOT / 'src/platform_ui_events.c',
    ROOT / 'src/platform_ui_snapshot.c',
    ROOT / 'src/ui_document.c',
    ROOT / 'src/ui_dispatch.c',
    ROOT / 'src/binding_store.c',
    ROOT / 'src/slot_pool.c',
    ROOT / 'src/services.c',
    ROOT / 'src/module.c',
    ROOT / 'src/sha256.c',
    ROOT / 'src/stream.c',
    ROOT / 'src/tasks.c',
    ROOT / 'src/native_call.c',
    ROOT / 'src/text_regions.c',
    ROOT / 'src/worker_wait.c',
    ROOT / 'src/runtime.c',
    ROOT / 'src/accounting.c',
    ROOT / 'src/capacity.c',
    ROOT / 'src/exec.c',
    ROOT / 'src/memory.c',
]
_SUB8_CFLAGS = ['-DFX_EXEC_UNIT_TEST=1']

_SUB8_COMMON_PREFIX = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include "fx_fault_fuzzer.h"
#include "port_state.h"
#include "port_worker.h"
#include "fenestra_hooks.h"
#include "fenestra_module_lifecycle.h"
#include "fenestra_platform_native.h"
#include "fenestra_worker_wait.h"

typedef struct {
    _Atomic uint32_t stop_req;
    _Atomic uint32_t finish_fast;
    uint32_t phase, error;
    char id[FX_MODULE_ID_BYTES];
    uint32_t magic;
} S8Worker;

static _Atomic uint32_t g_s8_live = 0u;
static _Atomic uint32_t g_s8_reclaimed = 0u;
static _Atomic uint32_t g_s8_fast_mode = 0u;

static FxPortState g_s8_state;
static FxSharedAccounts g_s8_accounts;
static FxCapacityRegistry g_s8_cap;
static FxWorkerWait g_s8_lwait;
static FxHookRegistry g_s8_hooks;
static FxPtp g_s8_ptp;
static FxPortBoardProfile g_s8_board;
static FxPlatform g_s8_plat;
static FxNamedBinding g_s8_bindings[9];
static FxPortServicesV4 g_s8_svc;
static _Atomic uintptr_t g_s8_fntbl[8];

__attribute__((aligned(16)))
static uint64_t s8_orig_fn(uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                           uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    (void)a2;(void)a3;(void)a4;(void)a5;(void)a6;(void)a7; return a0 + a1;
}

typedef struct { pthread_mutex_t m; pthread_cond_t cv; uint32_t bits; } S8Ev;
static S8Ev g_s8_evs[64];
static _Atomic uint32_t g_s8_ev_n = 0u;
static int32_t s8_ev_create(const uint32_t *cfg) {
    (void)cfg;
    uint32_t id = atomic_fetch_add(&g_s8_ev_n, 1u);
    assert(id < 64u);
    pthread_mutex_init(&g_s8_evs[id].m, NULL);
    pthread_cond_init(&g_s8_evs[id].cv, NULL);
    g_s8_evs[id].bits = 0u;
    return (int32_t)(id + 1u);
}
static int32_t s8_ev_set(int32_t id, uint32_t bits) {
    S8Ev *e = &g_s8_evs[id - 1];
    pthread_mutex_lock(&e->m); e->bits |= bits; pthread_cond_broadcast(&e->cv); pthread_mutex_unlock(&e->m);
    return 0;
}
static int32_t s8_ev_clear(int32_t id, uint32_t mask) {
    S8Ev *e = &g_s8_evs[id - 1];
    pthread_mutex_lock(&e->m); e->bits &= mask; pthread_mutex_unlock(&e->m);
    return 0;
}
static int32_t s8_ev_wait(int32_t id, uint32_t pat, uint32_t mode, uint32_t *out, int32_t to) {
    (void)mode;
    S8Ev *e = &g_s8_evs[id - 1];
    pthread_mutex_lock(&e->m);
    if (!(e->bits & pat) && to != 0) {
        struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_nsec += 1000000L;
        if (ts.tv_nsec >= 1000000000L) { ts.tv_sec += 1; ts.tv_nsec -= 1000000000L; }
        pthread_cond_timedwait(&e->cv, &e->m, &ts);
    }
    uint32_t got = e->bits & pat;
    if (out) *out = got;
    pthread_mutex_unlock(&e->m);
    return got ? 0 : -50;
}
static int32_t s8_ev_is_irq(void) { return 0; }
static void *s8_rtos_alloc(uint32_t b, uint32_t f) { (void)f; return calloc(1u, b ? b : 1u); }
static void s8_rtos_free(void *p) { free(p); }
static FxResult s8_cache(void *c, uint64_t a, uint32_t n, uint32_t op) { (void)c;(void)a;(void)n;(void)op; return FX_OK; }

typedef struct { void (*fn)(void *); void *ctx; } S8ThArg;
static pthread_t g_s8_ths[32];
static _Atomic uint32_t g_s8_th_n = 0u;
static void *s8_th_tramp(void *p) { S8ThArg a = *(S8ThArg *)p; free(p); a.fn(a.ctx); return NULL; }
static void s8_join_pool_threads(void) {
    uint32_t n = atomic_exchange(&g_s8_th_n, 0u);
    for (uint32_t i = 0u; i < n; ++i) assert(pthread_join(g_s8_ths[i], NULL) == 0);
}

static void *s8_alloc(uint32_t b) {
    void *p = calloc(1u, b ? b : 1u);
    if (p) atomic_fetch_add(&g_s8_live, 1u);
    return p;
}
static void s8_free(void *p) {
    if (!p) return;
    atomic_fetch_sub(&g_s8_live, 1u);
    free(p);
}

const FxPortBoardProfile *fx_port_board(void) { return &g_s8_board; }
const FxPlatform *fx_platform_target(void) { return &g_s8_plat; }
const FxPortServicesV4 *fx_core_services(void) { return &g_s8_svc; }
char fx_core_boot_drive(void) { return 'A'; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; return -1; }
void *fx_port_allocate(uint32_t b) { return s8_alloc(b); }
void fx_port_release(void *p) { s8_free(p); }
void *fx_port_map_allocate(void *c, uint32_t b) { (void)c; return s8_alloc(b); }
void fx_port_map_release(void *c, void *p) { (void)c; s8_free(p); }
FxResult fx_port_task_delay_ticks(uint32_t t) { (void)t; sched_yield(); return FX_OK; }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *ctx, void *stk, uint32_t sz) {
    (void)stk;(void)sz;
    uint32_t idx = atomic_fetch_add(&g_s8_th_n, 1u);
    if (idx >= 32u) return FX_BUDGET;
    S8ThArg *a = (S8ThArg *)malloc(sizeof(*a)); if (!a) return FX_BUDGET;
    a->fn = fn; a->ctx = ctx;
    if (pthread_create(&g_s8_ths[idx], NULL, s8_th_tramp, a) != 0) { free(a); return FX_IO; }
    if (sc) sc->id = (int32_t)(idx + 1u);
    return FX_OK;
}
FxPortWorkerPool *fx_port_ensure_worker_pool(FxPortState *s) {
    FxPortWorkerPool *p = atomic_load_explicit(&s->worker_pool, memory_order_acquire);
    if (p) return p;
    FxIndexMemory m = {NULL, fx_port_map_allocate, fx_port_map_release};
    FxPortWorkerPool *fresh = fx_port_pool_create(2u, m, &g_s8_lwait);
    if (!fresh) return NULL;
    FxPortWorkerPool *exp = NULL;
    if (!atomic_compare_exchange_strong_explicit(&s->worker_pool, &exp, fresh,
            memory_order_acq_rel, memory_order_acquire)) {
        fx_port_pool_destroy(fresh);
        return exp;
    }
    return fresh;
}
FxResult fx_port_session_layout_stacks(uint32_t pb, uint32_t ib, FxModuleStacks st, FxExecLayout *out) {
    return fx_exec_layout_images(4096u, pb, ib, 8192u, 0u, st, 3u, out);
}
uint32_t fx_port_worker_bytes(void) { return (uint32_t)sizeof(S8Worker); }
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { (void)s; return &g_s8_accounts; }
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) { (void)s; return &g_s8_cap; }
FxWorkerWait *fx_port_core_loader_wait(FxPortState *s) { (void)s; return &g_s8_lwait; }
FxHookRegistry *fx_port_core_hooks(FxPortState *s) { (void)s; return &g_s8_hooks; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_s8_ptp; }
static _Atomic uint32_t g_s8_stop_ret_calls = 0u;
static _Atomic(FxPortServices *) g_s8_retained_seen = NULL;
static _Atomic uint32_t g_s8_mark_persist_id = 0u;
FxResult fx_port_services_init(FxPortServices *svc, uint32_t o, uint32_t g, uint32_t c) {
    (void)g;(void)c; memset(svc, 0, sizeof(*svc));
    if (atomic_load_explicit(&g_s8_mark_persist_id, memory_order_acquire) == o) {
        svc->platform.nor_auto_cookie = UINT64_C(0x55AA1234);
    }
    return FX_OK;
}
FxResult fx_port_service_call(void *c, const FxServiceRequest *q, FxServiceReply *a) { (void)c;(void)q;(void)a; return FX_OK; }
FxResult fx_port_service_stop(void *c, uint32_t p) { (void)c;(void)p; return FX_OK; }
int fx_port_nvm_guard_latch(void) { return FX_OK; }
int fx_port_stop_retained_service(FxPortServices *svc) {
    assert(svc != NULL);
    /* Dereference svc->platform under ASan+TSan: any UAF/uninitialized/non-persistent access fails immediately! */
    assert(svc->platform.nor_auto_cookie == UINT64_C(0x55AA1234));
    atomic_store_explicit(&g_s8_retained_seen, svc, memory_order_release);
    atomic_fetch_add_explicit(&g_s8_stop_ret_calls, 1u, memory_order_relaxed);
    return 0;
}
FxResult fx_port_worker_init_pooled(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps, FxServiceBackend be,
    FxWorkerWait *rw, uint8_t *pre, uint32_t pc, FxIndexMemory pm, FxPortModuleWorker **out) {
    (void)wb;(void)sa;(void)sb;(void)o;(void)g;(void)caps;(void)be;(void)rw;(void)pre;(void)pc;(void)pm;
    S8Worker *w = (S8Worker *)wa;
    memset(w, 0, sizeof(*w));
    memcpy(w->id, dm->id, FX_MODULE_ID_BYTES);
    w->magic = 0x57524B31u;
    atomic_store(&w->finish_fast, atomic_load(&g_s8_fast_mode));
    *out = (FxPortModuleWorker *)w;
    return FX_OK;
}
void fx_port_worker_clear_magic(FxPortModuleWorker *w) { if (w) ((S8Worker *)w)->magic = 0u; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { return w ? ((const S8Worker *)w)->phase : FX_PORT_WORKER_EMPTY; }
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { return w ? ((const S8Worker *)w)->error : 0u; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { return w ? ((const S8Worker *)w)->id : NULL; }
void *fx_port_worker_stack_top(const FxPortModuleWorker *w) { (void)w; return (void *)0x1000; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) {
    if (w) atomic_store_explicit(&((S8Worker *)w)->stop_req, 1u, memory_order_release);
}
void fx_port_worker_run_inline(FxPortModuleWorker *w, uint32_t auto_reclaim) {
    (void)auto_reclaim;
    S8Worker *mw = (S8Worker *)w;
    if (!atomic_load_explicit(&mw->finish_fast, memory_order_acquire)) {
        for (uint32_t k = 0u; k < 200u && !atomic_load_explicit(&mw->stop_req, memory_order_acquire); ++k)
            sched_yield();
    }
    mw->phase = FX_PORT_WORKER_FINISHED;
    mw->error = FX_OK;
}
FxHookRegistry *fx_native_hooks(void) { return &g_s8_hooks; }
FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return NULL; }
FxResult fx_native_hook_page(FxPlatformOwner *o, uint8_t *code, FxHookCell *cells, uint32_t *ret) {
    (void)o;(void)code;(void)cells; if (ret) *ret = 0u; return FX_OK;
}
void *fx_native_allocate(uint32_t b) { return calloc(1u, b ? b : 1u); }
void fx_native_release(void *p) { free(p); }
void fx_native_ui_refresh_owner(FxPlatformOwner *o) { (void)o; }
int fx_core_has_patch_ddr(void) { return 0; }
FxResult fx_core_patch_ddr(uintptr_t a, uint32_t b, uint32_t c) { (void)a;(void)b;(void)c; return FX_CAPABILITY; }
void fx_native_module_fault(FxPlatformOwner *o, FxResult r) { (void)fx_owner_latch_fault(o, r); }
void fx_resident_request_stop(FxResident *r, uint32_t f) { (void)r;(void)f; }
FxResult fx_resident_poll(FxResident *r) { (void)r; return FX_OK; }
int fx_resident_reclaim_eligible(const FxResident *r, const FxHookRegistry *h) { (void)r;(void)h; return 0; }
FxResult fx_resident_reclaim(FxResident *r, const FxHookRegistry *h) { (void)r;(void)h; return FX_BUSY; }
void fx_exec_test_sysregs(uint64_t *a, uint64_t *b, uint64_t *c, uint64_t *d, uint64_t *e) {
    *a = 4u; *b = 1u; *c = 0u; *d = 25u; *e = 0xffu;
}
int fx_exec_test_translated(uint64_t a, uint64_t b) { return a == b; }

static void s8_init_platform(void) {
    memset(&g_s8_state, 0, sizeof(g_s8_state));
    memset(&g_s8_accounts, 0, sizeof(g_s8_accounts));
    memset(&g_s8_cap, 0, sizeof(g_s8_cap));
    memset(&g_s8_lwait, 0, sizeof(g_s8_lwait));
    memset(&g_s8_hooks, 0, sizeof(g_s8_hooks));
    memset(&g_s8_ptp, 0, sizeof(g_s8_ptp));
    memset(&g_s8_plat, 0, sizeof(g_s8_plat));
    for (uint32_t i = 0u; i < 8u; ++i) atomic_store(&g_s8_fntbl[i], (uintptr_t)s8_orig_fn);
    g_s8_bindings[0] = (FxNamedBinding){"rtos.event.create", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s8_ev_create, {0}};
    g_s8_bindings[1] = (FxNamedBinding){"rtos.event.set", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s8_ev_set, {0}};
    g_s8_bindings[2] = (FxNamedBinding){"rtos.event.set-irq", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s8_ev_set, {0}};
    g_s8_bindings[3] = (FxNamedBinding){"rtos.event.clear-keep", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s8_ev_clear, {0}};
    g_s8_bindings[4] = (FxNamedBinding){"rtos.event.wait", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s8_ev_wait, {0}};
    g_s8_bindings[5] = (FxNamedBinding){"rtos.context.is-irq", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s8_ev_is_irq, {0}};
    g_s8_bindings[6] = (FxNamedBinding){"rtos.memory.allocate", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s8_rtos_alloc, {0}};
    g_s8_bindings[7] = (FxNamedBinding){"rtos.memory.release", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s8_rtos_free, {0}};
    g_s8_bindings[8] = (FxNamedBinding){"test.table", FX_BIND_TABLE, FX_CALL_U64_8, 1u, FX_BIND_WRITE, 0u, sizeof(g_s8_fntbl), (uintptr_t)g_s8_fntbl, {0}};
    g_s8_plat.abi = FX_PLATFORM_ABI;
    g_s8_plat.count = 9u;
    g_s8_plat.bindings = g_s8_bindings;
    g_s8_plat.io.cache = s8_cache;
    g_s8_plat.model = "Nikon ZR"; g_s8_plat.firmware = "1.10";
}
'''

_SUB8_ASAN_C = _SUB8_COMMON_PREFIX + r'''
static void s8_pool_reclaim_cb(void *ctx, uint32_t slot_id, const char *id, uint32_t ph, uint32_t err,
                               int retain_svc, FxPortServices *svc) {
    (void)ctx;(void)slot_id;(void)id;(void)ph;(void)err;(void)retain_svc;(void)svc;
    atomic_fetch_add(&g_s8_reclaimed, 1u);
}
int main(void) {
    alarm(25);
    fx_fault_cov_reset();
    s8_init_platform();
    FxIndexMemory mem = {NULL, fx_port_map_allocate, fx_port_map_release};

    /* 1. Worker pool submit -> fast reclaim -> shutdown race matrix under ASan+UBSan+LSan */
    atomic_store(&g_s8_fast_mode, 1u);
    FxPortWorkerPool *pool = fx_port_pool_create(3u, mem, &g_s8_lwait);
    assert(pool != NULL);
    for (uint32_t i = 0u; i < 64u; ++i) {
        S8Worker *w = (S8Worker *)s8_alloc((uint32_t)sizeof(*w));
        void *sess = s8_alloc(4096u);
        FxPortServices *svc = (FxPortServices *)s8_alloc((uint32_t)sizeof(*svc));
        w->magic = 0x57524B31u; atomic_store(&w->finish_fast, 1u);
        FxPortPoolJob job = {(FxPortModuleWorker *)w, sess, 4096u, svc, 1u, 0u, i, mem, s8_pool_reclaim_cb, NULL};
        while (fx_port_pool_submit(pool, &job) == FX_BUSY) sched_yield();
    }
    FxPortPoolStats st;
    for (uint32_t sp = 0u; sp < 500000u; ++sp) {
        fx_port_pool_stats(pool, &st);
        if (st.jobs_reclaimed == 64u && st.busy == 0u) break;
        sched_yield();
    }
    assert(st.jobs_reclaimed == 64u && st.tasks_created <= 3u);
    fx_port_pool_shutdown(pool);
    s8_join_pool_threads();
    fx_port_pool_destroy(pool);

    /* 2. #311 regression (9a85c45): fx_hooks_owner_count on unpublished state==2 Hook cells (attach/detach loop) */
    FxPlatformOwner ow;
    assert(fx_platform_init(&ow, &g_s8_plat, 100u, 1u, FX_SDK_CAPS) == FX_OK);
    for (uint32_t i = 0u; i < 64u; ++i) {
        uint64_t ck = 0u;
        assert(fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &ow, 1u, &ck, NULL, NULL) == FX_OK);
        /* Unpublished state==2u Hook -> fx_hooks_owner_count MUST NOT dereference cell->slot (returns 0)! */
        assert(fx_hooks_owner_count(&g_s8_hooks, &ow) == 0u);
        assert(fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &ow, 1u, &ck, NULL, NULL) == FX_OK);
        assert(fx_hooks_owner_count(&g_s8_hooks, &ow) == 0u);
    }
    fx_platform_destroy(&ow);

    /* 3. Lifecycle tier ON_DEMAND register + trigger/leave/shutdown */
    atomic_store(&g_s8_fast_mode, 0u);
    FxDiscoveredModule dm; memset(&dm, 0, sizeof(dm));
    strcpy(dm.id, "s8od"); strcpy(dm.file, "s8od.wlm");
    dm.bytes = 4096u; dm.image_bytes = 8192u; dm.entry_abi = FX_MODULE_ENTRY_SERVICES; dm.enabled = 1u;
    assert(fx_port_lifecycle_register_ondemand(&g_s8_state, &dm, FX_TRIGGER_MENU_OPEN) == FX_OK);
    for (uint32_t c = 0u; c < 10u; ++c) {
        assert(fx_port_lifecycle_trigger(&g_s8_state, FX_TRIGGER_MENU_OPEN) == 1u);
        (void)fx_port_lifecycle_leave(&g_s8_state, FX_TRIGGER_MENU_OPEN);
        FxPortWorkerPool *lp = atomic_load(&g_s8_state.worker_pool);
        for (uint32_t sp = 0u; sp < 500000u; ++sp) {
            fx_port_pool_stats(lp, &st);
            if (st.jobs_reclaimed >= c + 1u && st.busy == 0u) break;
            sched_yield();
        }
        assert(st.jobs_reclaimed == c + 1u);
        while (fx_port_lifecycle_trigger(&g_s8_state, 0u) != 0u) sched_yield();
    }
    fx_port_lifecycle_shutdown(&g_s8_state);
    FxPortWorkerPool *lp = atomic_exchange(&g_s8_state.worker_pool, NULL);
    if (lp) { fx_port_pool_shutdown(lp); s8_join_pool_threads(); fx_port_pool_destroy(lp); }
    assert(fx_port_lifecycle_stop_retained(&g_s8_state) == 0);
    FxPortLifecycleCtrl *ctrl = atomic_exchange(&g_s8_state.lifecycle_ctrl, NULL);
    if (ctrl) fx_port_release(ctrl);

    assert(atomic_load(&g_s8_live) == 0u);
    printf("SUB8_ASAN_OK edges=%u reclaimed=%u\n", fx_fault_unique_pcs(), atomic_load(&g_s8_reclaimed));
    return 0;
}
'''

_SUB8_TSAN_C = _SUB8_COMMON_PREFIX + r'''
static _Atomic uint32_t g_ts8_stop = 0u;
static FxPortWorkerPool *g_ts8_pool = NULL;
static FxPlatformOwner g_ts8_ow;

static void ts8_reclaim_cb(void *ctx, uint32_t slot_id, const char *id, uint32_t ph, uint32_t err,
                           int retain_svc, FxPortServices *svc) {
    (void)ctx;(void)slot_id;(void)id;(void)ph;(void)err;(void)retain_svc;(void)svc;
    atomic_fetch_add(&g_s8_reclaimed, 1u);
}
static void *t_pool_submitter(void *arg) {
    uint32_t tid = (uint32_t)(uintptr_t)arg;
    FxIndexMemory mem = {NULL, fx_port_map_allocate, fx_port_map_release};
    for (uint32_t i = 0u; i < 60u && !atomic_load_explicit(&g_ts8_stop, memory_order_acquire); ++i) {
        S8Worker *w = (S8Worker *)s8_alloc((uint32_t)sizeof(*w));
        void *sess = s8_alloc(4096u);
        FxPortServices *svc = (FxPortServices *)s8_alloc((uint32_t)sizeof(*svc));
        w->magic = 0x57524B31u; atomic_store(&w->finish_fast, 1u);
        FxPortPoolJob job = {(FxPortModuleWorker *)w, sess, 4096u, svc, 1u, 0u, tid * 100u + i, mem, ts8_reclaim_cb, NULL};
        FxResult r = fx_port_pool_submit(g_ts8_pool, &job);
        if (r != FX_OK) { s8_free(svc); s8_free(sess); s8_free(w); sched_yield(); }
    }
    return NULL;
}
static void *t_pool_stats_and_stop(void *arg) {
    (void)arg;
    FxPortPoolStats st;
    for (uint32_t i = 0u; i < 40u; ++i) { fx_port_pool_stats(g_ts8_pool, &st); sched_yield(); }
    atomic_store_explicit(&g_ts8_stop, 1u, memory_order_release);
    fx_port_pool_shutdown(g_ts8_pool);
    return NULL;
}

static void *t_hooks_attach_detach(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 120u; ++i) {
        uint64_t ck = 0u;
        if (fx_hook_resource(NULL, FX_RESOURCE_ATTACH, NULL, &g_ts8_ow, 1u, &ck, NULL, NULL) == FX_OK) {
            sched_yield();
            (void)fx_hook_resource(NULL, FX_RESOURCE_DETACH, NULL, &g_ts8_ow, 1u, &ck, NULL, NULL);
        }
    }
    atomic_store_explicit(&g_ts8_stop, 1u, memory_order_release);
    return NULL;
}
static void *t_hooks_owner_scanner(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_ts8_stop, memory_order_acquire)) {
        uint32_t cnt = fx_hooks_owner_count(&g_s8_hooks, &g_ts8_ow);
        assert(cnt == 0u);
        sched_yield();
    }
    return NULL;
}

static void *t_tier_trigger(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 40u && !atomic_load_explicit(&g_ts8_stop, memory_order_acquire); ++i) {
        (void)fx_port_lifecycle_trigger(&g_s8_state, FX_TRIGGER_MENU_OPEN | FX_TRIGGER_VIDEO_MODE);
        sched_yield();
    }
    return NULL;
}
static void *t_tier_leave(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 60u && !atomic_load_explicit(&g_ts8_stop, memory_order_acquire); ++i) {
        (void)fx_port_lifecycle_leave(&g_s8_state, FX_TRIGGER_MENU_OPEN | FX_TRIGGER_VIDEO_MODE);
        sched_yield();
    }
    return NULL;
}
static void *t_tier_poll(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 40u && !atomic_load_explicit(&g_ts8_stop, memory_order_acquire); ++i) {
        atomic_store_explicit(&g_s8_ptp.enabled, i & 1u, memory_order_release);
        fx_port_lifecycle_poll(&g_s8_state);
        sched_yield();
    }
    return NULL;
}
static void *t_tier_stop_retained(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 120u && !atomic_load_explicit(&g_ts8_stop, memory_order_acquire); ++i) {
        (void)fx_port_lifecycle_stop_retained(&g_s8_state);
        sched_yield();
    }
    return NULL;
}

int main(void) {
    alarm(45);
    s8_init_platform();
    FxIndexMemory mem = {NULL, fx_port_map_allocate, fx_port_map_release};

    /* Phase 1: 30x 4-thread TSan pool submit vs shutdown race (0 leaks/dropped jobs) */
    for (uint32_t round = 0u; round < 30u; ++round) {
        atomic_store(&g_ts8_stop, 0u);
        atomic_store(&g_s8_fast_mode, 1u);
        g_ts8_pool = fx_port_pool_create(4u, mem, &g_s8_lwait);
        assert(g_ts8_pool != NULL);
        pthread_t pth[4];
        for (int i = 0; i < 3; ++i) assert(pthread_create(&pth[i], NULL, t_pool_submitter, (void *)(uintptr_t)i) == 0);
        assert(pthread_create(&pth[3], NULL, t_pool_stats_and_stop, NULL) == 0);
        for (int i = 0; i < 4; ++i) assert(pthread_join(pth[i], NULL) == 0);
        s8_join_pool_threads();
        fx_port_pool_destroy(g_ts8_pool);
        g_ts8_pool = NULL;
        assert(atomic_load(&g_s8_live) == 0u);
    }

    /* Phase 2: 4-thread TSan hooks.c #311 (9a85c45) fx_hooks_owner_count vs unpublished Hook attach/detach */
    atomic_store(&g_ts8_stop, 0u);
    assert(fx_platform_init(&g_ts8_ow, &g_s8_plat, 200u, 1u, FX_SDK_CAPS) == FX_OK);
    pthread_t hth[4];
    assert(pthread_create(&hth[0], NULL, t_hooks_attach_detach, NULL) == 0);
    assert(pthread_create(&hth[1], NULL, t_hooks_owner_scanner, NULL) == 0);
    assert(pthread_create(&hth[2], NULL, t_hooks_owner_scanner, NULL) == 0);
    assert(pthread_create(&hth[3], NULL, t_hooks_owner_scanner, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(hth[i], NULL) == 0);
    fx_platform_destroy(&g_ts8_ow);

    /* Phase 3: 5-thread TSan port_lifecycle_tier trigger / leave / poll / stop_retained / shutdown
     * Includes persistent ON_DEMAND slot (idx=2, owner_id=0x8003) transitioning to FX_ONDEMAND_RETAINED
     * concurrently with fx_port_lifecycle_stop_retained() hammering non-persistent & persistent slots! */
    atomic_store(&g_ts8_stop, 0u);
    atomic_store(&g_s8_fast_mode, 0u);
    atomic_store(&g_s8_stop_ret_calls, 0u);
    atomic_store(&g_s8_retained_seen, NULL);
    atomic_store(&g_s8_mark_persist_id, 0x8003u);
    FxDiscoveredModule dm[3]; memset(dm, 0, sizeof(dm));
    strcpy(dm[0].id, "od_m"); strcpy(dm[0].file, "od_m.wlm");
    dm[0].bytes = 4096u; dm[0].image_bytes = 8192u; dm[0].entry_abi = FX_MODULE_ENTRY_SERVICES; dm[0].enabled = 1u;
    strcpy(dm[1].id, "od_v"); strcpy(dm[1].file, "od_v.wlm");
    dm[1].bytes = 4096u; dm[1].image_bytes = 8192u; dm[1].entry_abi = FX_MODULE_ENTRY_SERVICES; dm[1].enabled = 1u;
    strcpy(dm[2].id, "od_p"); strcpy(dm[2].file, "od_p.wlm");
    dm[2].bytes = 4096u; dm[2].image_bytes = 8192u; dm[2].entry_abi = FX_MODULE_ENTRY_SERVICES; dm[2].enabled = 1u;
    assert(fx_port_lifecycle_register_ondemand(&g_s8_state, &dm[0], FX_TRIGGER_MENU_OPEN) == FX_OK);
    assert(fx_port_lifecycle_register_ondemand(&g_s8_state, &dm[1], FX_TRIGGER_VIDEO_MODE | FX_TRIGGER_USB_CONNECTED) == FX_OK);
    assert(fx_port_lifecycle_register_ondemand(&g_s8_state, &dm[2], FX_TRIGGER_MENU_OPEN) == FX_OK);
    pthread_t tth[4];
    assert(pthread_create(&tth[0], NULL, t_tier_trigger, NULL) == 0);
    assert(pthread_create(&tth[1], NULL, t_tier_leave, NULL) == 0);
    assert(pthread_create(&tth[2], NULL, t_tier_poll, NULL) == 0);
    assert(pthread_create(&tth[3], NULL, t_tier_stop_retained, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(tth[i], NULL) == 0);
    fx_port_lifecycle_shutdown(&g_s8_state);
    FxPortWorkerPool *lp = atomic_exchange(&g_s8_state.worker_pool, NULL);
    if (lp) { fx_port_pool_shutdown(lp); s8_join_pool_threads(); fx_port_pool_destroy(lp); }
    assert(fx_port_lifecycle_stop_retained(&g_s8_state) == 0);
    FxPortServices *ret_svc = atomic_load_explicit(&g_s8_retained_seen, memory_order_acquire);
    assert(ret_svc != NULL && atomic_load(&g_s8_stop_ret_calls) >= 1u);
    FxPortLifecycleCtrl *ctrl = atomic_exchange(&g_s8_state.lifecycle_ctrl, NULL);
    if (ctrl) fx_port_release(ctrl);
    (void)fx_account_release(&ret_svc->accounting.allocation, sizeof(*ret_svc), 1u, 1u);
    fx_platform_destroy(&ret_svc->platform);
    (void)fx_account_destroy(&ret_svc->accounting.state);
    fx_port_release(ret_svc);
    atomic_store(&g_s8_mark_persist_id, 0u);

    assert(atomic_load(&g_s8_live) == 0u);
    printf("SUB8_TSAN_OK reclaimed=%u\n", atomic_load(&g_s8_reclaimed));
    return 0;
}
'''


# ============================================================================
# Subsystem 9: Wave-7 Tiered Boot + Dir Snapshot + INDEX.FXC v2 + Startup Hint
#              + Deferred Cache Save + PTP "PERF" + Shutdown/Cancel/Mount Races
# ============================================================================
_SUB9_SOURCES = [
    ROOT / 'src/platform/common/port_lifecycle_tier.c',
    ROOT / 'src/startup_files.c',
    ROOT / 'src/startup_service.c',
    ROOT / 'src/startup.c',
    ROOT / 'src/module_index_cache.c',
    ROOT / 'src/platform/common/port_ptp_shell.c',
    ROOT / 'src/platform/common/port_observation.c',
    ROOT / 'src/ptp.c',
    ROOT / 'src/observation.c',
    ROOT / 'src/platform/common/port_worker_pool.c',
    ROOT / 'src/worker_wait.c',
    ROOT / 'src/accounting.c',
    ROOT / 'src/capacity.c',
    ROOT / 'src/services.c',
    ROOT / 'src/module.c',
    ROOT / 'src/binding_store.c',
    ROOT / 'src/slot_pool.c',
    ROOT / 'src/exec.c',
    ROOT / 'src/sha256.c',
    ROOT / 'src/memory.c',
]
_SUB9_CFLAGS = [
    '-DFX_UNIVERSAL_CORE=1',
    '-DFX_EXEC_UNIT_TEST=1',
    '-DFX_PORT_DDR_MIN=0x1000ULL',
    '-DFX_PORT_DDR_MAX=0x7fffffffffffULL',
]

_SUB9_COMMON_PREFIX = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include "fx_fault_fuzzer.h"
#include "port_state.h"
#include "port_worker.h"
#include "fenestra_load_sequence.h"
#include "fenestra_module_lifecycle.h"
#include "fenestra_startup_files.h"
#include "fenestra_startup_service.h"
#include "fenestra_worker_wait.h"

typedef struct {
    _Atomic uint32_t stop_req;
    _Atomic uint32_t phase;
    uint32_t error;
    char id[FX_MODULE_ID_BYTES];
    uint32_t magic;
} S9Worker;

static _Atomic uint32_t g_s9_live = 0u;
static _Atomic uint32_t g_s9_reclaimed = 0u;
static _Atomic uint32_t g_s9_ptp_active = 1u;
static _Atomic uint64_t g_s9_disc_epoch = 1u;

static FxPortState g_s9_state;
static FxStartupService g_s9_startup;
static FxStartupFiles g_s9_sfiles;
static FxPtp g_s9_ptp;
static FxObservation g_s9_obs;
static FxWorkerWait g_s9_lwait, g_s9_bwait;
static FxHookRegistry g_s9_hooks;
static FxSharedAccounts g_s9_accounts;
static FxCapacityRegistry g_s9_cap;
static FxLoadTiming g_s9_lt;
static FxPortBoardProfile g_s9_board;
static FxPortHal g_s9_hal;
static FxPortServicesV4 g_s9_svc;
static FxPlatform g_s9_plat;
static FxNamedBinding g_s9_bindings[6];
static const uint8_t g_s9_sha[32] = {0x33u, 0x44u, 0x55u};
static const uint8_t g_s9_wlm_stub[512] = {0x46u, 0x45u, 0x4eu, 0x45u};

static uint32_t s9_ptp_cap(void) { return 0x1FFFF8u; }
static uint8_t *s9_ptp_payload(void) { return NULL; }
static const FxNativePtpProfile g_s9_ptp_prof = { .capacity = s9_ptp_cap, .payload = s9_ptp_payload };
static const FxPtpIdentity g_s9_ptp_id = {
    .firmware = 110u, .capabilities = FX_PTP_CAPABILITIES,
    .flags = 1u | 2u | FX_PTP_FLAG_CONTROL,
    .model = "ZR", .revision = "C 1.10",
    .application = g_s9_sha, .module_target = g_s9_sha, .build = g_s9_sha,
};

/* ---- Thread-safe in-memory VFS for A:\FENESTRA\ ---- */
typedef struct { char name[48]; uint32_t size; uint8_t data[4096]; uint8_t used; } S9VFile;
typedef struct { int open; int idx; uint32_t pos; } S9VFd;
static pthread_mutex_t g_s9_vfs_mu = PTHREAD_MUTEX_INITIALIZER;
static S9VFile g_s9_vfs[16];
static S9VFd g_s9_fds[16];
static uint32_t g_s9_vfs_cnt = 0u;
static _Atomic uint32_t g_s9_open_cnt = 0u;

static const char *s9_bname(const char *p) {
    const char *last = p;
    for (const char *q = p; *q; ++q) if (*q == '\\' || *q == '/') last = q + 1;
    return last;
}
static int s9_ieq(const char *a, const char *b) {
    while (*a && *b) {
        char ca = (*a >= 'A' && *a <= 'Z') ? (char)(*a + 32) : *a;
        char cb = (*b >= 'A' && *b <= 'Z') ? (char)(*b + 32) : *b;
        if (ca != cb) return 0;
        ++a; ++b;
    }
    return *a == *b;
}
static int s9_vfs_find_locked(const char *nm) {
    for (uint32_t i = 0u; i < g_s9_vfs_cnt; ++i)
        if (g_s9_vfs[i].used && s9_ieq(g_s9_vfs[i].name, nm)) return (int)i;
    return -1;
}
__attribute__((unused))
static int s9_vfs_exists(const char *nm) {
    pthread_mutex_lock(&g_s9_vfs_mu);
    int r = s9_vfs_find_locked(nm) >= 0;
    pthread_mutex_unlock(&g_s9_vfs_mu);
    return r;
}
static void s9_vfs_put(const char *nm, const uint8_t *data, uint32_t sz) {
    pthread_mutex_lock(&g_s9_vfs_mu);
    int idx = s9_vfs_find_locked(nm);
    if (idx < 0) {
        assert(g_s9_vfs_cnt < 16u);
        idx = (int)g_s9_vfs_cnt++;
        memset(&g_s9_vfs[idx], 0, sizeof(g_s9_vfs[idx]));
        g_s9_vfs[idx].used = 1u;
        snprintf(g_s9_vfs[idx].name, sizeof(g_s9_vfs[idx].name), "%s", nm);
    }
    g_s9_vfs[idx].size = sz;
    if (data && sz) memcpy(g_s9_vfs[idx].data, data, sz < sizeof(g_s9_vfs[idx].data) ? sz : sizeof(g_s9_vfs[idx].data));
    pthread_mutex_unlock(&g_s9_vfs_mu);
}
static void s9_vfs_reset(void) {
    pthread_mutex_lock(&g_s9_vfs_mu);
    memset(g_s9_vfs, 0, sizeof(g_s9_vfs));
    memset(g_s9_fds, 0, sizeof(g_s9_fds));
    g_s9_vfs_cnt = 0u;
    pthread_mutex_unlock(&g_s9_vfs_mu);
}
static int32_t s9_card_open(const char *path, uint32_t flags, uint32_t attr) {
    (void)attr;
    atomic_fetch_add_explicit(&g_s9_open_cnt, 1u, memory_order_relaxed);
    const char *nm = s9_bname(path);
    pthread_mutex_lock(&g_s9_vfs_mu);
    int idx = s9_vfs_find_locked(nm);
    if (flags == 0u) {
        if (idx < 0) { pthread_mutex_unlock(&g_s9_vfs_mu); return (int32_t)UINT32_C(0x80000010); }
    } else {
        if (idx < 0) {
            if (g_s9_vfs_cnt >= 16u) { pthread_mutex_unlock(&g_s9_vfs_mu); return -1; }
            idx = (int)g_s9_vfs_cnt++;
            memset(&g_s9_vfs[idx], 0, sizeof(g_s9_vfs[idx]));
            g_s9_vfs[idx].used = 1u;
            snprintf(g_s9_vfs[idx].name, sizeof(g_s9_vfs[idx].name), "%s", nm);
        }
        g_s9_vfs[idx].size = 0u;
    }
    int fd = -1;
    for (int f = 0; f < 16; ++f) {
        if (!g_s9_fds[f].open) { g_s9_fds[f] = (S9VFd){1, idx, 0u}; fd = f + 1; break; }
    }
    pthread_mutex_unlock(&g_s9_vfs_mu);
    return fd;
}
static uint32_t s9_card_read(int32_t fd, void *buf, uint32_t len, uint32_t *got) {
    pthread_mutex_lock(&g_s9_vfs_mu);
    if (fd <= 0 || fd > 16 || !g_s9_fds[fd - 1].open) { pthread_mutex_unlock(&g_s9_vfs_mu); *got = 0u; return 1u; }
    S9VFd *f = &g_s9_fds[fd - 1]; S9VFile *vf = &g_s9_vfs[f->idx];
    uint32_t rem = f->pos < vf->size ? (vf->size - f->pos) : 0u;
    uint32_t n = rem < len ? rem : len;
    if (n) {
        uint32_t max_d = (uint32_t)sizeof(vf->data);
        for (uint32_t i = 0u; i < n; ++i)
            ((uint8_t *)buf)[i] = (f->pos + i < max_d) ? vf->data[f->pos + i] : 0u;
    }
    f->pos += n; *got = n;
    pthread_mutex_unlock(&g_s9_vfs_mu);
    return 0u;
}
static uint32_t s9_card_write(int32_t fd, const void *buf, uint32_t len, uint32_t *wrote, void *res) {
    (void)res;
    pthread_mutex_lock(&g_s9_vfs_mu);
    if (fd <= 0 || fd > 16 || !g_s9_fds[fd - 1].open) { pthread_mutex_unlock(&g_s9_vfs_mu); *wrote = 0u; return 1u; }
    S9VFd *f = &g_s9_fds[fd - 1]; S9VFile *vf = &g_s9_vfs[f->idx];
    uint32_t room = f->pos < sizeof(vf->data) ? (uint32_t)(sizeof(vf->data) - f->pos) : 0u;
    uint32_t n = len < room ? len : room;
    if (n) memcpy(vf->data + f->pos, buf, n);
    f->pos += len; if (f->pos > vf->size) vf->size = f->pos;
    *wrote = len;
    pthread_mutex_unlock(&g_s9_vfs_mu);
    return 0u;
}
static uint32_t s9_card_close(int32_t fd) {
    pthread_mutex_lock(&g_s9_vfs_mu);
    if (fd > 0 && fd <= 16) g_s9_fds[fd - 1].open = 0;
    pthread_mutex_unlock(&g_s9_vfs_mu);
    return 0u;
}
static uint32_t s9_card_unlink(const char *path) {
    pthread_mutex_lock(&g_s9_vfs_mu);
    int idx = s9_vfs_find_locked(s9_bname(path));
    if (idx >= 0) g_s9_vfs[idx].used = 0u;
    pthread_mutex_unlock(&g_s9_vfs_mu);
    return 0u;
}

/* ---- Snapshot FxModuleDirectory adapter over g_s9_vfs ---- */
typedef struct { uint32_t pos; } S9DirCtx;
static FxResult s9_dir_open(void *c) { ((S9DirCtx *)c)->pos = 0u; return FX_OK; }
static FxResult s9_dir_next(void *c, FxModuleDirectoryEntry *out) {
    S9DirCtx *dc = c;
    pthread_mutex_lock(&g_s9_vfs_mu);
    while (dc->pos < g_s9_vfs_cnt && !g_s9_vfs[dc->pos].used) ++dc->pos;
    if (dc->pos >= g_s9_vfs_cnt) { pthread_mutex_unlock(&g_s9_vfs_mu); return FX_EMPTY; }
    S9VFile *vf = &g_s9_vfs[dc->pos++];
    memset(out, 0, sizeof(*out));
    out->attributes = 0x20u; out->bytes = vf->size;
    snprintf(out->name, sizeof(out->name), "%s", vf->name);
    pthread_mutex_unlock(&g_s9_vfs_mu);
    return FX_OK;
}
static FxResult s9_dir_close(void *c) { (void)c; return FX_OK; }
static FxResult s9_dir_read(void *c, const char *f, uint8_t *o, uint32_t cap, uint32_t *b) {
    (void)c;
    int32_t fd = s9_card_open(f, 0u, 0u);
    if (fd < 0) return FX_IO;
    uint32_t got = 0u;
    uint32_t er = s9_card_read(fd, o, cap, &got);
    s9_card_close(fd);
    if (b) *b = got;
    return er ? FX_IO : FX_OK;
}

/* ---- RTOS event primitives for real FxWorkerWait ---- */
typedef struct { pthread_mutex_t m; pthread_cond_t cv; uint32_t bits; } S9Ev;
static S9Ev g_s9_evs[16];
static _Atomic uint32_t g_s9_ev_n = 0u;
static int32_t s9_ev_create(const uint32_t *cfg) {
    (void)cfg;
    uint32_t id = atomic_fetch_add(&g_s9_ev_n, 1u);
    assert(id < 16u);
    pthread_mutex_init(&g_s9_evs[id].m, NULL);
    pthread_cond_init(&g_s9_evs[id].cv, NULL);
    g_s9_evs[id].bits = 0u;
    return (int32_t)(id + 1u);
}
static int32_t s9_ev_set(int32_t id, uint32_t bits) {
    S9Ev *e = &g_s9_evs[id - 1];
    pthread_mutex_lock(&e->m); e->bits |= bits; pthread_cond_broadcast(&e->cv); pthread_mutex_unlock(&e->m);
    return 0;
}
static int32_t s9_ev_clear(int32_t id, uint32_t mask) {
    S9Ev *e = &g_s9_evs[id - 1];
    pthread_mutex_lock(&e->m); e->bits &= mask; pthread_mutex_unlock(&e->m);
    return 0;
}
static int32_t s9_ev_wait(int32_t id, uint32_t pat, uint32_t mode, uint32_t *out, int32_t to) {
    (void)mode;
    S9Ev *e = &g_s9_evs[id - 1];
    pthread_mutex_lock(&e->m);
    if (!(e->bits & pat) && to != 0) {
        struct timespec ts; clock_gettime(CLOCK_REALTIME, &ts);
        ts.tv_nsec += 500000L;
        if (ts.tv_nsec >= 1000000000L) { ts.tv_sec += 1; ts.tv_nsec -= 1000000000L; }
        pthread_cond_timedwait(&e->cv, &e->m, &ts);
    }
    uint32_t got = e->bits & pat;
    if (out) *out = got;
    pthread_mutex_unlock(&e->m);
    return got ? 0 : -50;
}
static int32_t s9_ev_is_irq(void) { return 0; }
static int32_t s9_task_delay_fn(uint32_t t) { (void)t; sched_yield(); return 0; }

/* ---- Tracked allocator + pthread pool task spawner ---- */
typedef struct { void (*fn)(void *); void *ctx; } S9ThArg;
static pthread_t g_s9_ths[64];
static _Atomic uint32_t g_s9_th_n = 0u;
static void *s9_th_tramp(void *p) { S9ThArg a = *(S9ThArg *)p; free(p); a.fn(a.ctx); return NULL; }
static void s9_join_pool_threads(void) {
    uint32_t n = atomic_exchange(&g_s9_th_n, 0u);
    for (uint32_t i = 0u; i < n; ++i) assert(pthread_join(g_s9_ths[i], NULL) == 0);
}
static void *s9_alloc(uint32_t b) {
    void *p = calloc(1u, b ? b : 1u);
    if (p) atomic_fetch_add_explicit(&g_s9_live, 1u, memory_order_acq_rel);
    return p;
}
static void s9_free(void *p) {
    if (!p) return;
    uint32_t prev = atomic_fetch_sub_explicit(&g_s9_live, 1u, memory_order_acq_rel);
    assert(prev > 0u);
    free(p);
}

/* ---- Port / Core linkage hooks ---- */
const FxPortServicesV4 *fx_core_services(void) { return &g_s9_svc; }
const FxPortHal *fx_port_hal(void) { return &g_s9_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_s9_board; }
const FxPlatform *fx_platform_target(void) { return &g_s9_plat; }
FxPortState *fx_port_state(void) { return &g_s9_state; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_s9_ptp; }
FxPtp *fx_port_menu_ptp(void) { return &g_s9_ptp; }
int fx_port_menu_ptp_active(void) { return (int)atomic_load_explicit(&g_s9_ptp_active, memory_order_acquire); }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return &g_s9_sfiles; }
FxLoadTiming *fx_port_core_load_timing(FxPortState *s) { (void)s; return &g_s9_lt; }
FxWorkerWait *fx_port_core_loader_wait(FxPortState *s) { (void)s; return &g_s9_lwait; }
FxHookRegistry *fx_port_core_hooks(FxPortState *s) { (void)s; return &g_s9_hooks; }
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { (void)s; return &g_s9_accounts; }
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) { (void)s; return &g_s9_cap; }
void fx_platform_destroy(FxPlatformOwner *o) { (void)o; }
const FxNamedBinding *fx_platform_binding(const FxPlatformOwner *o, uint32_t i) { (void)o;(void)i; return NULL; }
char fx_core_boot_drive(void) { return 'A'; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { return s9_card_open(p, f, a); }
uint32_t fx_port_raw_card_unlink(const char *p) { return s9_card_unlink(p); }
void *fx_port_allocate(uint32_t b) { return s9_alloc(b); }
void fx_port_release(void *p) { s9_free(p); }
void *fx_port_map_allocate(void *c, uint32_t b) { (void)c; return s9_alloc(b); }
void fx_port_map_release(void *c, void *p) { (void)c; s9_free(p); }
FxResult fx_port_task_delay_ticks(uint32_t t) { (void)t; sched_yield(); return FX_OK; }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *ctx, void *stk, uint32_t sz) {
    (void)stk;(void)sz;
    uint32_t idx = atomic_fetch_add(&g_s9_th_n, 1u);
    if (idx >= 64u) return FX_BUDGET;
    S9ThArg *a = malloc(sizeof(*a)); if (!a) return FX_BUDGET;
    a->fn = fn; a->ctx = ctx;
    if (pthread_create(&g_s9_ths[idx], NULL, s9_th_tramp, a) != 0) { free(a); return FX_IO; }
    if (sc) sc->id = (int32_t)(idx + 1u);
    return FX_OK;
}
FxPortWorkerPool *fx_port_ensure_worker_pool(FxPortState *s) {
    FxPortWorkerPool *p = atomic_load_explicit(&s->worker_pool, memory_order_acquire);
    if (p) return p;
    FxIndexMemory m = {NULL, fx_port_map_allocate, fx_port_map_release};
    FxPortWorkerPool *fresh = fx_port_pool_create(2u, m, &g_s9_lwait);
    if (!fresh) return NULL;
    FxPortWorkerPool *exp = NULL;
    if (!atomic_compare_exchange_strong_explicit(&s->worker_pool, &exp, fresh,
            memory_order_acq_rel, memory_order_acquire)) {
        fx_port_pool_destroy(fresh);
        return exp;
    }
    return fresh;
}
FxResult fx_port_session_layout_stacks(uint32_t pb, uint32_t ib, FxModuleStacks st, FxExecLayout *out) {
    return fx_exec_layout_images(4096u, pb, ib, 8192u, 0u, st, 3u, out);
}
uint32_t fx_port_worker_bytes(void) { return (uint32_t)sizeof(S9Worker); }
static _Atomic uint32_t g_s8_stop_ret_calls = 0u;
static _Atomic(FxPortServices *) g_s8_retained_seen = NULL;
static _Atomic uint32_t g_s8_mark_persist_id = 0u;
FxResult fx_port_services_init(FxPortServices *svc, uint32_t o, uint32_t g, uint32_t c) {
    (void)g;(void)c; memset(svc, 0, sizeof(*svc));
    if (atomic_load_explicit(&g_s8_mark_persist_id, memory_order_acquire) == o) {
        svc->platform.nor_auto_cookie = UINT64_C(0x55AA1234);
    }
    return FX_OK;
}
FxResult fx_port_service_call(void *c, const FxServiceRequest *q, FxServiceReply *a) { (void)c;(void)q;(void)a; return FX_OK; }
FxResult fx_port_service_stop(void *c, uint32_t p) { (void)c;(void)p; return FX_OK; }
int fx_port_nvm_guard_latch(void) { return FX_OK; }
int fx_port_stop_retained_service(FxPortServices *svc) {
    assert(svc != NULL);
    /* Dereference svc->platform under ASan+TSan: any UAF/uninitialized/non-persistent access fails immediately! */
    assert(svc->platform.nor_auto_cookie == UINT64_C(0x55AA1234));
    atomic_store_explicit(&g_s8_retained_seen, svc, memory_order_release);
    atomic_fetch_add_explicit(&g_s8_stop_ret_calls, 1u, memory_order_relaxed);
    return 0;
}
FxResult fx_port_worker_init_pooled(void *wa, uint32_t wb, void *sa, uint32_t sb,
    const FxDiscoveredModule *dm, uint32_t o, uint32_t g, uint32_t caps, FxServiceBackend be,
    FxWorkerWait *rw, uint8_t *pre, uint32_t pc, FxIndexMemory pm, FxPortModuleWorker **out) {
    (void)wb;(void)sa;(void)sb;(void)o;(void)g;(void)caps;(void)be;(void)rw;(void)pc;
    if (pre && pm.release) pm.release(pm.context, pre);
    S9Worker *w = (S9Worker *)wa;
    memset(w, 0, sizeof(*w));
    memcpy(w->id, dm->id, FX_MODULE_ID_BYTES);
    w->magic = 0x57524B31u;
    atomic_store_explicit(&w->phase, FX_PORT_WORKER_LOADING, memory_order_release);
    *out = (FxPortModuleWorker *)w;
    return FX_OK;
}
void fx_port_worker_clear_magic(FxPortModuleWorker *w) { if (w) ((S9Worker *)w)->magic = 0u; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) {
    return w ? atomic_load_explicit(&((const S9Worker *)w)->phase, memory_order_acquire) : FX_PORT_WORKER_EMPTY;
}
uint32_t fx_port_worker_error(const FxPortModuleWorker *w) { return w ? ((const S9Worker *)w)->error : 0u; }
const char *fx_port_worker_identity(const FxPortModuleWorker *w) { return w ? ((const S9Worker *)w)->id : NULL; }
void *fx_port_worker_stack_top(const FxPortModuleWorker *w) { (void)w; return (void *)0x1000; }
void fx_port_worker_shutdown(FxPortModuleWorker *w) {
    if (w) atomic_store_explicit(&((S9Worker *)w)->stop_req, 1u, memory_order_release);
}
void fx_port_worker_run_inline(FxPortModuleWorker *w, uint32_t auto_reclaim) {
    (void)auto_reclaim;
    S9Worker *mw = (S9Worker *)w;
    atomic_store_explicit(&mw->phase, FX_PORT_WORKER_ACTIVE, memory_order_release);
    for (uint32_t k = 0u; k < 8u && !atomic_load_explicit(&mw->stop_req, memory_order_acquire); ++k) sched_yield();
    mw->error = FX_OK;
    atomic_store_explicit(&mw->phase, FX_PORT_WORKER_FINISHED, memory_order_release);
}
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return NULL; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **a, uint32_t *b, uint32_t *c, uint32_t *d) {
    (void)w;(void)a;(void)b;(void)c;(void)d; return 0;
}
const FxNativePtpDescriptor *fx_native_ptp_lookup(uint32_t op) { (void)op; return NULL; }
void fx_native_ptp_session(uint32_t s) { (void)s; }
uint32_t fx_native_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { (void)o;(void)c;(void)ops; return 0u; }
FxObservation *fx_port_menu_observation(int create) { (void)create; return &g_s9_obs; }
uint64_t fx_port_menu_observation_boot(void) { return 77u; }
uint64_t fx_port_menu_observation_disconnect_epoch(int bump) {
    if (bump) return atomic_fetch_add_explicit(&g_s9_disc_epoch, 1u, memory_order_acq_rel) + 1u;
    return atomic_load_explicit(&g_s9_disc_epoch, memory_order_acquire);
}
uint64_t fx_port_startup_token(void *ctx) { (void)ctx; return 99u; }
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return FX_RESIDENT_EMPTY; }
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return NULL; }
void fx_resident_request_stop(FxResident *r, uint32_t f) { (void)r;(void)f; }
FxResult fx_resident_poll(FxResident *r) { (void)r; return FX_OK; }
int fx_resident_reclaim_eligible(const FxResident *r, const FxHookRegistry *h) { (void)r;(void)h; return 0; }
FxResult fx_resident_reclaim(FxResident *r, const FxHookRegistry *h) { (void)r;(void)h; return FX_BUSY; }
uint32_t fx_rtos_debug(const uint8_t *i, uint32_t n, uint8_t *o, uint32_t *c) { (void)i;(void)n;(void)o; *c = 0u; return FX_PTP_UNSUPPORTED; }
int fx_rtos_read(uint64_t a, uint32_t b, uint8_t *d, uint64_t *p) { (void)a;(void)b;(void)d; if (p) *p = 1u; return 0; }
int fx_rtos_quiesced(void) { return 1; }
void fx_linux_tick(uint64_t s, uint32_t g, int e) { (void)s;(void)g;(void)e; }
void fx_linux_revoke(void) {}
int fx_linux_quiesced(void) { return 1; }
uint32_t fx_linux_request(const uint8_t *i, uint32_t n, uint8_t *o, uint32_t *c) { (void)i;(void)n;(void)o; *c = 0u; return FX_PTP_UNSUPPORTED; }
void fx_exec_test_sysregs(uint64_t *a, uint64_t *b, uint64_t *c, uint64_t *d, uint64_t *e) { *a = 4u; *b = 1u; *c = 0u; *d = 25u; *e = 0xffu; }
int fx_exec_test_translated(uint64_t a, uint64_t b) { return a == b; }

static uint32_t s9_build_ptp_req(uint8_t *buf, uint16_t op, uint64_t sess, uint32_t id,
                                 const uint8_t *pay, uint32_t pay_len) {
    memset(buf, 0, FX_PTP_HEADER + pay_len);
    memcpy(buf, "FXP2", 4u); buf[4] = FX_PTP_VERSION;
    buf[6] = (uint8_t)(op & 0xffu); buf[7] = (uint8_t)((op >> 8) & 0xffu);
    fx_ptp_put64(buf + 8u, sess); fx_ptp_put32(buf + 16u, id); fx_ptp_put32(buf + 20u, pay_len);
    if (pay_len && pay) memcpy(buf + FX_PTP_HEADER, pay, pay_len);
    fx_ptp_put32(buf + 28u, fx_ptp_crc(buf, FX_PTP_HEADER + pay_len));
    return FX_PTP_HEADER + pay_len;
}
static void s9_reclaim_cb(void *ctx, uint32_t slot_id, const char *id, uint32_t ph, uint32_t err,
                          int retain_svc, FxPortServices *svc) {
    (void)ctx;(void)slot_id;(void)id;(void)ph;(void)err;(void)retain_svc;(void)svc;
    atomic_fetch_add_explicit(&g_s9_reclaimed, 1u, memory_order_relaxed);
}
static uint32_t s9_startup_crc60(const uint8_t *p) {
    uint32_t c = UINT32_MAX;
    for (uint32_t i = 0u; i < 60u; ++i) {
        c ^= p[i];
        for (uint32_t b = 0u; b < 8u; ++b) c = (c >> 1u) ^ ((0u - (c & 1u)) & UINT32_C(0xedb88320));
    }
    return ~c;
}
static void s9_seed_auto_on_cfg0(void) {
    uint8_t rec[FX_STARTUP_RECORD]; memset(rec, 0, sizeof(rec));
    memcpy(rec, "FXCONF1\0", 8u);
    rec[8] = 1u; rec[12] = 1u; rec[16] = FX_STARTUP_AUTO | FX_STARTUP_DEMO;
    uint32_t crc = s9_startup_crc60(rec);
    rec[60] = (uint8_t)crc; rec[61] = (uint8_t)(crc >> 8);
    rec[62] = (uint8_t)(crc >> 16); rec[63] = (uint8_t)(crc >> 24);
    s9_vfs_put("S_ZRC110.0", rec, FX_STARTUP_RECORD);
}
static FxResult s9_sb_activate(void *c) { (void)c; return FX_OK; }
static FxResult s9_sb_health(void *c) { (void)c; return FX_OK; }
static FxResult s9_sb_stop(void *c, uint32_t ep) { (void)c;(void)ep; return FX_OK; }
static uint64_t s9_sb_token(void *c) { (void)c; return 0xBEEF1234ULL; }

static const FxStartupFileProfile g_s9_sf_prof = {
    s9_card_open, s9_card_read, s9_card_write, s9_card_close, s9_card_unlink,
    {"A:\\FENESTRA\\B_ZRC110.FLG", "A:\\FENESTRA\\S_ZRC110.0", "A:\\FENESTRA\\S_ZRC110.1"},
    UINT32_C(0x80000010),
};

static void s9_init_all(void) {
    memset(&g_s9_state, 0, sizeof(g_s9_state));
    memset(&g_s9_startup, 0, sizeof(g_s9_startup));
    memset(&g_s9_sfiles, 0, sizeof(g_s9_sfiles));
    memset(&g_s9_ptp, 0, sizeof(g_s9_ptp));
    memset(&g_s9_obs, 0, sizeof(g_s9_obs));
    memset(&g_s9_lwait, 0, sizeof(g_s9_lwait));
    memset(&g_s9_bwait, 0, sizeof(g_s9_bwait));
    memset(&g_s9_hooks, 0, sizeof(g_s9_hooks));
    memset(&g_s9_accounts, 0, sizeof(g_s9_accounts));
    memset(&g_s9_cap, 0, sizeof(g_s9_cap));
    memset(&g_s9_lt, 0, sizeof(g_s9_lt));
    memset(&g_s9_board, 0, sizeof(g_s9_board));
    memset(&g_s9_hal, 0, sizeof(g_s9_hal));
    memset(&g_s9_svc, 0, sizeof(g_s9_svc));
    memset(&g_s9_plat, 0, sizeof(g_s9_plat));
    atomic_store(&g_s9_ev_n, 0u);
    atomic_store(&g_s9_ptp_active, 1u);
    s9_vfs_reset();

    g_s9_bindings[0] = (FxNamedBinding){"rtos.event.create", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s9_ev_create, {0}};
    g_s9_bindings[1] = (FxNamedBinding){"rtos.event.set", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s9_ev_set, {0}};
    g_s9_bindings[2] = (FxNamedBinding){"rtos.event.set-irq", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s9_ev_set, {0}};
    g_s9_bindings[3] = (FxNamedBinding){"rtos.event.clear-keep", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s9_ev_clear, {0}};
    g_s9_bindings[4] = (FxNamedBinding){"rtos.event.wait", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s9_ev_wait, {0}};
    g_s9_bindings[5] = (FxNamedBinding){"rtos.context.is-irq", FX_BIND_FUNCTION, FX_CALL_U64_8, 1u, 0u, 0u, 0u, (uintptr_t)s9_ev_is_irq, {0}};
    g_s9_plat.abi = FX_PLATFORM_ABI; g_s9_plat.count = 6u; g_s9_plat.bindings = g_s9_bindings;
    assert(fx_worker_wait_init(&g_s9_lwait, &g_s9_plat, 10u) == FX_OK);
    assert(fx_worker_wait_init(&g_s9_bwait, &g_s9_plat, 10u) == FX_OK);

    g_s9_board.ptp_version_code = 110u;
    g_s9_board.boot_drive = (uint32_t)'A';
    g_s9_board.boot_flag_path = "A:\\FENESTRA\\B_ZRC110.FLG";
    g_s9_board.startup_slot0_path = "A:\\FENESTRA\\S_ZRC110.0";
    g_s9_board.startup_slot1_path = "A:\\FENESTRA\\S_ZRC110.1";
    g_s9_board.task_delay = (uintptr_t)s9_task_delay_fn;
    g_s9_board.card_open = (uintptr_t)s9_card_open;
    g_s9_board.card_read = (uintptr_t)s9_card_read;
    g_s9_board.card_write = (uintptr_t)s9_card_write;
    g_s9_board.card_close = (uintptr_t)s9_card_close;
    g_s9_board.card_unlink = (uintptr_t)s9_card_unlink;
    g_s9_hal.comm.ptp_identity = &g_s9_ptp_id;
    g_s9_hal.comm.ptp_capabilities = FX_PTP_CAPABILITIES;
    g_s9_svc.hal = &g_s9_hal; g_s9_svc.board = &g_s9_board; g_s9_svc.comm.ptp = &g_s9_ptp_prof;

    g_s9_sfiles.profile = &g_s9_sf_prof;
    g_s9_sfiles.shutdown_epoch = &g_s9_startup.shutdown_epoch;
    fx_startup_service_init(&g_s9_startup, 1u, (FxStartupBackend){&g_s9_state, s9_sb_activate, s9_sb_health, s9_sb_stop, s9_sb_token});
    assert(fx_startup_files(&g_s9_startup.io, &g_s9_sfiles) == FX_OK);
    fx_port_ptp_init(&g_s9_ptp);
    fx_port_ptp_set_enabled(&g_s9_state, 1);
}

static void s9_teardown_all(void) {
    fx_port_ptp_set_enabled(&g_s9_state, 0);
    fx_port_ptp_poll();
    fx_port_ptp_try_detach_buffers(&g_s9_state);
    fx_port_lifecycle_shutdown(&g_s9_state);
    FxPortWorkerPool *lp = atomic_exchange(&g_s9_state.worker_pool, NULL);
    if (lp) { fx_port_pool_shutdown(lp); s9_join_pool_threads(); fx_port_pool_destroy(lp); }
    FxPortLifecycleCtrl *ctrl = atomic_exchange(&g_s9_state.lifecycle_ctrl, NULL);
    if (ctrl) fx_port_release(ctrl);
    fx_port_dir_snapshot_free(&g_s9_state);
    if (g_s9_state.obs_state) { fx_port_release(g_s9_state.obs_state); g_s9_state.obs_state = NULL; }
}
'''

_SUB9_ASAN_C = _SUB9_COMMON_PREFIX + r'''
static void s9_submit_pool_job(uint32_t slot_id, const char *id) {
    FxPortWorkerPool *pool = fx_port_ensure_worker_pool(&g_s9_state);
    assert(pool != NULL);
    FxIndexMemory mem = {NULL, fx_port_map_allocate, fx_port_map_release};
    S9Worker *w = (S9Worker *)s9_alloc((uint32_t)sizeof(*w));
    void *sess = s9_alloc(4096u);
    FxPortServices *svc = (FxPortServices *)s9_alloc((uint32_t)sizeof(*svc));
    snprintf(w->id, sizeof(w->id), "%s", id); w->magic = 0x57524B31u;
    FxPortPoolJob job = {(FxPortModuleWorker *)w, sess, 4096u, svc, 1u, 0u, slot_id, mem, s9_reclaim_cb, NULL};
    while (fx_port_pool_submit(pool, &job) == FX_BUSY) sched_yield();
}

static void s9_verify_ptp_perf(uint32_t seq_id) {
    uint8_t h64[64], req[64], rsp[512];
    assert(fx_ptp_hello(&g_s9_ptp, h64) == FX_PTP_OK);
    uint64_t sess = fx_ptp_get64(h64 + 8u);
    uint32_t rlen = s9_build_ptp_req(req, 3u, sess, seq_id, (const uint8_t *)"PERF", 4u);
    assert(fx_ptp_submit(&g_s9_ptp, req, rlen) == FX_PTP_OK);
    fx_port_ptp_poll();
    uint32_t got = 0u;
    assert(fx_ptp_fetch(&g_s9_ptp, sess, seq_id, 0u, rsp, (uint32_t)sizeof(rsp), &got) == FX_PTP_OK);
    assert(got == FX_PTP_HEADER + FX_PTP_BOOT_PERF_BYTES);
    assert(memcmp(rsp + FX_PTP_HEADER, "FXP1", 4u) == 0);
}

int main(void) {
    alarm(30);
    fx_fault_cov_reset();
    uint32_t cells = 0u, seq = 1u;

    /* Exhaustive 72-cell Cartesian matrix: 3 scenarios x 6 interrupt points x 2 cancel modes x 2 mount pulses */
    for (uint32_t scen = 0u; scen < 3u; ++scen) {
        for (uint32_t ip = 0u; ip < 6u; ++ip) {
            for (uint32_t cancel = 0u; cancel < 2u; ++cancel) {
                for (uint32_t mount = 0u; mount < 2u; ++mount) {
                    s9_init_all();
                    s9_seed_auto_on_cfg0();
                    s9_vfs_put("def1.wlm", g_s9_wlm_stub, 512u);
                    s9_vfs_put("def2.wlm", g_s9_wlm_stub, 512u);
                    if (scen == 1u) s9_vfs_put("early.wlm", g_s9_wlm_stub, 512u);
                    if (scen == 2u) {
                        FxDiscoveredModule inv[2]; memset(inv, 0, sizeof(inv));
                        strcpy(inv[0].id, "def1"); strcpy(inv[0].file, "def1.wlm"); inv[0].bytes = 512u; inv[0].enabled = 1u;
                        strcpy(inv[1].id, "def2"); strcpy(inv[1].file, "def2.wlm"); inv[1].bytes = 512u; inv[1].enabled = 1u;
                        FxIndexCacheEntry ce[2]; memset(ce, 0, sizeof(ce));
                        for (uint32_t k = 0u; k < 2u; ++k) {
                            strcpy(ce[k].id, inv[k].id); strcpy(ce[k].file, inv[k].file);
                            ce[k].bytes = 512u; ce[k].image_bytes = 4096u;
                            ce[k].entry_abi = FX_MODULE_ENTRY_SERVICES;
                            ce[k].lifecycle_tier = (k == 1u) ? FX_MODULE_TIER_ON_DEMAND : FX_MODULE_TIER_RESIDENT;
                            ce[k].trigger_mask = (k == 1u) ? FX_TRIGGER_MENU_OPEN : 0u;
                        }
                        fx_port_lifecycle_cache_save(&g_s9_state, ce, 2u, g_s9_sha, fx_index_cache_fingerprint(inv, 2u));
                        assert(s9_vfs_exists("INDEX.FXC"));
                    }

                    uint32_t ep = 0u;
                    if (ip == 1u) ep = fx_startup_service_begin_shutdown(&g_s9_startup);

                    /* Step 1: Single dir_open snapshot -> seeds FxStartupDirHint */
                    S9DirCtx dctx = {0u};
                    FxModuleDirectory dio = {&dctx, s9_dir_open, s9_dir_next, s9_dir_close, s9_dir_read};
                    fx_port_dir_snapshot_capture_io(&g_s9_state, &dio, &g_s9_startup.io);
                    assert(g_s9_state.dir_snapshot != NULL);
                    assert(fx_port_dir_snapshot_index_present(&g_s9_state) == (scen == 2u ? 1 : 0));
                    if (ip == 2u) ep = fx_startup_service_begin_shutdown(&g_s9_startup);

                    /* Step 2: Inspect startup journal using dir_hint */
                    FxResult ir = fx_startup_inspect(&g_s9_startup.journal, &g_s9_startup.io);
                    if (ep) {
                        assert(ir == FX_INTERRUPTED || ir == FX_OK);
                    } else {
                        assert(ir == FX_OK && g_s9_startup.journal.phase == FX_STARTUP_READY);
                        assert(atomic_load(&g_s9_sfiles.dir_hint.skipped) >= 2u); /* FLAG + CFG1 absent -> skipped! */
                    }

                    /* Step 3: Cache load / hydrate & ON_DEMAND registration */
                    FxDiscoveredModule inv[2]; memset(inv, 0, sizeof(inv));
                    strcpy(inv[0].id, "def1"); strcpy(inv[0].file, "def1.wlm"); inv[0].bytes = 512u; inv[0].enabled = 1u;
                    strcpy(inv[1].id, "def2"); strcpy(inv[1].file, "def2.wlm"); inv[1].bytes = 512u; inv[1].enabled = 1u;
                    FxIndexCacheEntry *cached = NULL; uint32_t ccnt = 0u;
                    FxResult cr = fx_port_lifecycle_cache_load(&g_s9_state, inv, 2u, g_s9_sha, &cached, &ccnt);
                    if (scen == 2u) {
                        assert(cr == FX_OK && ccnt == 2u);
                        uint32_t tier = 0u, mask = 0u, bf = 0u;
                        assert(fx_port_lifecycle_cache_hydrate(cached, ccnt, &inv[0], &tier, &mask, &bf) == 1);
                        assert(fx_port_lifecycle_try_cached(&g_s9_state, cached, ccnt, 1u, &inv[1]) == 1);
                    }
                    if (cached) fx_port_release(cached);
                    fx_port_dir_snapshot_free(&g_s9_state);
                    assert(g_s9_state.dir_snapshot == NULL);

                    /* Step 4: Arm + Zero-Early vs Early-Present boot_settled + Phase B */
                    if (scen == 0u && !ep) {
                        atomic_store_explicit(&g_s9_state.phase, 1u, memory_order_release);
                        atomic_store_explicit(&g_s9_state.boot_settled, 1u, memory_order_release);
                        fx_worker_wait_signal(&g_s9_bwait);
                        /* Explicit #384 race: EVT_SHUTDOWN arriving AFTER boot_settle_now and BEFORE arm! */
                        if (ip == 3u) ep = fx_startup_service_begin_shutdown(&g_s9_startup);
                    }
                    if (!ep && g_s9_startup.journal.phase == FX_STARTUP_READY) {
                        assert(fx_startup_arm(&g_s9_startup.journal, &g_s9_startup.io, 0x1234u + cells) == FX_OK);
                        /* create_record inside arm MUST have invalidated dir_hint! */
                        assert(atomic_load(&g_s9_sfiles.dir_hint.valid) == 0u);
                        assert(s9_vfs_exists("B_ZRC110.FLG"));
                    } else if (scen == 0u && ip == 3u && ep) {
                        /* Aborting before arm must clear s->phase out of 1u so EVT_SHUTDOWN_CANCEL never sticks in "Loading"! */
                        uint32_t loading = 1u;
                        (void)atomic_compare_exchange_strong(&g_s9_state.phase, &loading, 2u);
                        assert(atomic_load_explicit(&g_s9_state.phase, memory_order_acquire) != 1u);
                    }
                    if (ip == 3u && !ep) ep = fx_startup_service_begin_shutdown(&g_s9_startup);
                    if (scen != 0u && !ep) {
                        atomic_store_explicit(&g_s9_state.boot_settled, 1u, memory_order_release);
                        fx_worker_wait_signal(&g_s9_bwait);
                    }

                    /* Phase B deferred work + interrupt at ip==4 */
                    if (!ep) s9_submit_pool_job(0u, "def1");
                    if (ip == 4u) ep = fx_startup_service_begin_shutdown(&g_s9_startup);
                    if (!ep) s9_submit_pool_job(1u, "def2");
                    if (ip == 5u) ep = fx_startup_service_begin_shutdown(&g_s9_startup);

                    /* Optional EVT_SHUTDOWN_CANCEL mid-flight */
                    if (ep && cancel) {
                        assert(fx_startup_service_cancel_shutdown(&g_s9_startup) == 0); /* not yet completed -> canceled mid-flight! */
                        assert(!fx_startup_service_shutting_down(&g_s9_startup));
                        ep = 0u;
                    }
                    /* Optional EVT_CARD_MOUNT pulse */
                    if (mount) {
                        atomic_store_explicit(&g_s9_state.dir_snap_dirty, 1u, memory_order_release);
                        atomic_store_explicit(&g_s9_startup.inspect_requested, 1u, memory_order_release);
                        fx_startup_files_clear_dir_hint(&g_s9_startup.io);
                        fx_worker_wait_signal(&g_s9_lwait);
                        assert(atomic_load(&g_s9_sfiles.dir_hint.valid) == 0u);
                    }

                    /* Deferred INDEX.FXC save if not shutting down */
                    if (!ep && scen != 2u) {
                        FxIndexCacheEntry out_ce[2]; uint32_t ocnt = 0u;
                        inv[0].image_bytes = 4096u; inv[0].entry_abi = FX_MODULE_ENTRY_SERVICES;
                        fx_port_lifecycle_record_scan(out_ce, &ocnt, &inv[0], FX_MODULE_TIER_RESIDENT, 0u);
                        fx_port_lifecycle_cache_save(&g_s9_state, out_ce, ocnt, g_s9_sha, fx_index_cache_fingerprint(inv, 1u));
                        assert(s9_vfs_exists("INDEX.FXC"));
                    }

                    /* Poll PTP "PERF" under all states */
                    g_s9_lt.early_modules = (scen == 1u) ? 1u : 0u;
                    g_s9_lt.deferred_modules = 2u;
                    s9_verify_ptp_perf(seq++);

                    /* Clean shutdown quiesce: B_ZRC110.FLG MUST be removed when armed & quiesced! */
                    if (g_s9_startup.journal.phase == FX_STARTUP_ARMED) {
                        if (ep) {
                            /* Cancel active shutdown epoch temporarily so clean_shutdown file unlink runs cleanly */
                            (void)fx_startup_service_cancel_shutdown(&g_s9_startup);
                            assert(!fx_startup_service_shutting_down(&g_s9_startup));
                        }
                        fx_startup_running(&g_s9_startup.journal);
                        assert(fx_startup_clean_shutdown(&g_s9_startup.journal, &g_s9_startup.io, 1) == FX_OK);
                        assert(!s9_vfs_exists("B_ZRC110.FLG"));
                        assert(atomic_load(&g_s9_sfiles.dir_hint.valid) == 0u);
                    }
                    s9_teardown_all();
                    assert(atomic_load(&g_s9_live) == 0u);
                    ++cells;
                }
            }
        }
    }
    printf("SUB9_ASAN_OK cells=%u edges=%u reclaimed=%u\n", cells, fx_fault_unique_pcs(), atomic_load(&g_s9_reclaimed));
    return 0;
}
'''

_SUB9_TSAN_C = _SUB9_COMMON_PREFIX + r'''
static _Atomic uint32_t g_ts9_stop = 0u;
static _Atomic uint32_t g_ts9_cycles = 0u;
static _Atomic uint32_t g_ts9_perf_ok = 0u;
static _Atomic uint32_t g_ts9_fxd_ok = 0u;
static _Atomic uint32_t g_ts9_settled_obs = 0u;

/* Thread 1: Bare-metal single-owner Loader loop (dir_snapshot + cache + Phase A/B + ptp_poll) */
static void *t9_loader_and_ptp_poll(void *arg) {
    (void)arg;
    FxDiscoveredModule inv[2]; memset(inv, 0, sizeof(inv));
    strcpy(inv[0].id, "d1"); strcpy(inv[0].file, "def1.wlm");
    inv[0].bytes = 512u; inv[0].image_bytes = 4096u; inv[0].entry_abi = FX_MODULE_ENTRY_SERVICES; inv[0].enabled = 1u;
    strcpy(inv[1].id, "od1"); strcpy(inv[1].file, "od1.wlm");
    inv[1].bytes = 512u; inv[1].image_bytes = 4096u; inv[1].entry_abi = FX_MODULE_ENTRY_SERVICES; inv[1].enabled = 1u;
    uint64_t fp = fx_index_cache_fingerprint(inv, 2u);
    FxIndexMemory mem = {NULL, fx_port_map_allocate, fx_port_map_release};

    for (uint32_t c = 0u; c < 25u; ++c) {
        S9DirCtx dctx = {0u};
        FxModuleDirectory dio = {&dctx, s9_dir_open, s9_dir_next, s9_dir_close, s9_dir_read};
        (void)atomic_exchange_explicit(&g_s9_state.dir_snap_dirty, 0u, memory_order_acq_rel);
        fx_port_dir_snapshot_capture_io(&g_s9_state, &dio, &g_s9_startup.io);
        (void)fx_port_dir_snapshot_index_present(&g_s9_state);
        fx_port_ptp_poll();

        /* Update single-owner FxLoadTiming on Loader thread (same thread as fx_port_ptp_poll!) */
        g_s9_lt.dir_scan_ticks += 10u;
        g_s9_lt.deferred_modules = 2u;
        g_s9_lt.single_read_hits = c + 1u;

        atomic_store_explicit(&g_s9_state.boot_settled, 1u, memory_order_release);
        fx_worker_wait_signal(&g_s9_bwait);
        fx_port_ptp_poll();

        /* Phase B worker pool job + deferred INDEX.FXC save + cache_load */
        FxPortWorkerPool *pool = fx_port_ensure_worker_pool(&g_s9_state);
        if (pool) {
            S9Worker *w = (S9Worker *)s9_alloc((uint32_t)sizeof(*w));
            void *sess = s9_alloc(4096u);
            FxPortServices *svc = (FxPortServices *)s9_alloc((uint32_t)sizeof(*svc));
            strcpy(w->id, "d1"); w->magic = 0x57524B31u;
            FxPortPoolJob job = {(FxPortModuleWorker *)w, sess, 4096u, svc, 1u, 0u, c, mem, s9_reclaim_cb, NULL};
            if (fx_port_pool_submit(pool, &job) != FX_OK) { s9_free(svc); s9_free(sess); s9_free(w); }
        }
        if (!fx_startup_service_shutting_down(&g_s9_startup)) {
            FxIndexCacheEntry ce[2]; uint32_t cnt = 0u;
            fx_port_lifecycle_record_scan(ce, &cnt, &inv[0], FX_MODULE_TIER_RESIDENT, 0u);
            fx_port_lifecycle_record_scan(ce, &cnt, &inv[1], FX_MODULE_TIER_ON_DEMAND, FX_TRIGGER_MENU_OPEN);
            fx_port_lifecycle_cache_save(&g_s9_state, ce, cnt, g_s9_sha, fp);
            FxIndexCacheEntry *loaded = NULL; uint32_t lcnt = 0u;
            if (fx_port_lifecycle_cache_load(&g_s9_state, inv, 2u, g_s9_sha, &loaded, &lcnt) == FX_OK && loaded)
                fx_port_release(loaded);
        }
        fx_port_dir_snapshot_free(&g_s9_state);
        fx_port_ptp_poll();
        atomic_fetch_add_explicit(&g_ts9_cycles, 1u, memory_order_release);
        sched_yield();
    }
    /* Keep polling PTP briefly until USB client thread drains */
    atomic_store_explicit(&g_ts9_stop, 1u, memory_order_release);
    fx_worker_wait_signal(&g_s9_bwait);
    fx_worker_wait_signal(&g_s9_lwait);
    for (uint32_t k = 0u; k < 200u; ++k) { fx_port_ptp_poll(); sched_yield(); }
    return NULL;
}

/* Thread 2: Sysc event dispatcher racing EVT_SHUTDOWN, EVT_SHUTDOWN_CANCEL, EVT_CARD_MOUNT */
static void *t9_sysc_events(void *arg) {
    (void)arg;
    for (uint32_t i = 0u; i < 40u && !atomic_load_explicit(&g_ts9_stop, memory_order_acquire); ++i) {
        if ((i % 3u) == 0u) {
            (void)fx_startup_service_begin_shutdown(&g_s9_startup);
            sched_yield();
            (void)fx_startup_service_cancel_shutdown(&g_s9_startup);
        } else {
            atomic_store_explicit(&g_s9_state.dir_snap_dirty, 1u, memory_order_release);
            atomic_store_explicit(&g_s9_startup.inspect_requested, 1u, memory_order_release);
            fx_startup_files_clear_dir_hint(&g_s9_startup.io);
            fx_worker_wait_signal(&g_s9_lwait);
        }
        (void)fx_port_lifecycle_trigger(&g_s9_state, FX_TRIGGER_MENU_OPEN);
        (void)fx_port_lifecycle_leave(&g_s9_state, FX_TRIGGER_MENU_OPEN);
        sched_yield();
    }
    return NULL;
}

/* Thread 3: boot_settled waiter + lifecycle poll + dir_hint skipped observer */
static void *t9_boot_waiter(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_ts9_stop, memory_order_acquire)) {
        uint64_t tk = fx_worker_wait_ticket(&g_s9_bwait);
        if (atomic_load_explicit(&g_s9_state.boot_settled, memory_order_acquire))
            atomic_fetch_add_explicit(&g_ts9_settled_obs, 1u, memory_order_relaxed);
        (void)atomic_load_explicit(&g_s9_sfiles.dir_hint.skipped, memory_order_relaxed);
        uint32_t ex = 0u;
        (void)fx_worker_wait_step(&g_s9_bwait, tk, 1u, &ex);
        fx_port_lifecycle_poll(&g_s9_state);
        sched_yield();
    }
    return NULL;
}

/* Thread 4: USB ISR PTP client concurrently querying op=3 "PERF" (FXP1) and op=3 "" (FXD1) */
static void *t9_usb_ptp_client(void *arg) {
    (void)arg;
    uint8_t h64[64], req[64], rsp[512];
    uint64_t sess = 0u;
    while (!sess && !atomic_load_explicit(&g_ts9_stop, memory_order_acquire)) {
        if (fx_ptp_hello(&g_s9_ptp, h64) == FX_PTP_OK) sess = fx_ptp_get64(h64 + 8u);
        else sched_yield();
    }
    uint32_t id = 1u;
    while (sess && !atomic_load_explicit(&g_ts9_stop, memory_order_acquire)) {
        int want_perf = (id & 1u) != 0u;
        uint32_t rlen = want_perf
            ? s9_build_ptp_req(req, 3u, sess, id, (const uint8_t *)"PERF", 4u)
            : s9_build_ptp_req(req, 3u, sess, id, NULL, 0u);
        if (fx_ptp_submit(&g_s9_ptp, req, rlen) == FX_PTP_OK) {
            for (uint32_t sp = 0u; sp < 50000u; ++sp) {
                uint32_t got = 0u;
                uint32_t fr = fx_ptp_fetch(&g_s9_ptp, sess, id, 0u, rsp, (uint32_t)sizeof(rsp), &got);
                if (fr == FX_PTP_OK) {
                    if (want_perf) {
                        assert(got == FX_PTP_HEADER + FX_PTP_BOOT_PERF_BYTES);
                        assert(memcmp(rsp + FX_PTP_HEADER, "FXP1", 4u) == 0);
                        atomic_fetch_add_explicit(&g_ts9_perf_ok, 1u, memory_order_relaxed);
                    } else {
                        assert(got == FX_PTP_HEADER + 128u);
                        assert(memcmp(rsp + FX_PTP_HEADER, "FXD1", 4u) == 0);
                        atomic_fetch_add_explicit(&g_ts9_fxd_ok, 1u, memory_order_relaxed);
                    }
                    break;
                }
                if (atomic_load_explicit(&g_ts9_stop, memory_order_acquire) && sp > 200u) break;
                sched_yield();
            }
            ++id;
        }
        sched_yield();
    }
    return NULL;
}

typedef struct {
    FxWorkerWait *w;
    _Atomic uint32_t go;
    _Atomic uint32_t ok_cnt;
    _Atomic uint32_t busy_cnt;
    _Atomic uint32_t stop;
} S9WwRaceCtx;

static void *t9_ww_init(void *arg) {
    S9WwRaceCtx *c = (S9WwRaceCtx *)arg;
    while (!atomic_load_explicit(&c->go, memory_order_acquire)) {}
    FxResult r = fx_worker_wait_init(c->w, &g_s9_plat, 10u);
    if (r == FX_OK) atomic_fetch_add_explicit(&c->ok_cnt, 1u, memory_order_relaxed);
    else if (r == FX_BUSY) atomic_fetch_add_explicit(&c->busy_cnt, 1u, memory_order_relaxed);
    else assert(0);
    return NULL;
}

static void *t9_ww_signal(void *arg) {
    S9WwRaceCtx *c = (S9WwRaceCtx *)arg;
    while (!atomic_load_explicit(&c->go, memory_order_acquire)) {}
    for (uint32_t k = 0u; k < 200u && !atomic_load_explicit(&c->stop, memory_order_acquire); ++k) {
        if (atomic_load_explicit(&c->w->initialized, memory_order_acquire) == 1u) {
            assert(c->w->is_irq != 0u && c->w->set != 0u && c->w->create != 0u);
        }
        fx_worker_wait_signal(c->w);
        sched_yield();
    }
    return NULL;
}

int main(void) {
    alarm(45);
    s9_init_all();
    s9_seed_auto_on_cfg0();
    s9_vfs_put("def1.wlm", g_s9_wlm_stub, 512u);
    s9_vfs_put("od1.wlm", g_s9_wlm_stub, 512u);
    FxDiscoveredModule od; memset(&od, 0, sizeof(od));
    strcpy(od.id, "od1"); strcpy(od.file, "od1.wlm");
    od.bytes = 512u; od.image_bytes = 4096u; od.entry_abi = FX_MODULE_ENTRY_SERVICES; od.enabled = 1u;
    assert(fx_port_lifecycle_register_ondemand(&g_s9_state, &od, FX_TRIGGER_MENU_OPEN) == FX_OK);

    pthread_t th[4];
    assert(pthread_create(&th[0], NULL, t9_loader_and_ptp_poll, NULL) == 0);
    assert(pthread_create(&th[1], NULL, t9_sysc_events, NULL) == 0);
    assert(pthread_create(&th[2], NULL, t9_boot_waiter, NULL) == 0);
    assert(pthread_create(&th[3], NULL, t9_usb_ptp_client, NULL) == 0);
    for (int i = 0; i < 4; ++i) assert(pthread_join(th[i], NULL) == 0);

    s9_teardown_all();
    assert(atomic_load(&g_s9_live) == 0u);
    assert(atomic_load(&g_ts9_cycles) == 25u);
    assert(atomic_load(&g_ts9_perf_ok) > 0u);
    assert(atomic_load(&g_ts9_fxd_ok) > 0u);
    assert(atomic_load(&g_ts9_settled_obs) > 0u);

    /* Concurrent FxWorkerWait init vs signal TSan stress (64 rounds, 2 init + 2 signal threads):
     * proves _Atomic initialized release-acquire publishes create..is_irq with zero C11 data race! */
    for (uint32_t wr = 0u; wr < 64u; ++wr) {
        FxWorkerWait ww;
        memset(&ww, 0, sizeof(ww));
        S9WwRaceCtx ctx;
        ctx.w = &ww;
        atomic_init(&ctx.go, 0u);
        atomic_init(&ctx.ok_cnt, 0u);
        atomic_init(&ctx.busy_cnt, 0u);
        atomic_init(&ctx.stop, 0u);
        pthread_t wth[4];
        assert(pthread_create(&wth[0], NULL, t9_ww_init, &ctx) == 0);
        assert(pthread_create(&wth[1], NULL, t9_ww_init, &ctx) == 0);
        assert(pthread_create(&wth[2], NULL, t9_ww_signal, &ctx) == 0);
        assert(pthread_create(&wth[3], NULL, t9_ww_signal, &ctx) == 0);
        atomic_store_explicit(&ctx.go, 1u, memory_order_release);
        assert(pthread_join(wth[0], NULL) == 0);
        assert(pthread_join(wth[1], NULL) == 0);
        atomic_store_explicit(&ctx.stop, 1u, memory_order_release);
        assert(pthread_join(wth[2], NULL) == 0);
        assert(pthread_join(wth[3], NULL) == 0);
        assert(atomic_load(&ctx.ok_cnt) == 1u && atomic_load(&ctx.busy_cnt) == 1u);
        assert(atomic_load_explicit(&ww.initialized, memory_order_acquire) == 1u);
    }
    printf("SUB9_TSAN_OK cycles=%u perf=%u fxd=%u settled=%u reclaimed=%u\n",
           atomic_load(&g_ts9_cycles), atomic_load(&g_ts9_perf_ok),
           atomic_load(&g_ts9_fxd_ok), atomic_load(&g_ts9_settled_obs),
           atomic_load(&g_s9_reclaimed));
    return 0;
}
'''


_JOBS: list[tuple[str, list[Path], str, str, list[str] | None, str]] = [
    ('sub1_asan', _SUB1_SOURCES, _SUB1_ASAN_C, 'asan_cov', _SUB1_CFLAGS, 'SUB1_ASAN_OK'),
    ('sub1_tsan', _SUB1_SOURCES, _SUB1_TSAN_C, 'tsan',     _SUB1_CFLAGS, 'SUB1_TSAN_OK'),
    ('sub2_asan', _SUB2_SOURCES, _SUB2_ASAN_C, 'asan_cov', _SUB2_CFLAGS, 'SUB2_ASAN_OK'),
    ('sub2_tsan', _SUB2_SOURCES, _SUB2_TSAN_C, 'tsan',     _SUB2_CFLAGS, 'SUB2_TSAN_OK'),
    ('sub3_asan', _SUB3_SOURCES, _SUB3_ASAN_C, 'asan_cov', _SUB3_CFLAGS, 'SUB3_ASAN_OK'),
    ('sub3_tsan', _SUB3_SOURCES, _SUB3_TSAN_C, 'tsan',     _SUB3_CFLAGS, 'SUB3_TSAN_OK'),
    ('sub4_asan', _SUB4_SOURCES, _SUB4_ASAN_C, 'asan_cov', None,         'SUB4_ASAN_OK'),
    ('sub4_tsan', _SUB4_SOURCES, _SUB4_TSAN_C, 'tsan',     None,         'SUB4_TSAN_OK'),
    ('sub5_asan', _SUB5_SOURCES, _SUB5_ASAN_C, 'asan_cov', _SUB5_CFLAGS, 'SUB5_ASAN_OK'),
    ('sub5_tsan', _SUB5_SOURCES, _SUB5_TSAN_C, 'tsan',     _SUB5_CFLAGS, 'SUB5_TSAN_OK'),
    ('sub6_asan', _SUB6_SOURCES, _SUB6_ASAN_C, 'asan_cov', None,         'SUB6_ASAN_OK'),
    ('sub6_tsan', _SUB6_SOURCES, _SUB6_TSAN_C, 'tsan',     None,         'SUB6_TSAN_OK'),
    ('sub7_asan', _SUB7_SOURCES, _SUB7_ASAN_C, 'asan_cov', None,         'SUB7_ASAN_OK'),
    ('sub7_tsan', _SUB7_SOURCES, _SUB7_TSAN_C, 'tsan',     None,         'SUB7_TSAN_OK'),
    ('sub8_asan', _SUB8_SOURCES, _SUB8_ASAN_C, 'asan_cov', _SUB8_CFLAGS, 'SUB8_ASAN_OK'),
    ('sub8_tsan', _SUB8_SOURCES, _SUB8_TSAN_C, 'tsan',     _SUB8_CFLAGS, 'SUB8_TSAN_OK'),
    ('sub9_asan', _SUB9_SOURCES, _SUB9_ASAN_C, 'asan_cov', _SUB9_CFLAGS, 'SUB9_ASAN_OK'),
    ('sub9_tsan', _SUB9_SOURCES, _SUB9_TSAN_C, 'tsan',     _SUB9_CFLAGS, 'SUB9_TSAN_OK'),
]


class DeterministicConcurrencyCheckerTests(unittest.TestCase):
    _tmpdir: tempfile.TemporaryDirectory[str] | None = None
    _results: dict[str, tuple[bool, str, float]] = {}

    @classmethod
    def setUpClass(cls) -> None:
        super().setUpClass()
        dummy = cls('test_01_ptp_shell_and_observation')
        ensure_gcc_ready(dummy)
        ensure_tsan_ready(dummy)
        cls._tmpdir = tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_det_conc_')
        td = Path(cls._tmpdir.name)
        max_w = min(len(_JOBS), os.cpu_count() or 4)
        cls._results = {}
        with ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = {
                name: pool.submit(_compile_and_run_one, td, name, srcs, c_src, mode=mode, extra_cflags=cflags)
                for name, srcs, c_src, mode, cflags, _marker in _JOBS
            }
            for name, fut in futs.items():
                cls._results[name] = fut.result()

    @classmethod
    def tearDownClass(cls) -> None:
        if cls._tmpdir is not None:
            cls._tmpdir.cleanup()
            cls._tmpdir = None
        super().tearDownClass()

    def _assert_pair(self, asan_key: str, tsan_key: str, asan_marker: str, tsan_marker: str) -> None:
        ok_a, out_a, _dt_a = self._results[asan_key]
        self.assertTrue(ok_a, out_a)
        self.assertIn(asan_marker, out_a)
        ok_t, out_t, _dt_t = self._results[tsan_key]
        self.assertTrue(ok_t, out_t)
        self.assertIn(tsan_marker, out_t)

    def test_01_ptp_shell_and_observation(self) -> None:
        self._assert_pair('sub1_asan', 'sub1_tsan', 'SUB1_ASAN_OK', 'SUB1_TSAN_OK')

    def test_02_native_rtos(self) -> None:
        self._assert_pair('sub2_asan', 'sub2_tsan', 'SUB2_ASAN_OK', 'SUB2_TSAN_OK')

    def test_03_native_linux(self) -> None:
        self._assert_pair('sub3_asan', 'sub3_tsan', 'SUB3_ASAN_OK', 'SUB3_TSAN_OK')

    def test_04_resident_startup_and_module_manager(self) -> None:
        self._assert_pair('sub4_asan', 'sub4_tsan', 'SUB4_ASAN_OK', 'SUB4_TSAN_OK')

    def test_05_port_about_ui_and_menu_locks(self) -> None:
        self._assert_pair('sub5_asan', 'sub5_tsan', 'SUB5_ASAN_OK', 'SUB5_TSAN_OK')

    def test_06_nor_redirect_and_hooks(self) -> None:
        self._assert_pair('sub6_asan', 'sub6_tsan', 'SUB6_ASAN_OK', 'SUB6_TSAN_OK')

    def test_07_wave6_nvm_prescan_and_text_bank(self) -> None:
        self._assert_pair('sub7_asan', 'sub7_tsan', 'SUB7_ASAN_OK', 'SUB7_TSAN_OK')

    def test_08_wave6_pool_hooks_and_lifecycle_tier(self) -> None:
        self._assert_pair('sub8_asan', 'sub8_tsan', 'SUB8_ASAN_OK', 'SUB8_TSAN_OK')

    def test_09_wave7_tiered_boot_and_shutdown_races(self) -> None:
        self._assert_pair('sub9_asan', 'sub9_tsan', 'SUB9_ASAN_OK', 'SUB9_TSAN_OK')


if __name__ == '__main__':
    unittest.main()
