"""Regression & TSan/ASan/UBSan concurrency tests for Wave 7D FxFrameBroker v2 (R360, R15-06, R260-261)."""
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

ROOT = Path(__file__).resolve().parent.parent


def _run_host_c(tc: unittest.TestCase, sources: list[str], code: str) -> str:
    cc = shutil.which('clang') or shutil.which('gcc')
    if not cc:
        if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
            tc.fail('host C compiler unavailable')
        tc.skipTest('host C compiler unavailable')
    tmp_root = os.environ.get('FENESTRA_TMP_DIR') or None
    if tmp_root:
        Path(tmp_root).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='fenestra-fbv2-', dir=tmp_root) as tmp:
        td = Path(tmp)
        src = td / 'fb_v2_driver.c'
        exe = td / ('fb_v2_driver.exe' if os.name == 'nt' else 'fb_v2_driver')
        src.write_text(code, encoding='utf-8', newline='\n')
        san_flags = []
        if 'clang' in Path(cc).name.lower():
            san_flags = ['-fsanitize=undefined', '-fsanitize-trap=undefined']
        cmd = [
            cc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
            '-D_CRT_SECURE_NO_WARNINGS',
            *san_flags,
            '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
            str(src), *[str(ROOT / s) for s in sources],
            '-o', str(exe),
        ]
        comp = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
        if comp.returncode != 0:
            raise AssertionError(f'C compile failed ({comp.returncode}):\n{comp.stdout}\n{comp.stderr}')
        run = subprocess.run([str(exe)], cwd=ROOT, capture_output=True, text=True, timeout=60)
        if run.returncode != 0:
            raise AssertionError(f'C test failed ({run.returncode}):\nstdout={run.stdout}\nstderr={run.stderr}')
        return run.stdout


def _compile_run_native(folder: Path, name: str, code: str, sanitizer: str) -> subprocess.CompletedProcess[str]:
    hpath = folder / f'{name}.c'
    hpath.write_text(code, encoding='utf-8', newline='\n')
    exe = folder / f'{name}.elf'
    if sanitizer == 'tsan':
        sflags = ['-fsanitize=thread', '-O1', '-g', '-fno-omit-frame-pointer']
    else:
        sflags = ['-fsanitize=address,undefined', '-fno-sanitize-recover=all', '-O1', '-g', '-fno-omit-frame-pointer']
    cmd = [
        'gcc', '-std=c11', '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow', '-pthread',
        *sflags,
        '-I', to_runner_path(ROOT / 'include'),
        '-I', to_runner_path(ROOT / 'src'),
        to_runner_path(hpath),
        to_runner_path(ROOT / 'src/frame_broker.c'),
        to_runner_path(ROOT / 'src/memory.c'),
        '-o', to_runner_path(exe),
    ]
    comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
    if comp.returncode != 0:
        raise AssertionError(f'{name} ({sanitizer}) compile failed:\n{comp.stdout}\n{comp.stderr}')
    prefix = tsan_exec_prefix() if sanitizer == 'tsan' else asan_exec_prefix()
    return run_cmd([*prefix, to_runner_path(exe)], capture_output=True, text=True, timeout=120)


