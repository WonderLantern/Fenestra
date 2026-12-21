"""M2 differential model test: RTOS/Linux debug bridge quiescence, accounting, and signed tid.

Directly links real production src/native_rtos.c, src/native_linux.c, src/transfers.c,
src/accounting.c, src/ptp.c, src/memory.c, and src/sha256.c under ASan/UBSan, verifies
host/ptp_rtos.py signed task decoding, and runs 3 real-source positive-control mutants
for B5, A5-rtos, and A4.
"""
from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    run_cmd,
    to_runner_path,
)

ROOT = Path(__file__).resolve().parents[1]
TMP_ROOT = default_tmp_root()
sys.path.insert(0, str(ROOT / 'host'))

from ptp_rtos import RtosDebug  # noqa: E402

M2_HARNESS = r"""
#define _POSIX_C_SOURCE 200809L
#include "fenestra_native_rtos.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_display.h"
#include "fenestra_ptp.h"
#include "fenestra_accounting.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxPtp g_ptp;
static FxRtos g_rtos;
static FxLinuxBridge g_linux;
static uint8_t g_pool[4u * 1024u * 1024u] __attribute__((aligned(4096)));
static int32_t g_create_rc = -1;
static int32_t g_resume_rc = 0;
static FxRtos *get_rtos(void) { return &g_rtos; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static void cmd_stub(const char *c, char *p) { (void)c; (void)p; }
static int32_t fmt_stub(char *o, uint64_t n, const char *f, const void *ap) {
    (void)o; (void)n; (void)f; (void)ap; return 0;
}
static int32_t create_stub(const FxRtosNativeTask *t) { (void)t; return g_create_rc; }
static int32_t resume_stub(int32_t id) { (void)id; return g_resume_rc; }
static int32_t delay_stub(uint32_t ms) { (void)ms; return 0; }
static void *rtos_alloc_stub(uint32_t n, uint32_t a) { (void)a; return malloc(n ? n : 1u); }
static void rtos_free_stub(void *p) { free(p); }
static int32_t attr_stub(uint64_t a, uint32_t *o) { (void)a; (void)o; return 0; }
static int32_t prot_stub(uint64_t a, uint64_t b, uint32_t c) { (void)a; (void)b; (void)c; return 0; }
static void inv_stub(void) {}
const FxNativeRtosProfile fx_native_rtos_profile = {
    get_rtos, get_ptp, cmd_stub, fmt_stub, create_stub, resume_stub, delay_stub,
    rtos_alloc_stub, rtos_free_stub, attr_stub, prot_stub, inv_stub
};

static uint8_t g_ready = 1u;
static uint64_t g_pool_addr = 0u;
static uint32_t g_pool_size = sizeof(g_pool);
static _Atomic uintptr_t g_cb = 0u;
static uintptr_t g_queue = 0u;
static FxLinuxBridge *get_linux(void) { return &g_linux; }
static uint32_t rx_stub(uint32_t op, const uint8_t *p) { (void)op; (void)p; return 0u; }
static uint8_t *lx_alloc(uint32_t n) {
    static size_t bump = 0u;
    size_t aligned = (bump + 4095u) & ~(size_t)4095u;
    if (aligned + n > sizeof(g_pool)) return NULL;
    uint8_t *p = g_pool + aligned;
    bump = aligned + ((n + 4095u) & ~(size_t)4095u);
    return p;
}
static void lx_free(void *p) { (void)p; }
static int32_t lx_off(const void *p) { (void)p; return 0; }
static int32_t lx_lock(void *p) { (void)p; return 0; }
static int32_t lx_enq(uintptr_t q, const void *m, uint32_t f) { (void)q; (void)m; (void)f; return 0; }
static int32_t lx_notify(uintptr_t q) { (void)q; return 0; }
static FxNativeLinuxProfile g_linux_profile = {
    get_linux, get_ptp, &g_ready, &g_pool_addr, &g_pool_size, &g_cb, &g_queue,
    0u, 0u, sizeof(g_pool), "tok", rx_stub, lx_alloc, lx_free, lx_off, lx_lock, lx_lock, lx_enq, lx_notify,
    0x1234u, 0u
};
static FxNativeDisplayProfile g_disp_profile = {.ram_begin = 0u, .ram_end = UINT64_MAX};
const FxNativeDisplayProfile *fx_core_port_display(void) { return &g_disp_profile; }
const FxNativeLinuxProfile *fx_core_port_linux(void) { return &g_linux_profile; }
const FxNativeRtosProfile *fx_core_port_rtos(void) { return &fx_native_rtos_profile; }

static void *acct_alloc(void *ctx, uint32_t n) { (void)ctx; return malloc(n ? n : 1u); }
static void acct_free(void *ctx, void *p) { (void)ctx; free(p); }

int main(void) {
    uint8_t in[600] = {0}, out[128] = {0}; uint32_t n = 0u;

    /* B5 path 1: QUEUED (worker_busy==0) + fx_rtos_revoke() -> rejected=1, closed=0, quiesced=1 */
    memset(&g_rtos, 0, sizeof(g_rtos));
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    g_create_rc = 7; g_resume_rc = 0;
    fx_ptp_put32(in, 5u); fx_ptp_put32(in + 4, 0u); fx_ptp_put32(in + 8, 5000u);
    memcpy(in + 12, "hi", 2u);
    assert(fx_rtos_request(in, 14u, out, &n) == FX_PTP_OK);
    fx_rtos_revoke();
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_REVOKED);
    assert(atomic_load(&g_rtos.closed) == 0u && atomic_load(&g_rtos.rejected) == 1u);
    assert(fx_rtos_quiesced() == 1);

    /* B5 path 2: QUEUED + !p->enabled in fx_rtos_worker_step() -> rejected=1, closed=0, quiesced=1 */
    memset(&g_rtos, 0, sizeof(g_rtos));
    fx_ptp_enable(&g_ptp, 1);
    assert(fx_rtos_request(in, 14u, out, &n) == FX_PTP_OK);
    fx_ptp_enable(&g_ptp, 0);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_REVOKED);
    assert(atomic_load(&g_rtos.closed) == 0u && atomic_load(&g_rtos.rejected) == 1u);
    assert(fx_rtos_quiesced() == 1);

    /* B5 positive control: RUNNING + fx_rtos_revoke() -> closed=1, quiesced=0 */
    memset(&g_rtos, 0, sizeof(g_rtos));
    atomic_store(&g_rtos.worker_busy, 1u);
    atomic_store(&g_rtos.phase, FX_RTOS_RUNNING);
    fx_rtos_revoke();
    assert(atomic_load(&g_rtos.closed) == 1u && atomic_load(&g_rtos.rejected) == 0u);
    assert(fx_rtos_quiesced() == 0);

    /* A5-rtos: op=5 and op=11 must not dirty-write fields when disabled or ensure_worker_task fails */
    memset(&g_rtos, 0, sizeof(g_rtos));
    fx_ptp_enable(&g_ptp, 1);
    g_create_rc = -1;
    strcpy(g_rtos.command, "ORIG_CMD");
    g_rtos.address = 0x1111u; g_rtos.session = 0x2222u; g_rtos.generation = 99u;
    memcpy(in + 12, "DIRTY", 5u);
    assert(fx_rtos_request(in, 17u, out, &n) == FX_PTP_UNSUPPORTED);
    assert(strcmp(g_rtos.command, "ORIG_CMD") == 0 && g_rtos.session == 0x2222u && g_rtos.generation == 99u);
    fx_ptp_enable(&g_ptp, 0);
    assert(fx_rtos_request(in, 17u, out, &n) == FX_PTP_CLOSED);
    assert(strcmp(g_rtos.command, "ORIG_CMD") == 0);
    fx_ptp_enable(&g_ptp, 1);
    memset(in, 0, sizeof(in));
    fx_ptp_put32(in, FX_RTOS_OP_CALL_EXT);
    fx_ptp_put64(in + 4, UINT64_C(0xDEADBEEF));
    fx_ptp_put32(in + 12, 1000u);
    FxNativeCallFrame frame = {0};
    frame.abi = 1u; frame.bytes = sizeof(frame);
    memcpy(in + 16, &frame, sizeof(frame));
    assert(fx_rtos_request(in, 16u + (uint32_t)sizeof(frame), out, &n) == FX_PTP_UNSUPPORTED);
    assert(g_rtos.address == 0x1111u && g_rtos.session == 0x2222u && g_rtos.generation == 99u);

    /* Emit raw op=4 packet with negative tid=-7 for Python check */
    g_rtos.task = -7;
    memset(in, 0, 16);
    fx_ptp_put32(in, 4u);
    assert(fx_rtos_request(in, 4u, out, &n) == FX_PTP_OK && n == 64u);
    printf("RAW_OP4_HEX:");
    for (uint32_t i = 0; i < 64u; ++i) printf("%02x", out[i]);
    putchar('\n');

    /* A4: accounting conservation across alloc -> realloc -> op=6 -> op=1 new nonce */
    memset(&g_linux, 0, sizeof(g_linux));
    g_pool_addr = (uint64_t)(uintptr_t)g_pool;
    g_linux_profile.pool = g_pool_addr;
    g_linux_profile.queue_block_end = g_pool_addr + sizeof(g_pool);
    atomic_store(&g_cb, (uintptr_t)rx_stub);
    g_linux.hooked = 1u;
    FxAccountState acct;
    assert(fx_account_init(&acct, 1u, 1u, (FxIndexMemory){0, acct_alloc, acct_free}) == FX_OK);
    FxAccountRow *row = NULL;
    assert(fx_account_get(&acct, "linux.stage", FX_ACCOUNT_MANAGED, 0u, &row) == FX_OK);
    fx_linux_account(&g_linux, fx_account_observer(row));
    fx_ptp_enable(&g_ptp, 1);

    fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4, UINT64_C(0x1111));
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    uint64_t base_used = atomic_load(&row->used);
    uint64_t base_ret = atomic_load(&row->retained);

    fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4, 0u); fx_ptp_put32(in + 8, 4096u);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(atomic_load(&row->used) == base_used + 8192u);
    assert(atomic_load(&row->retained) == base_ret + 8192u);

    fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4, 0u); fx_ptp_put32(in + 8, 4096u);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(atomic_load(&row->used) == base_used + 8192u);
    assert(atomic_load(&row->retained) == base_ret + 8192u);

    fx_ptp_put32(in, 6u);
    assert(fx_linux_request(in, 4u, out, &n) == FX_PTP_OK);
    assert(atomic_load(&row->used) == base_used);
    assert(atomic_load(&row->retained) == base_ret);

    fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4, UINT64_C(0x2222));
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4, 0u); fx_ptp_put32(in + 8, 4096u);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(g_linux.stage_raw != NULL);
    fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4, UINT64_C(0x3333));
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(g_linux.stage_raw == NULL && fx_linux_quiesced() == 1);
    assert(atomic_load(&row->used) == base_used && atomic_load(&row->retained) == base_ret);

    /* F-08: even if command_running==1 during reclaim and shared+72==0, op=1 must reject
     * starting a new nonce while stage_raw is still non-NULL. */
    fx_ptp_put32(in, 8u); fx_ptp_put32(in + 4, 0u); fx_ptp_put32(in + 8, 4096u);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(g_linux.stage_raw != NULL);
    atomic_store_explicit(&g_linux.command_running, 1u, memory_order_seq_cst);
    fx_ptp_put32(in, 1u); fx_ptp_put64(in + 4, UINT64_C(0x4444));
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_BUSY);
    atomic_store_explicit(&g_linux.command_running, 0u, memory_order_seq_cst);
    assert(fx_linux_request(in, 12u, out, &n) == FX_PTP_OK);
    assert(g_linux.stage_raw == NULL && fx_linux_quiesced() == 1);
    assert(atomic_load(&row->used) == base_used && atomic_load(&row->retained) == base_ret);

    /* B5 path 3: RTOS_PHASE_STARTING (via worker_step) + !p->enabled must quiesce cleanly. */
    memset(&g_rtos, 0, sizeof(g_rtos));
    g_create_rc = 7;
    atomic_store(&g_ptp.enabled, 1u);
    fx_ptp_put32(in, 5u); fx_ptp_put32(in + 4, 0u); fx_ptp_put32(in + 8, 100u);
    memcpy(in + 12, "hi", 2u);
    assert(fx_rtos_request(in, 14u, out, &n) == FX_PTP_OK);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_QUEUED);
    atomic_store(&g_ptp.enabled, 0u);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_REVOKED &&
           atomic_load(&g_rtos.rejected) == 1u &&
           atomic_load(&g_rtos.closed) == 0u &&
           fx_rtos_quiesced() == 1);

    /* A5-rtos: op=11 (CALL_EXT) with ensure_worker_task() failure must not dirty ext_call/session/generation. */
    memset(&g_rtos, 0, sizeof(g_rtos));
    atomic_store(&g_ptp.enabled, 1u);
    g_create_rc = -9;
    uint8_t ext_in[128] = {0};
    fx_ptp_put32(ext_in, 11u);
    fx_ptp_put32(ext_in + 4, 0u);
    fx_ptp_put32(ext_in + 8, 100u);
    fx_ptp_put64(ext_in + 12, UINT64_C(0x40100000));
    assert(fx_rtos_request(ext_in, 12u + 560u, out, &n) != FX_PTP_OK);
    assert(g_rtos.session == 0u && g_rtos.generation == 0u);
    g_create_rc = 7;

    puts("M2_MODEL_OK");
    return 0;
}
"""


