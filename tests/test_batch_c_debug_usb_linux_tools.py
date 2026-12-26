"""Batch C verification: Domain 6 (SL-23, SL-24, SL-31, SL-33, SL-34, SL-35, SL-36)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / 'host', ROOT / 'tests'):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _native_runner import default_tmp_root, ensure_gcc_ready, run_cmd, to_runner_path  # noqa: E402

import file_io  # noqa: E402
import linux_debug  # noqa: E402
import linux_session  # noqa: E402
import locate_profile  # noqa: E402
import module_header  # noqa: E402
import module_manifest  # noqa: E402
import nor_file  # noqa: E402
import ptp_client  # noqa: E402
import ptp_contract  # noqa: E402
import ptp_event_trace  # noqa: E402
import ptp_frame_sample  # noqa: E402
import ptp_observe  # noqa: E402
import ptp_pipe_protocol  # noqa: E402
import ptp_rtos  # noqa: E402
import ptp_sensor_trace  # noqa: E402
import ptp_transport  # noqa: E402
import ptp_usb  # noqa: E402
import ptp_wpd  # noqa: E402
import zplugin  # noqa: E402


def _compiler() -> str:
    for name in ('clang', 'gcc', 'cc'):
        found = shutil.which(name)
        if found:
            return found
    if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
        raise AssertionError('C host compiler required')
    raise unittest.SkipTest('C host compiler required')


def _compile_and_run(test: unittest.TestCase, prefix: str, sources: list[str], harness_c: str,
                     extra_includes: list[str] | None = None,
                     extra_flags: list[str] | None = None) -> str:
    cc = _compiler()
    with tempfile.TemporaryDirectory(prefix=prefix) as tmp:
        td = Path(tmp)
        src = td / 'harness.c'
        src.write_text(harness_c, encoding='utf-8')
        exe = td / ('harness.exe' if os.name == 'nt' else 'harness')
        inc = ['-I', str(ROOT / 'include'), '-I', str(ROOT / 'src')]
        for d in (extra_includes or []):
            inc += ['-I', str(ROOT / d)]
        cmd = [
            cc, '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
            '-D_CRT_SECURE_NO_WARNINGS',
            *inc, *(extra_flags or []),
            str(src), *(str(ROOT / s) for s in sources),
            '-o', str(exe),
        ]
        res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=60)
        test.assertEqual(res.returncode, 0, f'compile failed:\n{res.stdout}\n{res.stderr}')
        run = subprocess.run([str(exe)], cwd=td, capture_output=True, text=True, timeout=60)
        test.assertEqual(run.returncode, 0, f'harness failed:\n{run.stdout}\n{run.stderr}')
        return run.stdout


class BatchCDebugUsbLinuxToolsTests(unittest.TestCase):
    def test_sl23_rtos_debug_16_slots_16mib_64k_out_2048_cmd_recover_and_call_ext(self):
        """SL-23: 16 slots x 16 MiB, 64 KiB output, 2048 B cmd, op=10 recovery, op=11 call_ext."""
        harness = r'''
#include "fenestra_native_rtos.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

static FxRtos g_rtos;
static FxPtp g_ptp;
static uint32_t g_cmd_calls = 0u;
static uint32_t g_last_cmd_len = 0u;

static FxRtos *get_rtos(void) { return &g_rtos; }
static FxPtp *get_ptp(void) { return &g_ptp; }
static void run_cmd(const char *cmd, char *reply) {
    ++g_cmd_calls;
    uint32_t n = 0u;
    while (cmd && cmd[n]) ++n;
    g_last_cmd_len = n;
    if (reply) reply[0] = '\0';
}
static int32_t fake_format(char *dst, uint64_t cap, const char *fmt, const void *args) {
    (void)args;
    uint32_t n = 0u;
    while (fmt && fmt[n] && n + 1u < cap) { dst[n] = fmt[n]; ++n; }
    if (cap) dst[n] = '\0';
    return (int32_t)n;
}
static int32_t fake_create(const FxRtosNativeTask *t) { (void)t; return 1; }
static int32_t fake_resume(int32_t id) { (void)id; return 0; }
static int32_t fake_delay(uint32_t ticks) { (void)ticks; return 0; }
static void *alloc_bin(uint32_t bytes, uint32_t align) {
    (void)align;
    return calloc(1u, bytes ? bytes : 1u);
}
static void free_bin(void *p) { free(p); }
static int32_t mmu_attrs(uint64_t addr, uint32_t *out) { (void)addr; *out = 0x100u; return 0; }
static int32_t mmu_prot(uint64_t addr, uint64_t len, uint32_t attr) { (void)addr; (void)len; (void)attr; return 0; }
static void mmu_inv(void) {}

const FxNativeRtosProfile fx_native_rtos_profile = {
    get_rtos, get_ptp, run_cmd, fake_format, fake_create, fake_resume, fake_delay,
    alloc_bin, free_bin, mmu_attrs, mmu_prot, mmu_inv
};

static uint64_t add_fn(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                       uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    return a + b + c + d + e + f + g + h;
}

int main(void) {
    assert(FX_RTOS_OUTPUT == 65536u);
    assert(FX_RTOS_BIN_SLOTS == 16u);
    assert(FX_RTOS_BIN_MAX_BYTES == 16u * 1024u * 1024u);
    assert(FX_RTOS_COMMAND_BYTES == 2048u);

    fx_ptp_init(&g_ptp);
    uint32_t ext_cap = 65536u;
    uint8_t *ext_req = calloc(1u, ext_cap + FX_PTP_HEADER);
    uint8_t *ext_res = calloc(1u, ext_cap + FX_PTP_HEADER);
    uint8_t *ext_cmp = calloc(1u, ext_cap + FX_PTP_HEADER);
    assert(fx_ptp_attach_buffers(&g_ptp, ext_req, ext_res, ext_cmp, ext_cap) == FX_PTP_OK);
    fx_ptp_enable(&g_ptp, 1);
    atomic_store(&g_ptp.backend_session, 1u);
    atomic_store(&g_ptp.generation, 1u);
    memset(&g_rtos, 0, sizeof(g_rtos));
    g_rtos.task = 1; /* pretend worker task already started */

    uint8_t *inbuf = calloc(1u, 16384u);
    uint8_t *outbuf = calloc(1u, 65536u);
    uint32_t outn = 0u;

    /* Allocate all 16 binary slots, 17th must refuse */
    for (uint32_t i = 0; i < 16u; ++i) {
        fx_ptp_put32(inbuf, 9u);
        fx_ptp_put32(inbuf + 4u, FX_RTOS_BIN_ALLOC);
        fx_ptp_put32(inbuf + 8u, 4096u);
        assert(fx_rtos_request(inbuf, 12u, outbuf, &outn) == FX_PTP_OK);
        assert(outn == 16u);
    }
    fx_ptp_put32(inbuf, 9u);
    fx_ptp_put32(inbuf + 4u, FX_RTOS_BIN_ALLOC);
    fx_ptp_put32(inbuf + 8u, 4096u);
    assert(fx_rtos_request(inbuf, 12u, outbuf, &outn) == FX_PTP_BUSY);

    /* BIN INFO returns 16 + 16*24 = 400 bytes */
    fx_ptp_put32(inbuf, 9u);
    fx_ptp_put32(inbuf + 4u, FX_RTOS_BIN_INFO);
    assert(fx_rtos_request(inbuf, 8u, outbuf, &outn) == FX_PTP_OK);
    assert(outn == 16u + 16u * 24u);

    /* Free all 16 slots */
    for (uint32_t i = 0; i < 16u; ++i) {
        fx_ptp_put32(inbuf, 9u);
        fx_ptp_put32(inbuf + 4u, FX_RTOS_BIN_FREE);
        fx_ptp_put32(inbuf + 8u, i);
        assert(fx_rtos_request(inbuf, 12u, outbuf, &outn) == FX_PTP_OK);
    }

    /* 64 KiB output buffer readback (> 1008 B chunk) via op=6 (job, offset, count) */
    uint8_t big_log[20000];
    for (uint32_t i = 0; i < sizeof(big_log); ++i) big_log[i] = (uint8_t)('A' + (i % 26u));
    g_rtos.job = 1u;
    memcpy(g_rtos.output, big_log, sizeof(big_log));
    atomic_store(&g_rtos.output_bytes, (uint32_t)sizeof(big_log));
    fx_ptp_put32(inbuf, 6u);
    fx_ptp_put32(inbuf + 4u, 1u);
    fx_ptp_put32(inbuf + 8u, 0u);
    fx_ptp_put32(inbuf + 12u, 20000u);
    assert(fx_rtos_request(inbuf, 16u, outbuf, &outn) == FX_PTP_OK);
    assert(outn == 20000u);
    assert(memcmp(outbuf, big_log, 20000u) == 0);

    /* op=10 recovery: revoke on an active/running job latches closed=1; refuse recover while worker_busy==1; succeed once idle */
    atomic_store(&g_rtos.phase, FX_RTOS_RUNNING);
    atomic_store(&g_rtos.worker_busy, 1u);
    fx_rtos_revoke();
    assert(atomic_load(&g_rtos.closed) == 1u);
    fx_ptp_put32(inbuf, FX_RTOS_OP_RECOVER);
    assert(fx_rtos_request(inbuf, 4u, outbuf, &outn) == FX_PTP_BUSY);
    assert(atomic_load(&g_rtos.closed) == 1u);

    atomic_store(&g_rtos.worker_busy, 0u);
    assert(fx_rtos_request(inbuf, 4u, outbuf, &outn) == FX_PTP_OK);
    assert(atomic_load(&g_rtos.closed) == 0u);

    /* Submit a 1500-byte shell command (> 512 B old ceiling) after recovery via op=5 (kind=0, timeout, cmd) */
    fx_ptp_put32(inbuf, 5u);
    fx_ptp_put32(inbuf + 4u, 0u);
    fx_ptp_put32(inbuf + 8u, 5000u);
    for (uint32_t i = 0; i < 1500u; ++i) inbuf[12u + i] = 'x';
    assert(fx_rtos_request(inbuf, 12u + 1500u, outbuf, &outn) == FX_PTP_OK);
    fx_rtos_worker_step(&g_rtos);
    assert(g_cmd_calls == 1u && g_last_cmd_len == 1500u);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_DONE);
    /* Release job via op=7 */
    fx_ptp_put32(inbuf, 7u); fx_ptp_put32(inbuf + 4u, g_rtos.job);
    assert(fx_rtos_request(inbuf, 8u, outbuf, &outn) == FX_PTP_OK);

    /* op=11 CALL_EXT execution (op=11 + address(8) + timeout(4) + 560-byte FxNativeCallFrame) */
    FxNativeCallFrame frame;
    memset(&frame, 0, sizeof(frame));
    frame.abi = 1u;
    frame.bytes = (uint32_t)sizeof(frame);
    frame.integer[0] = 10u;
    frame.integer[7] = 32u;
    fx_ptp_put32(inbuf, FX_RTOS_OP_CALL_EXT);
    fx_ptp_put64(inbuf + 4u, (uint64_t)(uintptr_t)add_fn);
    fx_ptp_put32(inbuf + 12u, 5000u);
    memcpy(inbuf + 16u, &frame, sizeof(frame));
    assert(fx_rtos_request(inbuf, 16u + (uint32_t)sizeof(frame), outbuf, &outn) == FX_PTP_OK);
    assert(outn == 4u);
    fx_rtos_worker_step(&g_rtos);
    assert(atomic_load(&g_rtos.phase) == FX_RTOS_DONE);
    assert(g_rtos.result == 42u);
    assert(atomic_load(&g_rtos.worker_busy) == 0u);

    free(inbuf); free(outbuf);
    free(ext_req); free(ext_res); free(ext_cmp);
    printf("SL23_OK\n");
    return 0;
}
'''
        out = _compile_and_run(
            self, 'batch-c-sl23-',
            ['src/native_rtos.c', 'src/ptp.c', 'src/memory.c', 'src/sha256.c'],
            harness,
        )
        self.assertIn('SL23_OK', out)

        # Python RtosDebug client checks
        class FakeClient:
            payload_limit = 65536
            def __init__(self):
                self.calls = []
            def query(self, backend_op, payload):
                self.calls.append((backend_op, payload))
                op = struct.unpack_from('<I', payload, 0)[0]
                if op == 10:
                    return b''
                if op == 11:
                    return struct.pack('<I', 7)
                return b''
        fc = FakeClient()
        dbg = ptp_rtos.RtosDebug(fc)
        self.assertGreater(dbg._max_rw(), 4096)
        self.assertEqual(ptp_rtos.BIN_MAX_BYTES, 16 * 1024 * 1024)
        self.assertEqual(ptp_rtos.OUTPUT_MAX_BYTES, 65536)
        self.assertEqual(ptp_rtos.COMMAND_MAX_BYTES, 2047)
        dbg.recover()
        frame_bytes = struct.pack('<4I', 1, 560, 0, 0) + bytes(544)
        self.assertEqual(dbg.submit_call_ext(0x40200000, frame_bytes), 7)

    def test_sl24_sl35_ptp_256k_buffers_multi_camera_macos_and_linux_fxl3_bridge(self):
        """SL-24 + SL-35: 256 KiB PTP buffers, FXL3 128 KiB Linux binary staging, multi-camera USB/WPD + macOS."""
        harness = r'''
#include "fenestra_ptp.h"
#define fx_native_linux_profile fx_native_linux_profile_const_decl
#include "fenestra_native_linux.h"
#undef fx_native_linux_profile
#include "fenestra_memory.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static uint8_t g_pool[FX_LINUX_SHARED_BYTES * 4u];
static FxLinuxBridge g_bridge;
static FxPtp g_ptp;
static uint8_t g_ready = 1u;
static uint64_t g_pool_addr = 0u;
static uint32_t g_pool_size = (uint32_t)sizeof(g_pool);
static _Atomic uintptr_t g_callback = 0u;
static uintptr_t g_queue_mem[4] = {1u, 0u, 0u, 0u};
static uintptr_t g_queue_ptr = 0u;
static uint32_t g_alloc_pos = 0u;
static uint32_t g_enqueue_calls = 0u;
static char g_last_cmd[512];

static FxLinuxBridge *get_bridge(void) { return &g_bridge; }
static FxPtp *get_ptp(void) { return &g_ptp; }
void fx_rtos_revoke(void) {}
static uint32_t fake_recv(uint32_t op, const uint8_t *p) { (void)op; (void)p; return 0u; }
static uint8_t *fake_alloc(uint32_t bytes) {
    uint32_t aligned = (bytes + 63u) & ~63u;
    if (g_alloc_pos + aligned > sizeof(g_pool)) return 0;
    uint8_t *ptr = g_pool + g_alloc_pos;
    g_alloc_pos += aligned;
    return ptr;
}
static void fake_release(void *p) { (void)p; }
static int32_t fake_offset(const void *p) {
    return (int32_t)((const uint8_t *)p - g_pool);
}
static int32_t fake_lock(void *q) { (void)q; return 0; }
static int32_t fake_unlock(void *q) { (void)q; return 0; }
static int32_t fake_enqueue(uintptr_t q, const void *pkt, uint32_t n) {
    (void)q; (void)n;
    ++g_enqueue_calls;
    const uint8_t *b = (const uint8_t *)pkt;
    uint32_t off = fx_ptp_get32(b + 8u);
    if (off + 3u < sizeof(g_pool)) {
        const char *s = (const char *)(g_pool + off + 3u);
        size_t i = 0u;
        while (i + 1u < sizeof(g_last_cmd) && s[i]) { g_last_cmd[i] = s[i]; ++i; }
        g_last_cmd[i] = '\0';
    }
    return 0;
}
static int32_t fake_notify(uintptr_t q) { (void)q; return 0; }

FxNativeLinuxProfile fx_native_linux_profile = {
    get_bridge, get_ptp, &g_ready, &g_pool_addr, &g_pool_size,
    &g_callback, &g_queue_ptr,
    0u, 0u, (uint32_t)sizeof(g_pool), "FXL3",
    fake_recv, fake_alloc, fake_release, fake_offset,
    fake_lock, fake_unlock, fake_enqueue, fake_notify,
    4u, 0u
};

static uint32_t echo_backend(void *ctx, uint16_t op, const uint8_t *in, uint32_t bytes,
                             uint8_t *out, uint32_t *out_bytes) {
    (void)ctx;
    if (op == FX_PTP_ECHO) {
        memcpy(out, in, bytes);
        *out_bytes = bytes;
        return FX_PTP_OK;
    }
    return FX_PTP_UNSUPPORTED;
}

int main(void) {
    g_pool_addr = (uint64_t)(uintptr_t)g_pool;
    fx_native_linux_profile.pool = g_pool_addr;
    fx_native_linux_profile.queue_block_end = g_pool_addr + (uint64_t)sizeof(g_pool);
    g_queue_mem[1] = (uintptr_t)g_pool;
    g_queue_ptr = (uintptr_t)g_queue_mem;

    /* 1. Verify legacy vs 64 KiB PTP extended buffer negotiation + 32 KiB ECHO roundtrip */
    fx_ptp_init(&g_ptp);
    assert(fx_ptp_payload_limit(&g_ptp) == 1024u);

    uint32_t cap = 65536u;
    uint8_t *b_req = calloc(1u, cap + FX_PTP_HEADER);
    uint8_t *b_res = calloc(1u, cap + FX_PTP_HEADER);
    uint8_t *b_cmp = calloc(1u, cap + FX_PTP_HEADER);
    assert(fx_ptp_attach_buffers(&g_ptp, b_req, b_res, b_cmp, cap) == FX_PTP_OK);
    assert(fx_ptp_payload_limit(&g_ptp) == 65536u);
    fx_ptp_enable(&g_ptp, 1);

    uint8_t hello[64];
    assert(fx_ptp_hello(&g_ptp, hello) == FX_PTP_OK);
    assert(memcmp(hello, "FXP2", 4u) == 0);
    assert(fx_ptp_get32(hello + 16u) == 65536u); /* max_payload advertised in HELLO */
    uint64_t session = fx_ptp_get64(hello + 8u);
    uint32_t gen = atomic_load(&g_ptp.generation);

    uint32_t pay_len = 32768u;
    uint8_t *eframe = calloc(1u, FX_PTP_HEADER + pay_len);
    memcpy(eframe, "FXP2", 4u);
    eframe[4] = FX_PTP_VERSION; eframe[5] = 0u;
    eframe[6] = (uint8_t)FX_PTP_ECHO; eframe[7] = 0u;
    fx_ptp_put64(eframe + 8u, session);
    fx_ptp_put32(eframe + 16u, 1u);
    fx_ptp_put32(eframe + 20u, pay_len);
    fx_ptp_put32(eframe + 24u, 0u);
    for (uint32_t i = 0; i < pay_len; ++i) eframe[FX_PTP_HEADER + i] = (uint8_t)((i * 7u) & 0xffu);
    fx_ptp_put32(eframe + 28u, fx_ptp_crc(eframe, FX_PTP_HEADER + pay_len));
    assert(fx_ptp_submit(&g_ptp, eframe, FX_PTP_HEADER + pay_len) == FX_PTP_OK);
    assert(fx_ptp_poll(&g_ptp, echo_backend, 0) == FX_PTP_OK);

    uint8_t *eresp = calloc(1u, FX_PTP_HEADER + pay_len);
    uint32_t ern = 0u;
    assert(fx_ptp_fetch(&g_ptp, session, 1u, 0u, eresp, FX_PTP_HEADER + pay_len, &ern) == FX_PTP_OK);
    assert(ern == FX_PTP_HEADER + pay_len);
    assert(memcmp(eresp + FX_PTP_HEADER, eframe + FX_PTP_HEADER, pay_len) == 0);

    /* 2. Verify FXL3 128 KiB Linux bridge + op=0 status v3 + op=8 binary staging + op=7 stage=4 bootstrap */
    assert(FX_LINUX_SHARED_BYTES == 131072u);
    assert(FX_USB_LOG == 65536u);
    memset(&g_bridge, 0, sizeof(g_bridge));
    g_bridge.hooked = 1u;
    g_bridge.shared = g_pool;
    g_bridge.allocation = g_pool;
    g_alloc_pos = FX_LINUX_SHARED_BYTES;
    g_bridge.nonce = UINT64_C(0x1122334455667788);
    g_bridge.session = session;
    g_bridge.generation = gen;
    memcpy(g_pool, "FXL3", 4u);
    fx_ptp_put32(g_pool + 4u, FX_LINUX_SHARED_BYTES);
    fx_ptp_put64(g_pool + 8u, g_bridge.nonce);
    fx_ptp_put32(g_pool + 16u, FX_LINUX_REQ_OFF);
    fx_ptp_put32(g_pool + 20u, FX_LINUX_RES_OFF);
    fx_ptp_put32(g_pool + 24u, FX_LINUX_STATUS_OFF);
    fx_ptp_put32(g_pool + 28u, FX_LINUX_SLOT_CAP);
    assert(FX_LINUX_REQ_OFF == 4096u);
    assert(FX_LINUX_RES_OFF == 69632u);
    assert(FX_LINUX_SLOT_CAP == 61432u);

    uint8_t *lin_in = calloc(1u, 4096u);
    uint8_t *lin_out = calloc(1u, 4096u);
    uint32_t lon = 0u;
    /* op=0 status -> FXB1 version 3 */
    fx_ptp_put32(lin_in, 0u);
    assert(fx_linux_request(lin_in, 4u, lin_out, &lon) == FX_PTP_OK);
    assert(lon == 48u && memcmp(lin_out, "FXB1", 4u) == 0 && fx_ptp_get32(lin_out + 4u) == 3u);

    /* op=8 STAGE_BEGIN / WRITE / FINISH with CRC-32 verification */
    uint8_t blob[1024];
    for (uint32_t i = 0; i < sizeof(blob); ++i) blob[i] = (uint8_t)((i * 19u + 3u) & 0xffu);
    /* STAGE_BEGIN: op(4) + sub=0(4) + total(4) */
    fx_ptp_put32(lin_in, 8u); fx_ptp_put32(lin_in + 4u, 0u); fx_ptp_put32(lin_in + 8u, (uint32_t)sizeof(blob));
    assert(fx_linux_request(lin_in, 12u, lin_out, &lon) == FX_PTP_OK);
    assert(lon == 12u && fx_ptp_get32(lin_out + 8u) == (uint32_t)sizeof(blob));
    /* STAGE_WRITE: op(4) + sub=1(4) + off(4) + data */
    fx_ptp_put32(lin_in, 8u); fx_ptp_put32(lin_in + 4u, 1u); fx_ptp_put32(lin_in + 8u, 0u);
    memcpy(lin_in + 12u, blob, sizeof(blob));
    assert(fx_linux_request(lin_in, 12u + (uint32_t)sizeof(blob), lin_out, &lon) == FX_PTP_OK);
    assert(lon == 4u && fx_ptp_get32(lin_out) == (uint32_t)sizeof(blob));
    /* STAGE_FINISH: op(4) + sub=2(4) -> (addr:u64, bytes:u32, crc32:u32) */
    fx_ptp_put32(lin_in, 8u); fx_ptp_put32(lin_in + 4u, 2u);
    assert(fx_linux_request(lin_in, 8u, lin_out, &lon) == FX_PTP_OK);
    assert(lon == 16u && fx_ptp_get32(lin_out + 8u) == (uint32_t)sizeof(blob));
    assert(fx_ptp_get32(lin_out + 12u) != 0u);
    assert(memcmp(g_bridge.stage_buf, blob, sizeof(blob)) == 0);

    /* op=7 stage=4 (op + stage + serial = 12 B) invokes single dd command referencing /dev/oscom_memhelper */
    fx_ptp_put32(lin_in, 7u); fx_ptp_put32(lin_in + 4u, 4u); fx_ptp_put32(lin_in + 8u, 1u);
    assert(fx_linux_request(lin_in, 12u, lin_out, &lon) == FX_PTP_OK);
    assert(g_enqueue_calls == 1u);
    assert(strstr(g_last_cmd, "/dev/oscom_memhelper") != 0);

    free(lin_in); free(lin_out);
    free(eframe); free(eresp);
    free(b_req); free(b_res); free(b_cmp);
    printf("SL24_SL35_OK\n");
    return 0;
}
'''
        out = _compile_and_run(
            self, 'batch-c-sl24-',
            ['src/ptp.c', 'src/native_linux.c', 'src/transfers.c', 'src/memory.c', 'src/sha256.c'],
            harness,
            extra_flags=['-DFX_PORT_DDR_MIN=0ULL', '-DFX_PORT_DDR_MAX=0xFFFFFFFFFFFFFFFFULL'],
        )
        self.assertIn('SL24_SL35_OK', out)

        # Contract & Pipe protocol alignment (256 KiB)
        self.assertEqual(ptp_contract.MAX_PAYLOAD_UPPER, 262144)
        self.assertGreaterEqual(ptp_pipe_protocol.MAX_FRAME, ptp_contract.MAX_FRAME)

        # Multi-camera selection on WpdPtp
        matches = ['\\\\?\\usb#vid_04b0&pid_0452#sn0001', '\\\\?\\usb#vid_04b0&pid_0450#sn0002']
        self.assertEqual(ptp_wpd.WpdPtp.select_match(matches, serial='SN0002'), matches[1])
        self.assertEqual(ptp_wpd.WpdPtp.select_match(matches, device_index=0), matches[0])
        with self.assertRaises(RuntimeError):
            ptp_wpd.WpdPtp.select_match(matches)

        # macOS darwin transport dispatch
        with mock.patch.object(sys, 'platform', 'darwin'), \
             mock.patch.object(ptp_usb, 'UsbPtp') as mock_usb:
            ptp_transport.open_transport(serial='SN0002', device_index=1, timeout_ms=45000, detach_kernel_driver=True)
            mock_usb.assert_called_once()
            _, kw = mock_usb.call_args
            self.assertEqual(kw['serial'], 'SN0002')
            self.assertEqual(kw['device_index'], 1)
            self.assertEqual(kw['timeout_ms'], 45000)
            self.assertTrue(kw['detach_kernel_driver'])

        # LinuxDebug & linux_session lifted bounds
        self.assertEqual(linux_debug.MAX_ARGV, 128)
        self.assertEqual(linux_debug.MAX_DATA_V3, 61400)
        self.assertEqual(linux_debug.MAX_REQUEST_V3, 61432)
        self.assertEqual(linux_session.MAX_TRANSFER, 512 * 1024 * 1024)
        self.assertEqual(linux_session.DEFAULT_MAPS_MAX, 8 * 1024 * 1024)

    def test_sl31_linux_agent_and_file_overlay_compile_and_behavior(self):
        """SL-31: compile and execute real linux/fenestra_agent.c + linux/fenestra_file_overlay.c on Linux/WSL."""
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(prefix='batch-c-sl31-', dir=default_tmp_root()) as tmp:
            td = Path(tmp)
            probe_agent = td / 'probe_agent.c'
            probe_agent.write_text(
                '#define FX_LINUX_SHARED_FIXTURE 1\n'
                '#define main fx_agent_real_main\n'
                '#include "fenestra_agent.c"\n'
                '#undef main\n'
                '#include <assert.h>\n'
                'int main(void) {\n'
                '    _Static_assert(LIMIT == 65536u && JOBS == 16u && FILES == 32u && RING == 131072u && MAX_ARGV == 128u, "SL-31");\n'
                '    setenv("FX_AGENT_HEARTBEAT_MS", "2500", 1);\n'
                '    assert(heartbeat_timeout_ms() == 2500u);\n'
                '    uint8_t req[4] = {INFO, 0, 0, 0}, out[128] = {0};\n'
                '    uint32_t n = dispatch(req, 4u, out, sizeof(out));\n'
                '    assert(n >= 24u && get32(out) == 0u);\n'
                '    char *bad_tok[] = {"agent", "0", "1", "BADTOK", "/dev/null", 0};\n'
                '    char *good_tok_missing[] = {"agent", "0", "1", "FXL3", "/nonexistent_fx_shm", 0};\n'
                '    assert(fx_agent_real_main(5, bad_tok) == 64);\n'
                '    assert(fx_agent_real_main(5, good_tok_missing) == 65);\n'
                '    puts("SL31_AGENT_OK");\n'
                '    return 0;\n'
                '}\n',
                encoding='utf-8', newline='\n',
            )
            probe_ov = td / 'probe_ov.c'
            probe_ov.write_text(
                '#define main fx_overlay_real_main\n'
                '#include "fenestra_file_overlay.c"\n'
                '#undef main\n'
                '#include <assert.h>\n'
                'int main(void) {\n'
                '    OverlayState st1 = {.source=-1,.target=-1,.root=-1,.directory=-1,.payload=-1,.detached=1,.published=0};\n'
                '    assert(finalize_overlay(&st1, "copy", 1) == 2);\n'
                '    OverlayState st2 = {.source=-1,.target=-1,.root=-1,.directory=-1,.payload=-1,.published=1,.directory_mounted=1};\n'
                '    strcpy(st2.directory_path, "/nonexistent_fx_mount_dir");\n'
                '    assert(finalize_overlay(&st2, "cleanup", 0) == 3);\n'
                '    puts("SL31_OVERLAY_OK");\n'
                '    return 0;\n'
                '}\n',
                encoding='utf-8', newline='\n',
            )
            r1_bin = to_runner_path(td / 'probe_agent')
            r2_bin = to_runner_path(td / 'probe_ov')
            c1 = run_cmd(
                ['gcc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                 '-I', to_runner_path(ROOT / 'linux'), to_runner_path(probe_agent), '-o', r1_bin],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(c1.returncode, 0, c1.stdout + c1.stderr)
            e1 = run_cmd([r1_bin], capture_output=True, text=True, timeout=30)
            self.assertEqual(e1.returncode, 0, e1.stdout + e1.stderr)
            self.assertIn('SL31_AGENT_OK', e1.stdout)

            c2 = run_cmd(
                ['gcc', '-std=c11', '-O2', '-Wall', '-Wextra', '-Werror',
                 '-I', to_runner_path(ROOT / 'include'), '-I', to_runner_path(ROOT / 'linux'),
                 to_runner_path(probe_ov),
                 to_runner_path(ROOT / 'linux/overlay_recipe.c'),
                 to_runner_path(ROOT / 'src/overlay_ranges.c'),
                 to_runner_path(ROOT / 'src/sha256.c'),
                 to_runner_path(ROOT / 'src/memory.c'),
                 '-o', r2_bin],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(c2.returncode, 0, c2.stdout + c2.stderr)
            e2 = run_cmd([r2_bin], capture_output=True, text=True, timeout=30)
            self.assertEqual(e2.returncode, 0, e2.stdout + e2.stderr)
            self.assertIn('SL31_OVERLAY_OK', e2.stdout)

    def test_sl33_sl34_locate_variants_observation_ring_traces_frame_debug_zplugin_exfat(self):
        """SL-33 + SL-34: circular nonce rings (>140 jobs), 256B SPI TX, Z9 obs, debug/exFAT, zplugin, locator variants."""
        harness = r'''
#include "fenestra_observation.h"
#include "fenestra_debug.h"
#include "fenestra_exfat.h"
#include "fenestra_ptp.h"
#include "fenestra_memory.h"
#include "sensor_trace.h"
#include "event_trace.h"
#include "frame_sample.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

static uint64_t g_clock = 1000000u;
static uint64_t fake_clock(void *ctx) { (void)ctx; return g_clock; }
static uint8_t g_spi_tx[512];
static uint8_t g_spi_desc[24];
static uint64_t g_spi_stack = 0u;

static int fake_read(void *ctx, uint64_t addr, uint32_t bytes, uint8_t *out, uint64_t *par) {
    (void)ctx;
    if (par) *par = 0x400u;
    if (addr == g_spi_stack && bytes == 24u) {
        memcpy(out, g_spi_desc, 24u);
        return 1;
    }
    if (addr == UINT64_C(0xa057af9ec) && bytes <= sizeof(g_spi_tx)) {
        memcpy(out, g_spi_tx, bytes);
        return 1;
    }
    memset(out, 0x5a, bytes);
    return 1;
}

int main(void) {
    /* Header constants */
    assert(FX_OBS_BYTES == 524288u);
    assert(FX_OBS_RECORDS == 256u);
    assert(FX_OBS_MAX_DURATION_MS == 300000u);
    assert(FX_SENSOR_TRACE_PAIRS == 256u);
    assert(FX_SENSOR_TRACE_TX_BYTES == 256u);
    assert(FX_SENSOR_TRACE_RECORD == 512u);
    assert(FX_ET_RECORDS == 1024u);
    assert(FX_ET_SCOPES == 128u);
    assert(FX_FS_BYTES == 131072u);
    assert(FX_FS_MAX_ROI == 256u);
    assert(FX_FS_MAX_PACKET == 65536u);
    assert(FX_DEBUG_PAYLOAD == 1024u);
    assert(FX_DEBUG_LOG_COUNT == 64u);
    assert(FX_DEBUG_LOG_BYTES == 128u);
    assert(FX_EXFAT_IO_LIMIT == 262144u);
    assert(FX_EXFAT_DIRECTORY_LIMIT == 65536u);

    FxObservation *obs = calloc(1u, sizeof(*obs));
    FxSensorTrace *st = calloc(1u, sizeof(*st));
    FxEventTrace *et = calloc(1u, sizeof(*et));
    assert(obs && st && et);
    fx_observation_init(obs);
    fx_sensor_trace_init(st);
    fx_event_trace_init(et);

    FxObservationSegment custom_seg[1] = {{0x12340000u, 32u, 0u}};
    FxObservationIO io;
    memset(&io, 0, sizeof(io));
    io.clock = fake_clock;
    io.read = fake_read;
    io.frequency = 24000000u;
    io.boot = 7u;
    io.activation = 3u;
    io.connection = 1u;
    memset(io.build, 0xab, 32u);
    io.segments = custom_seg;
    io.segment_count = 1u;
    io.io_flags = FX_OBS_IO_PARAMETERIZED;
    io.max_read_bytes = 65520u;

    uint8_t in[64], out[4096];
    uint32_t on = sizeof(out);

    /* 1. Observation DESCRIBE + >140 sequential jobs (never bricks at 128!) */
    fx_ptp_put32(in, FX_OBS_DESCRIBE);
    assert(fx_observation_request(obs, &io, in, 4u, out, &on) == FX_PTP_OK);
    assert(on == 224u && memcmp(out, "FXOV", 4u) == 0);
    assert(fx_ptp_get32(out + 24u) == 300000u);
    assert(fx_ptp_get32(out + 28u) == 1u);
    assert(fx_ptp_get32(out + 44u) == 128u + 48u + 32u);

    for (uint32_t j = 0; j < 140u; ++j) {
        memset(in, 0, sizeof(in));
        fx_ptp_put32(in, FX_OBS_ARM);
        fx_ptp_put32(in + 4u, j + 1u);
        in[19u] = 0x77u;
        fx_ptp_put32(in + 20u, 1u);
        fx_ptp_put32(in + 24u, 1000u);
        fx_ptp_put32(in + 28u, 300000u);
        fx_ptp_put32(in + 32u, 1u);
        on = sizeof(out);
        assert(fx_observation_request(obs, &io, in, 44u, out, &on) == FX_PTP_OK);
        uint64_t cid = fx_ptp_get64(out + 16u);
        fx_observation_step(obs, &io, 1);
        fx_ptp_put32(in, FX_OBS_RELEASE);
        fx_ptp_put64(in + 4u, cid);
        fx_ptp_put64(in + 12u, io.boot);
        fx_ptp_put64(in + 20u, io.activation);
        assert(fx_observation_request(obs, &io, in, 28u, out, &on) == FX_PTP_OK);
        g_clock += 100u;
    }
    /* Replay of recent nonce (j=139) MUST still return FX_PTP_STALE */
    memset(in, 0, sizeof(in));
    fx_ptp_put32(in, FX_OBS_ARM);
    fx_ptp_put32(in + 4u, 140u);
    in[19u] = 0x77u;
    fx_ptp_put32(in + 20u, 1u);
    fx_ptp_put32(in + 24u, 1000u);
    fx_ptp_put32(in + 28u, 1000u);
    fx_ptp_put32(in + 32u, 1u);
    on = sizeof(out);
    assert(fx_observation_request(obs, &io, in, 44u, out, &on) == FX_PTP_STALE);

    /* 2. SensorTrace >140 jobs + 256-byte SPI TX without truncation */
    for (uint32_t j = 0; j < 140u; ++j) {
        memset(in, 0, sizeof(in));
        fx_ptp_put32(in, FX_ST_ARM);
        fx_ptp_put32(in + 4u, j + 1u);
        in[19u] = 0x88u;
        fx_ptp_put32(in + 20u, 300000u);
        fx_ptp_put32(in + 24u, 256u);
        on = sizeof(out);
        assert(fx_sensor_trace_request(st, &io, in, 36u, out, &on) == FX_PTP_OK);
        uint64_t cid = fx_ptp_get64(out + 16u);
        if (j == 139u) {
            FxSensorTraceFrame f;
            memset(&f, 0, sizeof(f));
            g_spi_stack = (uint64_t)(uintptr_t)&f + FX_SENSOR_TRACE_FRAME;
            f.x[1] = g_spi_stack;
            f.x[29] = 128u; /* 128 words = 256 bytes, must fit with ZERO truncation! */
            fx_ptp_put64(g_spi_desc, UINT64_C(0xa057af9ec));
            fx_ptp_put64(g_spi_desc + 8u, 0u);
            fx_ptp_put32(g_spi_desc + 16u, 128u);
            fx_ptp_put32(g_spi_desc + 20u, 128u);
            for (uint32_t k = 0; k < 256u; ++k) g_spi_tx[k] = (uint8_t)(k ^ 0x55u);
            uint64_t tok = fx_sensor_trace_enter(st, &io, &f, 1);
            assert(tok != 0u);
            f.token = tok;
            fx_sensor_trace_leave(st, &io, &f);
            assert(fx_ptp_get32(st->data + 144u) == FX_ST_SOFTWARE_ONLY);
            assert(fx_ptp_get32(st->data + 148u) == 256u);
            assert(fx_ptp_get32(st->data + 152u) == 256u);
            assert(memcmp(st->data + 160u, g_spi_tx, 256u) == 0);
        }
        fx_ptp_put32(in, FX_ST_STOP);
        fx_ptp_put64(in + 4u, cid); fx_ptp_put64(in + 12u, io.boot); fx_ptp_put64(in + 20u, io.activation);
        on = sizeof(out);
        assert(fx_sensor_trace_request(st, &io, in, 28u, out, &on) == FX_PTP_OK);
        fx_sensor_trace_step(st, &io, 1);
        fx_ptp_put32(in, FX_ST_RELEASE);
        on = sizeof(out);
        assert(fx_sensor_trace_request(st, &io, in, 28u, out, &on) == FX_PTP_OK);
    }

    /* 3. EventTrace >140 jobs */
    for (uint32_t j = 0; j < 140u; ++j) {
        memset(in, 0, sizeof(in));
        fx_ptp_put32(in, 1u);
        fx_ptp_put32(in + 4u, j + 1u);
        in[19u] = 0x99u;
        fx_ptp_put32(in + 20u, 300000u);
        fx_ptp_put32(in + 24u, 1024u);
        fx_ptp_put64(in + 36u, 1u);
        on = sizeof(out);
        assert(fx_event_trace_request(et, &io, 0xffffffffu, in, 44u, out, &on) == FX_PTP_OK);
        uint64_t cid = fx_ptp_get64(out + 16u);
        fx_ptp_put32(in, 4u);
        fx_ptp_put64(in + 4u, cid); fx_ptp_put64(in + 12u, io.boot); fx_ptp_put64(in + 20u, io.activation);
        on = sizeof(out);
        assert(fx_event_trace_request(et, &io, 0xffffffffu, in, 28u, out, &on) == FX_PTP_OK);
        fx_event_trace_step(et, &io, 1);
        fx_ptp_put32(in, 5u);
        on = sizeof(out);
        assert(fx_event_trace_request(et, &io, 0xffffffffu, in, 28u, out, &on) == FX_PTP_OK);
    }

    free(obs); free(st); free(et);
    printf("SL34_OK\n");
    return 0;
}
'''
        out = _compile_and_run(
            self, 'batch-c-sl34-',
            ['src/observation.c', 'src/platform/zr_c110/sensor_trace.c',
             'src/platform/zr_c110/event_trace.c', 'src/debug.c', 'src/ptp.c',
             'src/memory.c', 'src/sha256.c'],
            harness,
            extra_includes=['src/platform/zr_c110'],
        )
        self.assertIn('SL34_OK', out)

        # zplugin.py: MAX_MEMBERS=64, 5-region v7 bundle, UTF-8 vendor/model, 3-part firmware version
        self.assertEqual(zplugin.MAX_MEMBERS, 64)
        self.assertEqual(zplugin.parse_firmware_version('C 1.10'), 0x0001000A)
        fw3 = zplugin.parse_firmware_version('C 1.10.2')
        self.assertEqual(zplugin.format_firmware_version(fw3), 'C 1.10.2')
        self.assertEqual(zplugin.parse_firmware_version(zplugin.format_firmware_version(fw3)), fw3)
        with self.assertRaises(ValueError):
            zplugin.parse_firmware_version('C 1.5')
        self.assertEqual(zplugin.parse_firmware_version('C 1.5', strict_minor=False), 0x00010005)

        with tempfile.TemporaryDirectory(prefix='batch-c-zp-') as tmp:
            td = Path(tmp)
            members = []
            for reg in range(1, 6):
                orig = bytes([reg]) * 256
                pat = bytearray(orig)
                pat[16:20] = b'\xde\xad\xbe\xef'
                mp = td / f'reg{reg}.zplugin'
                zplugin.build_zplugin(
                    mp, vendor='尼康', model='Z8 Ⅱ', firmware='C 1.10.2',
                    region=reg, original=orig, patched=bytes(pat),
                )
                members.append(mp)
            bundle = td / 'bundle5.zplugin'
            info = zplugin.build_zplugin_bundle(members, bundle)
            self.assertEqual(info['member_count'], 5)
            self.assertEqual(info['vendor'], '尼康')
            self.assertEqual(info['model'], 'Z8 Ⅱ')
            self.assertEqual(info['firmware_label'], 'C 1.10.2')
            self.assertEqual([m['region_id'] for m in info['members']], [1, 2, 3, 4, 5])

        # locate_profile.py range relaxation on unseen synthetic EXPEED 7 body (48 FCBs, 4 UI loops, 7 font sites)
        base = locate_profile.BASE
        img = bytearray(0x40000)
        struct.pack_into('<2I', img, 0x1050, 0xf100c2bf, 0x54ffff43)
        def _bl(src_off, dst_off):
            return 0x94000000 | (((dst_off - src_off) // 4) & 0x3ffffff)
        struct.pack_into('<I', img, 0x2000, _bl(0x2000, 0x3000))
        struct.pack_into('<I', img, 0x2010, _bl(0x2010, 0x3100))
        struct.pack_into('<I', img, 0x2020, _bl(0x2020, 0x1000))
        struct.pack_into('<2I', img, 0x2048, 0x52812035, 0x72b00015)
        card = locate_profile.locate_card_filesystem(bytes(img), base)
        self.assertEqual(card['fcb_count'], 48)
        self.assertEqual(card['drive_index'], base + 0x3000)
        self.assertEqual(card['drive_status'], base + 0x3100)

        # 4 UI dispatch loops + 7 font mutex sites (0x4205 class)
        ui_img = bytearray(0x40000)
        wait_off, poll_off, grp_off, ew_off = 0x4000, 0x4100, 0x4200, 0x4300
        lock_off, unlock_off = 0x5000, 0x5100
        for i in range(4):
            w_off = 0x8020 + i * 0x100
            p_off = w_off + 0x40
            struct.pack_into('<I', ui_img, w_off - 8, _bl(w_off - 8, grp_off))
            struct.pack_into('<2I', ui_img, w_off, _bl(w_off, wait_off), 0x2a0003e2)
            struct.pack_into('<I', ui_img, w_off + 16, _bl(w_off + 16, ew_off))
            struct.pack_into('<I', ui_img, p_off - 4, 0x910043e0)
            struct.pack_into('<I', ui_img, p_off, _bl(p_off, poll_off))
        for i in range(7):
            e = 0x10040 + i * 0x80
            struct.pack_into('<2I', ui_img, e - 24, 0x52800008 | ((0x32 + i) << 5), 0x72a840a8)
            struct.pack_into('<2I', ui_img, e, _bl(e, lock_off), 0x321f03e0)
            struct.pack_into('<3I', ui_img, e + 20, 0x321f03e0, 0xd503201f, _bl(e + 28, unlock_off))
        ui_res = locate_profile.locate_ui_dispatch_and_fonts(bytes(ui_img), base)
        self.assertEqual(len(ui_res['ui_dispatch']['loops']), 4)
        self.assertEqual(len(ui_res['font_locks']['enter']), 7)

    def test_sl36_sdk_asm_cpp_all_caps_portable_nor_and_out_of_tree_builders(self):
        """SL-36: .S + .cpp SDK modules, ACCELERATOR|SUBSTITUTION caps, portable FNOR v2, out-of-tree + --overwrite."""
        if not (shutil.which('clang') and shutil.which('ld.lld')):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_CLANG') == '1':
                self.fail('LLVM clang + ld.lld required for AArch64 module build')
            self.skipTest('LLVM clang + ld.lld required for AArch64 module build')

        with self.assertRaises(ValueError):
            file_io.prepare_output_dir(ROOT, root=ROOT)
        with self.assertRaises(ValueError):
            file_io.prepare_output_dir(ROOT / 'build', root=ROOT)
        with self.assertRaises(ValueError):
            file_io.prepare_output_dir(ROOT.parent, root=ROOT)

        with tempfile.TemporaryDirectory(prefix='batch-c-sl36-') as tmp:
            td = Path(tmp)
            main_c = td / 'main.c'
            helper_s = td / 'helper.S'
            helper_cpp = td / 'helper.cpp'
            main_c.write_text(
                '#include "fenestra_sdk.h"\n'
                'extern int asm_add(int a, int b);\n'
                'extern int cpp_mul(int a, int b);\n'
                'int fenestra_module_entry(const FxServiceModule *api) {\n'
                '    return api ? (asm_add(2, 3) + cpp_mul(4, 5)) : -1;\n'
                '}\n',
                encoding='utf-8',
            )
            helper_s.write_text(
                '.text\n.global asm_add\n.type asm_add,%function\n'
                'asm_add:\n  add w0, w0, w1\n  ret\n',
                encoding='utf-8',
            )
            helper_cpp.write_text(
                'extern "C" int cpp_mul(int a, int b) { return a * b; }\n',
                encoding='utf-8',
            )
            mod_out = td / 'out_mod'
            caps = (1 << 23) | (1 << 24) | 0x370000
            cmd = [
                sys.executable, '-B', str(ROOT / 'host/build_sdk_module.py'),
                str(main_c), '--source', str(helper_s), '--source', str(helper_cpp),
                '--id', 'mixmod', '--target', 'zr-c110',
                '--required', hex(caps), '--emit-manifest',
                '--output-dir', str(mod_out),
            ]
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertTrue((mod_out / 'mixmod.wlm').is_file())
            mf = json.loads((mod_out / 'mixmod.manifest.json').read_text(encoding='utf-8'))
            self.assertEqual(mf['required_capabilities'], caps)
            resolved = module_manifest.resolve_card_set([mf], 'zr-c110')
            self.assertTrue(resolved['passed'], resolved)

            # Re-running without --overwrite fails; with --overwrite succeeds!
            r_dup = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            self.assertNotEqual(r_dup.returncode, 0)
            r_ow = subprocess.run([*cmd, '--overwrite'], capture_output=True, text=True, timeout=60)
            self.assertEqual(r_ow.returncode, 0, r_ow.stdout + r_ow.stderr)

            # Portable module with multi-target FNOR v2 --nor + --nor-pin
            fnor_v2 = nor_file.pack_nor_multi([
                (bytes([0x11] * 32), [(0x160000, b'\x01\x02\x03\x04', None)]),
                (bytes([0x22] * 32), [(0x160000, b'\x05\x06\x07\x08', None)]),
            ])
            nor_path = td / 'multi.nor'
            nor_path.write_bytes(fnor_v2)
            port_out = td / 'out_portable'
            r_p = subprocess.run([
                sys.executable, '-B', str(ROOT / 'host/build_sdk_module.py'),
                str(main_c), '--source', str(helper_s), '--source', str(helper_cpp),
                '--portable', '--id', 'portnor',
                '--nor', 'multi.nor', '--nor-pin', str(nor_path),
                '--emit-manifest', '--output-dir', str(port_out),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(r_p.returncode, 0, r_p.stdout + r_p.stderr)
            pmf = json.loads((port_out / 'portnor.manifest.json').read_text(encoding='utf-8'))
            self.assertTrue(pmf['portable'])
            self.assertTrue(pmf['nor_overlays'][0]['multi_target'])

            # export-sdk out-of-tree + --overwrite
            sdk_out = td / 'sdk_dir'
            r_s1 = subprocess.run([sys.executable, '-B', str(ROOT / 'fenestra.py'), 'export-sdk', '--output', str(sdk_out)],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(r_s1.returncode, 0, r_s1.stdout + r_s1.stderr)
            r_s2 = subprocess.run([sys.executable, '-B', str(ROOT / 'fenestra.py'), 'export-sdk', '--output', str(sdk_out), '--overwrite'],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(r_s2.returncode, 0, r_s2.stdout + r_s2.stderr)

            # symbolize_module --timeout validation
            r_sym = subprocess.run([sys.executable, '-B', str(ROOT / 'host/symbolize_module.py'),
                                    '--elf', str(main_c), '--base', '0x1000', '--pc', '0x1004', '--timeout', '0'],
                                   capture_output=True, text=True, timeout=30)
            self.assertNotEqual(r_sym.returncode, 0)


if __name__ == '__main__':
    unittest.main()