FUNCTIONAL_HARNESS = r'''
#include "fenestra_frame_broker.h"
#include "fenestra_version.h"
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

_Static_assert(FX_FRAME_BROKER_ABI == 2u, "FxFrameBroker v2 ABI");
_Static_assert(FX_FRAME_BROKER_ABI_VER == 2u, "fenestra_version.h matches v2 ABI");
_Static_assert(offsetof(FxFrameSlot, leases) == 128u, "FxFrameSlot leases cache-line alignment");
_Static_assert(sizeof(FxFrameSlot) == 384u, "FxFrameSlot 6-cache-line layout");
_Static_assert(sizeof(FxFrameConsumer) == 64u, "FxFrameConsumer cache-line layout");
_Static_assert(sizeof(FxFrameLease) == 96u, "FxFrameLease v2 layout");
_Static_assert(sizeof(FxFrameBroker) == 25728u, "FxFrameBroker v2 layout");

static FxFrameDescriptor make_desc(uint64_t addr, uint64_t tag) {
    FxFrameDescriptor d;
    memset(&d, 0, sizeof(d));
    d.address = addr;
    d.bytes = 4096u;
    d.width = 64u;
    d.height = 64u;
    d.stride = 64u;
    d.format = 1u;
    d.user_tag = tag;
    return d;
}

int main(void) {
    static FxFrameBroker b;
    assert(fx_frame_broker_init(&b, 1u, 0x1234ULL) == FX_OK);
    FxFrameDescriptor d = make_desc(0x80001000ULL, 0xCAFEu);
    uint64_t seq = 0u;
    assert(fx_frame_broker_publish(&b, &d, &seq) == FX_OK && seq == 1u);

    /* 1. R15-06 lifted: 1,500 sequential acquire/release cycles on 1 idle published slot. */
    uint64_t prev_tok = 0u;
    for (uint32_t i = 0u; i < 1500u; ++i) {
        assert(fx_frame_broker_subscribe(&b, 0u, FX_FRAME_POLICY_ORDERED) == FX_OK);
        FxFrameLease l;
        assert(fx_frame_broker_acquire(&b, 0u, &l) == FX_OK);
        assert(l.slot == 0u && l.generation == 2u && l.desc.sequence == 1u);
        assert(l.lease_slot < FX_FRAME_BROKER_MAX_LEASES);
        assert(l.lease_token > prev_tok);
        prev_tok = l.lease_token;
        FxFrameLease copy = l;
        assert(fx_frame_broker_release(&b, &l) == FX_OK);
        assert(fx_frame_broker_release(&b, &copy) == FX_STALE);
        assert(fx_frame_broker_unsubscribe(&b, 0u) == FX_OK);
    }

    /* 2. 32 simultaneous active leases on 1 slot, 33rd rejected cleanly with FX_BUDGET,
     *    re-acquire reuses freed lease_slot without allowing stale token cross-release! */
    FxFrameLease active[FX_FRAME_BROKER_MAX_LEASES];
    for (uint32_t i = 0u; i < FX_FRAME_BROKER_MAX_LEASES; ++i) {
        assert(fx_frame_broker_subscribe(&b, 0u, FX_FRAME_POLICY_ORDERED) == FX_OK);
        assert(fx_frame_broker_acquire(&b, 0u, &active[i]) == FX_OK);
        assert(fx_frame_broker_unsubscribe(&b, 0u) == FX_OK);
    }
    /* All 32 concurrent cells occupied -> 33rd fails FX_BUDGET and publish fails FX_BUSY. */
    assert(fx_frame_broker_subscribe(&b, 1u, FX_FRAME_POLICY_ORDERED) == FX_OK);
    FxFrameLease extra;
    assert(fx_frame_broker_acquire(&b, 1u, &extra) == FX_BUDGET);
    assert(fx_frame_broker_publish(&b, &d, &seq) == FX_BUSY);

    /* Free lease #17, acquire #33 into lease_slot 17, stale copy of #17 MUST fail FX_STALE! */
    FxFrameLease stale17 = active[17];
    uint32_t freed_cell = active[17].lease_slot;
    assert(fx_frame_broker_release(&b, &active[17]) == FX_OK);
    assert(fx_frame_broker_acquire(&b, 1u, &extra) == FX_OK);
    assert(extra.lease_slot == freed_cell);
    assert(extra.lease_token != stale17.lease_token);
    assert(fx_frame_broker_release(&b, &stale17) == FX_STALE);
    assert(fx_frame_broker_release(&b, &extra) == FX_OK);
    for (uint32_t i = 0u; i < FX_FRAME_BROKER_MAX_LEASES; ++i) {
        if (i == 17u) continue;
        assert(fx_frame_broker_release(&b, &active[i]) == FX_OK);
    }
    assert(fx_frame_broker_unsubscribe(&b, 1u) == FX_OK);

    /* 3. R360: 62-bit monotonic generation surpasses old 30-bit wrap (0x3fffffff) and never wraps at 2^62-1. */
    uint64_t high_gen = (UINT64_C(1) << 30u) + UINT64_C(7);
    atomic_store(&b.slots[0].gen_state, (high_gen << 2u) | 2u); /* SLOT_PUBLISHED */
    assert(fx_frame_broker_publish(&b, &d, &seq) == FX_OK);
    assert(fx_frame_broker_subscribe(&b, 2u, FX_FRAME_POLICY_LATEST) == FX_OK);
    FxFrameLease hi_l;
    assert(fx_frame_broker_acquire(&b, 2u, &hi_l) == FX_OK);
    assert(hi_l.generation == high_gen + 1u);
    FxFrameLease low_forged = hi_l;
    low_forged.generation = 1u;
    assert(fx_frame_broker_release(&b, &low_forged) == FX_STALE);
    assert(fx_frame_broker_release(&b, &hi_l) == FX_OK);

    /* Exhaust 62-bit generation ceiling: must fail closed with FX_BUDGET, never wrap to 1. */
    uint64_t max_gen = (UINT64_C(1) << 62u) - UINT64_C(1);
    atomic_store(&b.slots[0].gen_state, (max_gen << 2u) | 2u);
    assert(fx_frame_broker_publish(&b, &d, &seq) == FX_BUDGET);
    assert((atomic_load(&b.slots[0].gen_state) >> 2u) == max_gen);

    /* Restore valid generation and test next_lease_token ceiling (never wraps to 0 or 1). */
    atomic_store(&b.slots[0].gen_state, (UINT64_C(100) << 2u) | 2u);
    atomic_store(&b.next_lease_token, UINT64_MAX - 2u);
    assert(fx_frame_broker_publish(&b, &d, &seq) == FX_OK);
    FxFrameLease last_tok;
    assert(fx_frame_broker_acquire(&b, 2u, &last_tok) == FX_OK);
    assert(last_tok.lease_token == UINT64_MAX - 1u);
    assert(fx_frame_broker_subscribe(&b, 3u, FX_FRAME_POLICY_LATEST) == FX_OK);
    FxFrameLease over_tok;
    assert(fx_frame_broker_acquire(&b, 3u, &over_tok) == FX_BUDGET);
    assert(fx_frame_broker_release(&b, &last_tok) == FX_OK);

    /* 4. Non-blocking acquire_busy gates concurrent acquire() and unsubscribe() with FX_BUSY. */
    atomic_store(&b.consumers[2].acquire_busy, 1u);
    assert(fx_frame_broker_acquire(&b, 2u, &over_tok) == FX_BUSY);
    assert(fx_frame_broker_unsubscribe(&b, 2u) == FX_BUSY);
    assert((atomic_load(&b.consumers[2].reg_state) & 3u) == 2u); /* restored READY */
    atomic_store(&b.consumers[2].acquire_busy, 0u);
    assert(fx_frame_broker_unsubscribe(&b, 2u) == FX_OK);
    assert(fx_frame_broker_unsubscribe(&b, 3u) == FX_OK);

    fx_frame_broker_close(&b);
    assert(fx_frame_broker_quiesced(&b) == 1);
    puts("FBV2_FUNC_OK");
    return 0;
}
'''