def _m2_sources(overrides: dict[str, Path] | None = None) -> list[Path]:
    rels = [
        'src/native_rtos.c', 'src/native_linux.c', 'src/transfers.c',
        'src/accounting.c', 'src/ptp.c', 'src/memory.c', 'src/sha256.c',
    ]
    ov = overrides or {}
    return [ov.get(r, ROOT / r) for r in rels]


def _build_run(folder: Path, name: str, srcs: list[Path]):
    hp = folder / f'{name}.c'
    hp.write_text(M2_HARNESS, encoding='utf-8', newline='\n')
    exe = folder / name
    comp = run_cmd([
        'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror', '-pthread',
        '-fsanitize=address,undefined', '-fno-omit-frame-pointer', '-DFX_UNIVERSAL_CORE=1',
        '-I', to_runner_path(ROOT / 'include'), '-I', to_runner_path(ROOT / 'src'),
        to_runner_path(hp), *(to_runner_path(s) for s in srcs), '-o', to_runner_path(exe),
    ], capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} compile failed:\n{comp.stdout}\n{comp.stderr}')
    env_p = ['env', 'ASAN_OPTIONS=detect_leaks=0:halt_on_error=1', 'UBSAN_OPTIONS=print_stacktrace=1:halt_on_error=1']
    return run_cmd([*env_p, to_runner_path(exe)], capture_output=True, text=True, timeout=60)


