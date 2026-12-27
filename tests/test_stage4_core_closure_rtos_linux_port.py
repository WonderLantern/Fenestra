"""Stage-4 Core & Port-Common closure tests: native_rtos.c, native_linux.c, and safe-format glue.

Exercises uncovered RTOS worker/revoke/CALL_EXT/binary-staging paths (including
TSan concurrency on RTOS_PHASE_STARTING), native_linux op=2/7/8 shutdown and
staging bounds paths, and port_safe_format_glue.c + card_safe_format.c under
ASan+UBSan and TSan.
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
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tsan_exec_prefix,
)

TMP_ROOT = default_tmp_root()


def _build_and_run(
    td: Path,
    name: str,
    srcs: list[Path],
    harness: str,
    mode: str = 'asan',
    extra_inc: list[Path] | None = None,
    extra_cflags: list[str] | None = None,
) -> str:
    c_path = td / f'{name}.c'
    exe_path = td / f'{name}.elf'
    c_path.write_text(harness, encoding='utf-8', newline='\n')
    flags = (
        ['-fsanitize=thread', '-pthread']
        if mode == 'tsan'
        else ['-fsanitize=address,undefined', '-fno-omit-frame-pointer']
    )
    inc_args: list[str] = []
    for inc in (extra_inc or []):
        inc_args.extend(['-I', to_runner_path(inc)])
    cmd = [
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
        *flags,
        *(extra_cflags or []),
        *inc_args,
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


class Stage4RtosLinuxPortClosureTests(unittest.TestCase):
    def test_native_rtos_call_ext_bin_and_revoke_paths(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_native_rtos.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxRtos g_rtos;
static FxPtp g_ptp;
static int g_alloc_mode = 0; /* 0=normal, 1=near_max_ptr */
static int g_attr_mismatch_page2 = 0;
static int g_protect_fail = 0;
static int g_free_count = 0;
static int g_inv_count = 0;

static FxRtos *p_state(void) { return &g_rtos; }
static FxPtp *p_ptp(void) { return &g_ptp; }
static void p_cmd(const char *cmd, char *args) { (void)cmd; (void)args; }
static int32_t p_fmt(char *b, uint64_t n, const char *f, const void *ap) {
    (void)ap;
    if (n > 1u) {
        size_t l = strlen(f);
        if (l >= n) l = (size_t)n - 1u;
        memcpy(b, f, l);
        b[l] = 0;
    }
    return 0;
}
static int32_t p_create(const FxRtosNativeTask *t) { (void)t; return 7; }
static int32_t p_resume(int32_t tid) { (void)tid; return 0; }
static int32_t p_delay(uint32_t ms) { (void)ms; return 0; }

static void *p_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    if (g_alloc_mode == 1)
        return (void *)(uintptr_t)(UINTPTR_MAX - 1024u);
    return malloc(bytes);
}
static void p_release(void *ptr) {
    g_free_count++;
    if (ptr == (void *)(uintptr_t)(UINTPTR_MAX - 1024u))
        return;
    free(ptr);
}
static uint64_t g_first_attr_addr = 0u;
static int32_t p_mmu_attr(uint64_t addr, uint32_t *attr) {
    if (g_attr_mismatch_page2 && g_first_attr_addr && addr > g_first_attr_addr) {
        *attr = 0x00000010u; /* distinct attr bits */
        return 0;
    }
    if (!g_first_attr_addr) g_first_attr_addr = addr;
    *attr = 0x00000002u; /* RW, non-RX (bit 0 clear) */
    return 0;
}
static int32_t p_mmu_protect(uint64_t addr, uint64_t span, uint32_t attr) {
    (void)addr; (void)span; (void)attr;
    return g_protect_fail ? -1 : 0;
}
static void p_mmu_inv(void) { g_inv_count++; }
int32_t fx_native_mmu_query_attr_locked(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*a)(void *, uint64_t, uint32_t *, int32_t), uint64_t va, uint32_t *out) {
    (void)c;(void)t;(void)u;(void)a;(void)va;(void)out; return -1;
}
int32_t fx_native_mmu_protect_all_roots(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*p)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t),
    uint64_t va, uint64_t bytes, uint32_t attr) {
    (void)c;(void)t;(void)u;(void)p;(void)va;(void)bytes;(void)attr; return -1;
}

const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = p_state, .ptp = p_ptp, .command = p_cmd, .format = p_fmt,
    .create = p_create, .resume = p_resume, .delay = p_delay,
    .allocate = p_alloc, .release = p_release,
    .mmu_attributes = p_mmu_attr, .mmu_protect = p_mmu_protect, .mmu_invalidate = p_mmu_inv,
};

static uint64_t sample_ext_fn(uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                              uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    return a0 + a1 + a2 + a3 + a4 + a5 + a6 + a7;
}
static uint64_t revoke_mid_flight_fn(uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                                     uint64_t a4, uint64_t a5, uint64_t a6, uint64_t a7) {
    (void)a0; (void)a1; (void)a2; (void)a3; (void)a4; (void)a5; (void)a6; (void)a7;
    fx_rtos_revoke();
    return 0x55u;
}

int main(void) {
    memset(&g_rtos, 0, sizeof(g_rtos));
    memset(&g_ptp, 0, sizeof(g_ptp));
    atomic_store(&g_ptp.enabled, 1u);
    atomic_store(&g_ptp.backend_session, 11u);
    atomic_store(&g_ptp.generation, 2u);

    uint8_t in[1024], out[1024];
    uint32_t n = 0u;

    /* 1. op=9 FX_RTOS_BIN_INFO (L219, L224) */
    fx_ptp_put32(in, 9u);
    fx_ptp_put32(in + 4u, FX_RTOS_BIN_INFO);
    assert(fx_rtos_request(in, 8u, out, &n) == FX_PTP_OK);
    assert(n == 16u + FX_RTOS_BIN_SLOTS * 24u);
    assert(fx_ptp_get32(out) == FX_RTOS_BIN_SLOTS);

    /* 2. op=9 FX_RTOS_BIN_ALLOC near-UINTPTR_MAX overflow guard (L244) */
    g_alloc_mode = 1;
    fx_ptp_put32(in, 9u);
    fx_ptp_put32(in + 4u, FX_RTOS_BIN_ALLOC);
    fx_ptp_put32(in + 8u, 4096u);
    assert(fx_rtos_request(in, 12u, out, &n) == FX_PTP_UNSUPPORTED);
    assert(g_free_count == 1);
    g_alloc_mode = 0;

    /* 3. op=9 FX_RTOS_BIN_ALLOC multi-page attr mismatch releases & returns UNSUPPORTED (L255) */
    g_attr_mismatch_page2 = 1;
    g_first_attr_addr = 0u;
    fx_ptp_put32(in + 8u, 8192u);
    assert(fx_rtos_request(in, 12u, out, &n) == FX_PTP_UNSUPPORTED);
    assert(g_free_count == 2);
    g_attr_mismatch_page2 = 0;
    g_first_attr_addr = 0u;

    /* 4. Valid BIN_ALLOC -> PREPARE (fail -> DIRTY) -> FREE (fail -> retain, then ok) */
    fx_ptp_put32(in + 8u, 4096u);
    assert(fx_rtos_request(in, 12u, out, &n) == FX_PTP_OK);
    uint32_t slot = fx_ptp_get32(out);
    assert(slot == 0u);

    g_protect_fail = 1;
    fx_ptp_put32(in, 9u);
    fx_ptp_put32(in + 4u, FX_RTOS_BIN_PREPARE);
    fx_ptp_put32(in + 8u, slot);
    fx_ptp_put32(in + 12u, 0u);
    fx_ptp_put32(in + 16u, 0u);
    assert(fx_rtos_request(in, 20u, out, &n) == FX_PTP_UNSUPPORTED);
    assert(g_rtos.binaries[slot].state == FX_RTOS_BIN_DIRTY);

    fx_ptp_put32(in, 9u);
    fx_ptp_put32(in + 4u, FX_RTOS_BIN_FREE);
    fx_ptp_put32(in + 8u, slot);
    assert(fx_rtos_request(in, 12u, out, &n) == FX_PTP_UNSUPPORTED);
    g_protect_fail = 0;
    assert(fx_rtos_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(g_rtos.binaries[slot].state == FX_RTOS_BIN_EMPTY);

    /* 5. op=FX_RTOS_OP_CALL_EXT invalid stack_bytes alignment (L424, L427) */
    FxNativeCallFrame frame;
    memset(&frame, 0, sizeof(frame));
    frame.abi = 1u;
    frame.bytes = sizeof(frame);
    frame.stack_bytes = 8u; /* must be 16-byte aligned */
    fx_ptp_put32(in, FX_RTOS_OP_CALL_EXT);
    fx_ptp_put64(in + 4u, (uint64_t)(uintptr_t)sample_ext_fn);
    fx_ptp_put32(in + 12u, 100u);
    memcpy(in + 16u, &frame, sizeof(frame));
    assert(fx_rtos_request(in, 16u + (uint32_t)sizeof(frame), out, &n) == FX_PTP_ARGUMENT);

    /* 6. Valid CALL_EXT with job==UINT32_MAX wrap-around skipping 0 (L440-443) */
    g_rtos.job = UINT32_MAX;
    frame.stack_bytes = 0u;
    for (uint32_t i = 0u; i < 8u; ++i) frame.integer[i] = i + 1u;
    memcpy(in + 16u, &frame, sizeof(frame));
    assert(fx_rtos_request(in, 16u + (uint32_t)sizeof(frame), out, &n) == FX_PTP_OK);
    uint32_t jid = fx_ptp_get32(out);
    assert(jid == 1u);

    /* 7. op=7 ack while still QUEUED -> FX_PTP_BUSY (L386) */
    fx_ptp_put32(in, 7u);
    fx_ptp_put32(in + 4u, jid);
    assert(fx_rtos_request(in, 8u, out, &n) == FX_PTP_BUSY);

    /* 8. Worker step executes kind==2 (L78), then op=FX_RTOS_OP_CALL_EXT_RESULT returns 80B (L417) */
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_DONE);
    fx_ptp_put32(in, FX_RTOS_OP_CALL_EXT_RESULT);
    fx_ptp_put32(in + 4u, jid);
    assert(fx_rtos_request(in, 8u, out, &n) == FX_PTP_OK);
    assert(n == 80u);
    assert(fx_ptp_get64(out) == 36u); /* sum(1..8) */

    /* Ack op=7 -> IDLE */
    fx_ptp_put32(in, 7u);
    fx_ptp_put32(in + 4u, jid);
    assert(fx_rtos_request(in, 8u, out, &n) == FX_PTP_OK);

    /* 9. Closed-before-worker-step path (L34-35) */
    atomic_store(&g_rtos.closed, 1u);
    atomic_store(&g_rtos.phase, FX_RTOS_QUEUED);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_REVOKED);
    assert(atomic_load(&g_rtos.closed) == 1u && atomic_load(&g_rtos.rejected) == 0u);
    assert(fx_rtos_quiesced() == 0);

    /* Recover via op=10 */
    fx_ptp_put32(in, FX_RTOS_OP_RECOVER);
    assert(fx_rtos_request(in, 4u, out, &n) == FX_PTP_OK);
    assert(fx_rtos_quiesced() == 1);

    /* 10. fx_rtos_revoke from FX_RTOS_EXPIRED sets closed=1 via transient tag (L146, L148-149) */
    atomic_store(&g_rtos.phase, FX_RTOS_EXPIRED);
    fx_rtos_revoke();
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_EXPIRED);
    assert(atomic_load(&g_rtos.closed) == 1u);

    /* 11. M19: fx_rtos_revoke() invoked mid-flight while worker executes callback must NOT be
     * clobbered back to FX_RTOS_DONE by completion store! */
    fx_ptp_put32(in, FX_RTOS_OP_RECOVER);
    assert(fx_rtos_request(in, 4u, out, &n) == FX_PTP_OK);
    memset(&frame, 0, sizeof(frame));
    frame.abi = 1u; frame.bytes = sizeof(frame);
    fx_ptp_put32(in, FX_RTOS_OP_CALL_EXT);
    fx_ptp_put64(in + 4u, (uint64_t)(uintptr_t)revoke_mid_flight_fn);
    fx_ptp_put32(in + 12u, 100u);
    memcpy(in + 16u, &frame, sizeof(frame));
    assert(fx_rtos_request(in, 16u + (uint32_t)sizeof(frame), out, &n) == FX_PTP_OK);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_REVOKED);
    assert(atomic_load(&g_rtos.closed) == 1u);

    puts("RTOS_CLOSURE_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_rtos_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(
                Path(td_str),
                'rtos_closure',
                [ROOT / 'src' / 'native_rtos.c', ROOT / 'src' / 'ptp.c', ROOT / 'src' / 'memory.c'],
                harness,
                mode='asan',
                extra_cflags=['-DFX_PORT_DDR_MIN=0x1000ULL', '-DFX_PORT_DDR_MAX=0x0000ffffffff0000ULL'],
            )
            self.assertIn('RTOS_CLOSURE_PASS', out)

    def test_native_rtos_starting_revoke_race_tsan(self) -> None:
        ensure_tsan_ready(self)
        harness = r'''
#include "fenestra_native_rtos.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static FxRtos g_rtos;
static FxPtp g_ptp;
static _Atomic uint32_t g_stop = 0u;
static _Atomic uint32_t g_ran = 0u;

static FxRtos *p_state(void) { return &g_rtos; }
static FxPtp *p_ptp(void) { return &g_ptp; }
static void p_cmd(const char *cmd, char *args) { (void)cmd; (void)args; atomic_fetch_add(&g_ran, 1u); }
static int32_t p_fmt(char *b, uint64_t n, const char *f, const void *ap) { (void)b; (void)n; (void)f; (void)ap; return 0; }
static int32_t p_create(const FxRtosNativeTask *t) { (void)t; return 1; }
static int32_t p_resume(int32_t tid) { (void)tid; return 0; }
static int32_t p_delay(uint32_t ms) { (void)ms; return 0; }
int32_t fx_native_mmu_query_attr_locked(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*a)(void *, uint64_t, uint32_t *, int32_t), uint64_t va, uint32_t *out) {
    (void)c;(void)t;(void)u;(void)a;(void)va;(void)out; return -1;
}
int32_t fx_native_mmu_protect_all_roots(FxNativeMmuContext *c, int32_t (*t)(void *), int32_t (*u)(void *),
    int32_t (*p)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t),
    uint64_t va, uint64_t bytes, uint32_t attr) {
    (void)c;(void)t;(void)u;(void)p;(void)va;(void)bytes;(void)attr; return -1;
}

const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = p_state, .ptp = p_ptp, .command = p_cmd, .format = p_fmt,
    .create = p_create, .resume = p_resume, .delay = p_delay,
};

static void *worker_thr(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire))
        fx_rtos_worker_step(&g_rtos);
    return NULL;
}

int main(void) {
    memset(&g_rtos, 0, sizeof(g_rtos));
    memset(&g_ptp, 0, sizeof(g_ptp));
    g_rtos.task = 1;
    atomic_store(&g_ptp.enabled, 1u);

    pthread_t th;
    assert(pthread_create(&th, NULL, worker_thr, NULL) == 0);

    for (uint32_t round = 0u; round < 3000u; ++round) {
        /* Wait until worker settles out of QUEUED/RUNNING/tagged */
        while (atomic_load_explicit(&g_rtos.worker_busy, memory_order_acquire)) {}
        atomic_store_explicit(&g_rtos.closed, 0u, memory_order_release);
        atomic_store_explicit(&g_rtos.rejected, 0u, memory_order_release);
        atomic_store_explicit(&g_ptp.enabled, 1u, memory_order_release);
        g_rtos.kind = 0u;
        strcpy(g_rtos.command, "ping");
        atomic_store_explicit(&g_rtos.phase, FX_RTOS_QUEUED, memory_order_release);

        /* Race enable=0 / revoke against QUEUED -> RTOS_PHASE_STARTING -> RUNNING */
        if ((round & 1u) == 0u)
            atomic_store_explicit(&g_ptp.enabled, 0u, memory_order_release);
        else
            fx_rtos_revoke();

        /* Wait for worker to leave QUEUED/STARTING/RUNNING */
        for (;;) {
            uint32_t ph = atomic_load_explicit(&g_rtos.phase, memory_order_acquire);
            if ((ph & 0x700u) == 0u && ph != FX_RTOS_QUEUED && ph != FX_RTOS_RUNNING &&
                !atomic_load_explicit(&g_rtos.worker_busy, memory_order_acquire))
                break;
        }
        /* Invariant: never both closed==1 and rejected==1 simultaneously */
        uint32_t cl = atomic_load_explicit(&g_rtos.closed, memory_order_acquire);
        uint32_t rj = atomic_load_explicit(&g_rtos.rejected, memory_order_acquire);
        assert(!(cl && rj));
    }

    atomic_store_explicit(&g_stop, 1u, memory_order_release);
    assert(pthread_join(th, NULL) == 0);
    puts("RTOS_TSAN_RACE_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_rtos_t_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(
                Path(td_str),
                'rtos_tsan_race',
                [ROOT / 'src' / 'native_rtos.c', ROOT / 'src' / 'ptp.c', ROOT / 'src' / 'memory.c'],
                harness,
                mode='tsan',
            )
            self.assertIn('RTOS_TSAN_RACE_PASS', out)

    def test_native_linux_staging_shutdown_and_bootstrap_closure(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_native_linux.h"
#include "fenestra_ptp.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_pool[512u * 1024u] __attribute__((aligned(4096)));
static uint8_t g_outside[16384u] __attribute__((aligned(4096)));
static uint32_t g_pool_used = 0u;
static int g_return_outside = 0;

static FxLinuxBridge g_bridge;
static FxPtp g_ptp;
static volatile uint8_t g_ready = 1u;
static volatile uint64_t g_pool_addr = 0u;
static volatile uint32_t g_pool_sz = sizeof(g_pool);
static _Atomic uintptr_t g_cb = 0u;
static uintptr_t g_queue_obj[2];
static volatile uintptr_t g_queue = 0u;
static char g_last_cmd[1024];
static uint32_t g_last_cmd_len = 0u;
static int g_rtos_revokes = 0;

void fx_rtos_revoke(void) { g_rtos_revokes++; }

static FxLinuxBridge *l_state(void) { return &g_bridge; }
static FxPtp *l_ptp(void) { return &g_ptp; }
static uint32_t l_recv(uint32_t a, const uint8_t *b) { (void)a; (void)b; return 0u; }
static uint8_t *l_alloc(uint32_t bytes) {
    if (g_return_outside)
        return g_outside;
    uint32_t off = (g_pool_used + 4095u) & ~4095u;
    if (off + bytes > sizeof(g_pool)) return NULL;
    g_pool_used = off + bytes;
    return g_pool + off;
}
static void l_release(void *p) { (void)p; }
static int32_t l_offset(const void *p) { return (int32_t)((const uint8_t *)p - g_pool); }
static int32_t l_trylock(void *m) { (void)m; return 0; }
static int32_t l_unlock(void *m) { (void)m; return 0; }
static int32_t l_enqueue(uintptr_t q, const void *msg, uint32_t len) {
    (void)q;
    if (len < sizeof(g_last_cmd)) {
        memcpy(g_last_cmd, msg, len);
        g_last_cmd[len] = 0;
        g_last_cmd_len = len;
    }
    return 0;
}
static int32_t l_notify(uintptr_t q) { (void)q; return 0; }

const FxNativeLinuxProfile fx_native_linux_profile = {
    .state = l_state, .ptp = l_ptp,
    .ready = &g_ready, .pool_address = &g_pool_addr, .pool_size = &g_pool_sz,
    .callback = &g_cb, .queue = &g_queue,
    .pool = (uint64_t)(uintptr_t)g_pool,
    .queue_block_end = (uint64_t)(uintptr_t)(g_pool + sizeof(g_pool)),
    .pool_bytes = sizeof(g_pool),
    .bootstrap_token = "tok123",
    .receive = l_recv, .allocate = l_alloc, .release = l_release,
    .offset = l_offset, .try_lock = l_trylock, .unlock = l_unlock,
    .enqueue = l_enqueue, .notify = l_notify,
    .release_opcode = 0x55u, .release_zero_offset = 0u,
};

int main(void) {
    memset(&g_bridge, 0, sizeof(g_bridge));
    memset(&g_ptp, 0, sizeof(g_ptp));
    g_pool_addr = (uint64_t)(uintptr_t)g_pool;
    atomic_store(&g_cb, (uintptr_t)l_recv);
    g_queue_obj[0] = 0u;
    g_queue_obj[1] = (uintptr_t)(g_pool + 256u);
    g_queue = (uintptr_t)g_queue_obj;
    atomic_store(&g_ptp.enabled, 1u);
    atomic_store(&g_ptp.backend_session, 1u);
    atomic_store(&g_ptp.generation, 1u);

    uint8_t in[1024], out[1024];
    uint32_t n = 0u;

    /* 1. op=1 initialize shared window + hook */
    fx_ptp_put32(in, 1u);
    fx_ptp_put64(in + 4u, UINT64_C(0x1122334455667788));
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(g_bridge.shared != NULL && g_bridge.hooked == 1u);

    /* 2. op=8 sub=0 out-of-pool allocation -> FX_PTP_INTEGRITY (L405) */
    g_return_outside = 1;
    fx_ptp_put32(in, 8u);
    fx_ptp_put32(in + 4u, 0u);
    fx_ptp_put32(in + 8u, 4096u);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_INTEGRITY);
    g_return_outside = 0;

    /* 3. op=8 sub=0/1/2 valid stage */
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    fx_ptp_put32(in, 8u);
    fx_ptp_put32(in + 4u, 1u);
    fx_ptp_put32(in + 8u, 0u);
    memset(in + 12u, 0xAB, 512u);
    for (uint32_t off = 0u; off < 4096u; off += 512u) {
        fx_ptp_put32(in + 8u, off);
        assert(fx_linux_request(in, 12u + 512u, out, &n) == FX_PTP_OK);
    }
    fx_ptp_put32(in, 8u);
    fx_ptp_put32(in + 4u, 2u);
    assert(fx_linux_request(in, 8u, out, &n) == FX_PTP_OK);
    assert(n == 16u);

    /* 4. op=8 when shutdown flag at shared+72 is set -> FX_PTP_CLOSED (L376-377) */
    atomic_store((_Atomic uint32_t *)(g_bridge.shared + 72), 1u);
    assert(fx_linux_request(in, 8u, out, &n) == FX_PTP_CLOSED);

    /* 5. op=2 when shutdown flag at shared+72 is set -> FX_PTP_CLOSED (L436) */
    fx_ptp_put32(in, 2u);
    memcpy(in + 4u, "echo hi", 7u);
    assert(fx_linux_request(in, 11u, out, &n) == FX_PTP_CLOSED);
    atomic_store((_Atomic uint32_t *)(g_bridge.shared + 72), 0u);

    /* 6. op=2 invalid lengths (0 and >900 -> L453) and embedded NUL (L456) */
    fx_ptp_put32(in, 2u);
    assert(fx_linux_request(in, 4u, out, &n) == FX_PTP_ARGUMENT);
    memset(in + 4u, 'A', 901u);
    assert(fx_linux_request(in, 905u, out, &n) == FX_PTP_ARGUMENT);
    in[4] = 'a'; in[5] = 0; in[6] = 'b';
    assert(fx_linux_request(in, 7u, out, &n) == FX_PTP_ARGUMENT);

    /* 7. op=7 typed bootstrap stage 4 (L444, L446, L450) latches launch_possible */
    fx_ptp_put32(in, 7u);
    fx_ptp_put32(in + 4u, 4u); /* stage_id == 4 */
    fx_ptp_put32(in + 8u, 1u); /* serial */
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(atomic_load(&g_bridge.launch_possible) == 1u);

    /* Release command_running (normally cleared on completion) and verify 2nd op=7 is rejected (L447-448) */
    atomic_store(&g_bridge.command_running, 0u);
    fx_ptp_put32(in + 8u, 2u);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_CLOSED);

    puts("LINUX_CLOSURE_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_lin_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(
                Path(td_str),
                'linux_closure',
                [
                    ROOT / 'src' / 'native_linux.c',
                    ROOT / 'src' / 'ptp.c',
                    ROOT / 'src' / 'transfers.c',
                    ROOT / 'src' / 'memory.c',
                ],
                harness,
                mode='asan',
                extra_cflags=['-DFX_PORT_DDR_MIN=0x1000ULL', '-DFX_PORT_DDR_MAX=0x0000ffffffff0000ULL'],
            )
            self.assertIn('LINUX_CLOSURE_PASS', out)

    def test_port_safe_format_glue_and_card_safe_format_closure(self) -> None:
        ensure_gcc_ready(self)
        gen_hdr = r'''
#ifndef CARD_PORT_GENERATED_DATA_H
#define CARD_PORT_GENERATED_DATA_H
#include <stdint.h>
void *sf_test_alloc(uint32_t bytes, uint32_t flags);
void sf_test_release(void *p);
uint32_t sf_test_dir_open(const char *path, int32_t *handle);
uint32_t sf_test_dir_next(int32_t handle, void *entry);
uint32_t sf_test_dir_close(int32_t handle);
uint32_t sf_test_unlink(const char *path);
uint32_t sf_test_rmdir(const char *path);
uint32_t sf_test_mkdir(const char *path);
uint32_t sf_test_setattr(const char *path, uint32_t attr);
#define FX_PORT_SF_ALLOC sf_test_alloc
#define FX_PORT_SF_RELEASE sf_test_release
#define FX_PORT_SF_DIR_OPEN sf_test_dir_open
#define FX_PORT_SF_DIR_NEXT sf_test_dir_next
#define FX_PORT_SF_DIR_CLOSE sf_test_dir_close
#define FX_PORT_SF_UNLINK sf_test_unlink
#define FX_PORT_SF_RMDIR sf_test_rmdir
#define FX_PORT_SF_MKDIR sf_test_mkdir
#define FX_PORT_SF_SETATTR sf_test_setattr
#define FX_PORT_SF_MEDIA_DIRS { "A:\\DCIM", "A:\\PRIVATE" }
#define FX_PORT_SF_BOOT_DRIVE 'A'
#endif
'''
        harness = r'''
#include "fenestra_safe_format.h"
#include "fenestra_port_services.h"
#include "card_port_generated_data.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern int fx_card_port_safe_format(const char *drive, uint32_t *status_out);

static int g_enabled = 1;
static int g_unlinked = 0;
static int g_has_jpg = 1;
static int g_dir_idx = 0;

int fx_port_safe_format_enabled(void) { return g_enabled; }
void *sf_test_alloc(uint32_t bytes, uint32_t flags) { (void)flags; return malloc(bytes); }
void sf_test_release(void *p) { free(p); }
uint32_t sf_test_dir_open(const char *path, int32_t *handle) {
    if (strcmp(path, "A:\\FENESTRA") == 0) { *handle = 2; return 0u; }
    if (strcmp(path, "A:\\DCIM") == 0) { *handle = 1; g_dir_idx = 0; return 0u; }
    return FX_SAFE_FORMAT_MISSING;
}
uint32_t sf_test_dir_next(int32_t handle, void *entry) {
    if (handle != 1 || !g_has_jpg || g_dir_idx > 0) return FX_SAFE_FORMAT_DIR_END;
    g_dir_idx++;
    uint8_t *raw = (uint8_t *)entry;
    memset(raw, 0, 0x220u);
    memcpy(raw, "DSC_0001.JPG", 12u);
    return 0u;
}
uint32_t sf_test_dir_close(int32_t handle) { (void)handle; return 0u; }
uint32_t sf_test_unlink(const char *path) {
    assert(strstr(path, "FENESTRA") == NULL);
    assert(strstr(path, "SAPPLED") == NULL);
    g_has_jpg = 0;
    g_unlinked++;
    return 0u;
}
uint32_t sf_test_rmdir(const char *path) { (void)path; return 0u; }
uint32_t sf_test_mkdir(const char *path) { (void)path; return 0u; }
uint32_t sf_test_setattr(const char *path, uint32_t attr) { (void)path; (void)attr; return 0u; }

static const char *const g_sf_media_dirs[] = FX_PORT_SF_MEDIA_DIRS;
static const FxPortSafeFormatSpec g_sf_spec = {
    .allocate = (uintptr_t)sf_test_alloc, .release = (uintptr_t)sf_test_release,
    .dir_open = (uintptr_t)sf_test_dir_open, .dir_next = (uintptr_t)sf_test_dir_next,
    .dir_close = (uintptr_t)sf_test_dir_close, .unlink = (uintptr_t)sf_test_unlink,
    .rmdir = (uintptr_t)sf_test_rmdir, .mkdir = (uintptr_t)sf_test_mkdir,
    .setattr = (uintptr_t)sf_test_setattr,
    .media_dirs = g_sf_media_dirs, .media_dir_count = 2u,
    .boot_drive = (uint32_t)(uint8_t)FX_PORT_SF_BOOT_DRIVE,
};
static const FxPortServicesV4 g_sf_svc = {
    .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_sf_svc), .safe_format = &g_sf_spec,
};
const FxPortServicesV4 *fx_core_services(void) { return &g_sf_svc; }

int main(void) {
    const char *dirs[2] = {"A:\\DCIM", "A:\\PRIVATE"};
    assert(fx_safe_format_path_allowed("A:\\DCIM\\100NCZ_8\\DSC_0001.JPG", dirs, 2u) == 1);
    assert(fx_safe_format_path_allowed("A:\\FENESTRA\\loader.wlm", dirs, 2u) == 0);
    assert(fx_safe_format_path_allowed("A:\\SAPPLED.BIN", dirs, 2u) == 0);
    assert(fx_safe_format_path_allowed("A:\\DCIM\\..\\FENESTRA\\x", dirs, 2u) == 0);
    assert(fx_safe_format_path_allowed("B:\\DCIM\\1.JPG", dirs, 2u) == 0);

    /* Non-boot drive passes through (returns 0 = not intercepted) */
    uint32_t st = 99u;
    assert(fx_card_port_safe_format("B:", &st) == 0);

    /* Disabled flag passes through */
    g_enabled = 0;
    assert(fx_card_port_safe_format("A:", &st) == 0);

    /* Enabled boot drive intercepts and wipes media only */
    g_enabled = 1;
    st = 99u;
    assert(fx_card_port_safe_format("A:", &st) == 1);
    assert(st == 0u && g_unlinked == 1);

    puts("PORT_SAFE_FORMAT_CLOSURE_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_sf_', dir=TMP_ROOT) as td_str:
            td = Path(td_str)
            (td / 'card_port_generated_data.h').write_text(gen_hdr, encoding='utf-8', newline='\n')
            out = _build_and_run(
                td,
                'port_safe_format_closure',
                [
                    ROOT / 'src' / 'platform' / 'common' / 'port_safe_format_glue.c',
                    ROOT / 'src' / 'card_safe_format.c',
                    ROOT / 'src' / 'memory.c',
                ],
                harness,
                mode='asan',
                extra_inc=[td],
            )
            self.assertIn('PORT_SAFE_FORMAT_CLOSURE_PASS', out)

    def test_core_runtime_init_rejects_wrong_services_abi_m02(self) -> None:
        ensure_gcc_ready(self)
        harness = r'''
#include "fenestra_core_runtime.h"
#include "fenestra_port_services.h"
#include "fenestra_extensions.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

FxExtensionDomain *fx_native_extensions(FxPlatformOwner *o) { (void)o; return 0; }

static void *t_alloc(uint32_t n, uint32_t f) { (void)f; return calloc(1u, n ? n : 1u); }
static void t_free(void *p) { free(p); }
static void t_fault(FxPlatformOwner *o, FxResult e) { (void)o; (void)e; }
static uint32_t t_loaded(const char *id) { (void)id; return 0u; }
static FxResult t_apps(void) { return FX_OK; }
static FxResult t_ui(FxPlatformOwner *o) { (void)o; return FX_OK; }
static FxPortServicesV4 make_svc(uint32_t abi) {
    FxPortServicesV4 s;
    memset(&s, 0, sizeof(s));
    s.abi = abi;
    s.bytes = (uint32_t)sizeof(s);
    s.callbacks.allocate = t_alloc;
    s.callbacks.release = t_free;
    s.callbacks.module_fault = t_fault;
    s.callbacks.module_loaded = t_loaded;
    s.callbacks.apps_flush_native = t_apps;
    s.callbacks.ui_flush_owner = t_ui;
    return s;
}
int main(void) {
    FxPortServicesV4 bad1 = make_svc(1u);
    FxPortServicesV4 bad2 = make_svc(FX_PORT_SERVICES_ABI + 1u);
    FxPortServicesV4 good = make_svc(FX_PORT_SERVICES_ABI);
    assert(fx_core_runtime_init(&bad1) == FX_ARGUMENT);
    assert(fx_core_runtime_init(&bad2) == FX_ARGUMENT);
    assert(fx_core_runtime_init(&good) == FX_OK);
    FxCoreRuntime *rt = fx_core_runtime_ensure(&good);
    assert(rt != NULL);
    fx_core_runtime_release(rt);
    puts("CORE_RUNTIME_ABI_M02_PASS");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(prefix='fx_s4_m02_', dir=TMP_ROOT) as td_str:
            out = _build_and_run(
                Path(td_str),
                'core_rt_m02',
                [
                    ROOT / 'src' / 'core_runtime.c',
                    ROOT / 'src' / 'platform.c',
                    ROOT / 'src' / 'platform_bindings.c',
                    ROOT / 'src' / 'platform_ui_store.c',
                    ROOT / 'src' / 'platform_ui_snapshot.c',
                    ROOT / 'src' / 'platform_ui_events.c',
                    ROOT / 'src' / 'binding_store.c',
                    ROOT / 'src' / 'module_bus.c',
                    ROOT / 'src' / 'module_manager.c',
                    ROOT / 'src' / 'services.c',
                    ROOT / 'src' / 'text_regions.c',
                    ROOT / 'src' / 'ui_document.c',
                    ROOT / 'src' / 'module.c',
                    ROOT / 'src' / 'runtime.c',
                    ROOT / 'src' / 'slot_pool.c',
                    ROOT / 'src' / 'extensions.c',
                    ROOT / 'src' / 'extensions_providers.c',
                    ROOT / 'src' / 'extensions_streams.c',
                    ROOT / 'src' / 'accounting.c',
                    ROOT / 'src' / 'observation.c',
                    ROOT / 'src' / 'ptp.c',
                    ROOT / 'src' / 'native_call.c',
                    ROOT / 'src' / 'stream.c',
                    ROOT / 'src' / 'frame_broker.c',
                    ROOT / 'src' / 'overlay_service.c',
                    ROOT / 'src' / 'overlay_file.c',
                    ROOT / 'src' / 'overlay_bulk.c',
                    ROOT / 'src' / 'overlay_ranges.c',
                    ROOT / 'src' / 'overlay.c',
                    ROOT / 'src' / 'hud.c',
                    ROOT / 'src' / 'sha256.c',
                    ROOT / 'src' / 'memory.c',
                ],
                harness,
                mode='asan',
            )
            self.assertIn('CORE_RUNTIME_ABI_M02_PASS', out)


if __name__ == '__main__':
    unittest.main()