TSAN_TORTURE_HARNESS = r'''
#define _POSIX_C_SOURCE 200809L
#include "fenestra_frame_broker.h"
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static FxFrameBroker g_b1;
static _Atomic int g_prod1_done = 0;
static _Atomic uint32_t g_seen_seq[4096];
static _Atomic uint64_t g_r260_busy = 0u;
static _Atomic uint64_t g_r260_ok = 0u;
static _Atomic uint64_t g_r260_max_seq = 0u;

static void *r260_producer(void *arg) {
    (void)arg;
    for (uint32_t i = 1u; i <= 1500u; ++i) {
        FxFrameDescriptor d;
        memset(&d, 0, sizeof(d));
        d.address = UINT64_C(0x40000000) + (uint64_t)i * 64u;
        d.bytes = 4096u;
        d.user_tag = (uint64_t)i ^ UINT64_C(0x5A5AA5A5);
        uint64_t seq = 0u;
        FxResult r = fx_frame_broker_publish(&g_b1, &d, &seq);
        assert(r == FX_OK || r == FX_BUSY);
        if ((i & 7u) == 0u) sched_yield();
    }
    atomic_store_explicit(&g_prod1_done, 1, memory_order_release);
    return NULL;
}

static void *r260_shared_consumer(void *arg) {
    uint32_t cid = (uint32_t)(uintptr_t)arg;
    while (!atomic_load_explicit(&g_prod1_done, memory_order_acquire)) {
        FxFrameLease l;
        FxResult r = fx_frame_broker_acquire(&g_b1, cid, &l);
        if (r == FX_BUSY) {
            atomic_fetch_add_explicit(&g_r260_busy, 1u, memory_order_relaxed);
            continue;
        }
        if (r == FX_EMPTY) {
            sched_yield();
            continue;
        }
        assert(r == FX_OK);
        assert(l.desc.sequence >= 1u && l.desc.sequence < 4096u);
        uint32_t prev = atomic_fetch_add_explicit(&g_seen_seq[l.desc.sequence], 1u, memory_order_relaxed);
        assert(prev == 0u); /* ZERO duplicate leases on same consumer_id! */
        uint64_t expected_idx = (l.desc.address - UINT64_C(0x40000000)) / 64u;
        assert(l.desc.user_tag == (expected_idx ^ UINT64_C(0x5A5AA5A5)));
        atomic_fetch_add_explicit(&g_r260_ok, 1u, memory_order_relaxed);
        uint64_t cur_max = atomic_load_explicit(&g_r260_max_seq, memory_order_relaxed);
        while (l.desc.sequence > cur_max &&
               !atomic_compare_exchange_weak_explicit(&g_r260_max_seq, &cur_max, l.desc.sequence,
                                                      memory_order_relaxed, memory_order_relaxed)) {
        }
        assert(fx_frame_broker_release(&g_b1, &l) == FX_OK);
    }
    return NULL;
}

/* Scenario 2: Eviction vs 6 consumers + unsubscribe/subscribe churn under TSan. */
static FxFrameBroker g_b2;
static _Atomic int g_prod2_done = 0;
static _Atomic uint64_t g_b2_acquired = 0u;
static _Atomic uint64_t g_b2_unsub_busy = 0u;

static void *evict_producer(void *arg) {
    (void)arg;
    for (uint32_t i = 1u; i <= 3000u; ++i) {
        FxFrameDescriptor d;
        memset(&d, 0, sizeof(d));
        d.address = UINT64_C(0x50000000) + (uint64_t)i * 128u;
        d.bytes = 8192u;
        d.user_tag = (uint64_t)i ^ UINT64_C(0xDEADBEEFCAFEBABE);
        uint64_t seq = 0u;
        FxResult r = fx_frame_broker_publish(&g_b2, &d, &seq);
        assert(r == FX_OK || r == FX_BUSY);
        if ((i & 15u) == 0u) sched_yield();
    }
    atomic_store_explicit(&g_prod2_done, 1, memory_order_release);
    return NULL;
}

static void *evict_consumer(void *arg) {
    uint32_t cid = (uint32_t)(uintptr_t)arg;
    while (!atomic_load_explicit(&g_prod2_done, memory_order_acquire)) {
        FxFrameLease l;
        FxResult r = fx_frame_broker_acquire(&g_b2, cid, &l);
        if (r == FX_OK) {
            uint64_t idx = (l.desc.address - UINT64_C(0x50000000)) / 128u;
            assert(l.desc.user_tag == (idx ^ UINT64_C(0xDEADBEEFCAFEBABE)));
            assert(l.desc.bytes == 8192u);
            atomic_fetch_add_explicit(&g_b2_acquired, 1u, memory_order_relaxed);
            assert(fx_frame_broker_release(&g_b2, &l) == FX_OK);
        } else {
            assert(r == FX_EMPTY || r == FX_BUSY || r == FX_STATE);
            sched_yield();
        }
    }
    return NULL;
}

static void *churn_unsub_thread(void *arg) {
    uint32_t cid = (uint32_t)(uintptr_t)arg;
    while (!atomic_load_explicit(&g_prod2_done, memory_order_acquire)) {
        FxResult ur = fx_frame_broker_unsubscribe(&g_b2, cid);
        if (ur == FX_BUSY) {
            atomic_fetch_add_explicit(&g_b2_unsub_busy, 1u, memory_order_relaxed);
        } else if (ur == FX_OK) {
            FxResult sr = fx_frame_broker_subscribe(&g_b2, cid, FX_FRAME_POLICY_LATEST);
            assert(sr == FX_OK || sr == FX_BUSY || sr == FX_STATE);
        }
        sched_yield();
    }
    return NULL;
}

int main(void) {
    /* Part A: R260-261 8 threads sharing consumer_id=0 (ORDERED) */
    assert(fx_frame_broker_init(&g_b1, 4u, 0x5555ULL) == FX_OK);
    assert(fx_frame_broker_subscribe(&g_b1, 0u, FX_FRAME_POLICY_ORDERED) == FX_OK);
    pthread_t prod1, cons1[8];
    assert(pthread_create(&prod1, NULL, r260_producer, NULL) == 0);
    for (int i = 0; i < 8; ++i)
        assert(pthread_create(&cons1[i], NULL, r260_shared_consumer, (void *)(uintptr_t)0u) == 0);
    pthread_join(prod1, NULL);
    for (int i = 0; i < 8; ++i)
        pthread_join(cons1[i], NULL);
    /* Drain any remaining frames cleanly. */
    FxFrameLease drain;
    while (fx_frame_broker_acquire(&g_b1, 0u, &drain) == FX_OK) {
        uint32_t prev = atomic_fetch_add_explicit(&g_seen_seq[drain.desc.sequence], 1u, memory_order_relaxed);
        assert(prev == 0u);
        atomic_fetch_add_explicit(&g_r260_ok, 1u, memory_order_relaxed);
        if (drain.desc.sequence > atomic_load(&g_r260_max_seq))
            atomic_store(&g_r260_max_seq, drain.desc.sequence);
        assert(fx_frame_broker_release(&g_b1, &drain) == FX_OK);
    }
    uint64_t ok1 = atomic_load(&g_r260_ok);
    uint64_t drop1 = atomic_load(&g_b1.consumers[0].dropped);
    uint64_t max1 = atomic_load(&g_r260_max_seq);
    assert(ok1 == atomic_load(&g_b1.consumers[0].acquired));
    assert(ok1 + drop1 == max1); /* ZERO dropped overcount! */
    fx_frame_broker_close(&g_b1);
    assert(fx_frame_broker_quiesced(&g_b1) == 1);

    /* Part B: 2-slot eviction vs 6 consumers + concurrent unsubscribe/subscribe churn on cid=5 */
    assert(fx_frame_broker_init(&g_b2, 2u, 0x6666ULL) == FX_OK);
    for (uint32_t c = 0u; c < 6u; ++c) {
        uint32_t pol = (c < 3u) ? FX_FRAME_POLICY_ORDERED : FX_FRAME_POLICY_LATEST;
        assert(fx_frame_broker_subscribe(&g_b2, c, pol) == FX_OK);
    }
    pthread_t prod2, cons2[6], churn;
    assert(pthread_create(&prod2, NULL, evict_producer, NULL) == 0);
    for (uint32_t c = 0u; c < 6u; ++c)
        assert(pthread_create(&cons2[c], NULL, evict_consumer, (void *)(uintptr_t)c) == 0);
    assert(pthread_create(&churn, NULL, churn_unsub_thread, (void *)(uintptr_t)5u) == 0);
    pthread_join(prod2, NULL);
    for (uint32_t c = 0u; c < 6u; ++c)
        pthread_join(cons2[c], NULL);
    pthread_join(churn, NULL);
    assert(atomic_load(&g_b2_acquired) > 0u);
    fx_frame_broker_close(&g_b2);
    assert(fx_frame_broker_quiesced(&g_b2) == 1);
    puts("FBV2_TSAN_OK");
    return 0;
}
'''