class ModelDebugBridgesTests(unittest.TestCase):
    def setUp(self) -> None:
        ensure_gcc_ready(self)

    def test_m2_green_signed_tid_and_mutants(self) -> None:
        with tempfile.TemporaryDirectory(prefix='fx-m2-', dir=TMP_ROOT) as td:
            folder = Path(td)
            res = _build_run(folder, 'm2_green', _m2_sources())
            self.assertEqual(res.returncode, 0, f'M2 failed:\n{res.stdout}\n{res.stderr}')
            self.assertIn('M2_MODEL_OK', res.stdout)

            raw_hex = next(ln.split(':', 1)[1].strip() for ln in res.stdout.splitlines() if ln.startswith('RAW_OP4_HEX:'))

            class _FakeDebug(RtosDebug):
                def __init__(self, raw: bytes):
                    self._raw = raw

                def request(self, op: int, data: bytes = b'') -> bytes:
                    assert op == 4
                    return self._raw

            st = _FakeDebug(bytes.fromhex(raw_hex)).job_status()
            self.assertEqual(st['task'], -7)

            # Mutant 1: B5 regression - revoke() on QUEUED sets closed=1
            rtos_txt = (ROOT / 'src/native_rtos.c').read_text(encoding='utf-8')
            old_b5 = 'int pre_native=(phase==FX_RTOS_QUEUED || phase==RTOS_PHASE_STARTING);'
            self.assertIn(old_b5, rtos_txt)
            m_rtos1 = folder / 'native_rtos_mut_b5.c'
            m_rtos1.write_text(rtos_txt.replace(old_b5, 'int pre_native=0;', 1), encoding='utf-8', newline='\n')
            r1 = _build_run(folder, 'm2_mut_b5', _m2_sources({'src/native_rtos.c': m_rtos1}))
            self.assertNotEqual(r1.returncode, 0, 'Mutant 1 (B5 closed=1) unexpectedly passed!')

            # Mutant 2: A5-rtos regression - dirty-write command before ensure_worker_task()
            old_a5 = '    if(kind==0u) {\n        if(!bytes || bytes>=sizeof(s->command))return FX_PTP_ARGUMENT;\n    } else {'
            self.assertIn(old_a5, rtos_txt)
            m_rtos2 = folder / 'native_rtos_mut_a5.c'
            m_rtos2.write_text(
                rtos_txt.replace(
                    old_a5,
                    '    if(kind==0u) {\n        if(!bytes || bytes>=sizeof(s->command))return FX_PTP_ARGUMENT;\n        memcpy(s->command,in,bytes);s->command[bytes]=0;\n    } else {',
                    1,
                ),
                encoding='utf-8', newline='\n',
            )
            r2 = _build_run(folder, 'm2_mut_a5', _m2_sources({'src/native_rtos.c': m_rtos2}))
            self.assertNotEqual(r2.returncode, 0, 'Mutant 2 (A5 dirty write) unexpectedly passed!')

            # Mutant 3: A4 regression - reclaim_stage_if_quiesced uses FX_ALLOC_FREE_PENDING
            lx_txt = (ROOT / 'src/native_linux.c').read_text(encoding='utf-8')
            old_a4 = 'fx_allocation_observe(s->observer,old_span,FX_ALLOC_FREE_PUBLISHED);'
            self.assertIn(old_a4, lx_txt)
            m_lx = folder / 'native_linux_mut_a4.c'
            m_lx.write_text(
                lx_txt.replace(old_a4, 'fx_allocation_observe(s->observer,old_span,FX_ALLOC_FREE_PENDING);', 1),
                encoding='utf-8', newline='\n',
            )
            r3 = _build_run(folder, 'm2_mut_a4', _m2_sources({'src/native_linux.c': m_lx}))
            self.assertNotEqual(r3.returncode, 0, 'Mutant 3 (A4 retained leak) unexpectedly passed!')

            # Mutant 4: B5 path 3 regression - worker_step skips !p->enabled pre-native revoke
            old_b5_ws = 'if(phase==FX_RTOS_QUEUED && !p->enabled && !was_closed)'
            if old_b5_ws in rtos_txt:
                m_rtos3 = folder / 'native_rtos_mut_b5_ws.c'
                m_rtos3.write_text(rtos_txt.replace(old_b5_ws, 'if(0)', 1), encoding='utf-8', newline='\n')
                r4 = _build_run(folder, 'm2_mut_b5_ws', _m2_sources({'src/native_rtos.c': m_rtos3}))
                self.assertNotEqual(r4.returncode, 0, 'Mutant 4 (B5 worker_step) unexpectedly passed!')

            # Mutant 5: A5-rtos op=11 dirty-write regression - write session/generation before ensure_worker_task()
            old_op11 = '    if(op==FX_RTOS_OP_CALL_EXT) {'
            if old_op11 in rtos_txt:
                m_rtos4 = folder / 'native_rtos_mut_op11.c'
                m_rtos4.write_text(
                    rtos_txt.replace(
                        old_op11,
                        '    if(op==FX_RTOS_OP_CALL_EXT) { s->session=99u; s->generation=99u;',
                        1,
                    ),
                    encoding='utf-8', newline='\n',
                )
                r5 = _build_run(folder, 'm2_mut_op11', _m2_sources({'src/native_rtos.c': m_rtos4}))
                self.assertNotEqual(r5.returncode, 0, 'Mutant 5 (A5 op=11 dirty write) unexpectedly passed!')


if __name__ == '__main__':
    unittest.main()