class FrameBrokerV2Tests(unittest.TestCase):
    def test_wave7d_v2_functional_r15_06_r360_r260_261(self) -> None:
        """Wave 7D functional contract: 1500 seq reuse, 32-concurrent cap, 62-bit gen, acquire_busy."""
        out = _run_host_c(self, ['src/frame_broker.c', 'src/memory.c'], FUNCTIONAL_HARNESS)
        self.assertIn('FBV2_FUNC_OK', out)

    def test_wave7d_v2_tsan_asan_eviction_shared_consumer_and_unsub_race(self) -> None:
        """Wave 7D TSan + ASan/UBSan torture: R260-261 8-thread consumer, 2-slot eviction, unsub churn."""
        ensure_tsan_ready(self)
        with tempfile.TemporaryDirectory(prefix='fenestra-fbv2-san-', dir=default_tmp_root()) as tmp:
            folder = Path(tmp)
            for san in ('asan', 'tsan'):
                r1 = _compile_run_native(folder, f'fbv2_func_{san}', FUNCTIONAL_HARNESS, san)
                self.assertEqual(r1.returncode, 0, f'func {san} failed:\n{r1.stdout}\n{r1.stderr}')
                self.assertIn('FBV2_FUNC_OK', r1.stdout)
                r2 = _compile_run_native(folder, f'fbv2_tsan_{san}', TSAN_TORTURE_HARNESS, san)
                self.assertEqual(r2.returncode, 0, f'torture {san} failed:\n{r2.stdout}\n{r2.stderr}')
                self.assertIn('FBV2_TSAN_OK', r2.stdout)


if __name__ == '__main__':
    unittest.main()
