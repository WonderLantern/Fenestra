"""USB Debug 9/9 Parity & Scale-4 About/Easter-Egg E2E Suite (FxCorePort v4).

Directly compiles unmodified v4 Core C11 sources:
  - ``src/platform/common/port_ptp_shell.c``
  - ``src/platform/common/port_observation.c``
  - ``src/platform/common/port_about_ui.c``
  - ``src/ptp.c``, ``src/native_ptp.c``, ``src/ptp_device_info.c``
  - ``src/observation.c``, ``src/native_rtos.c``, ``src/native_linux.c``
  - ``src/transfers.c``, ``src/sha256.c``, ``src/memory.c``
  - ``src/native_menu.c``, ``src/text_fit.c``, ``src/text_page.c``, ``src/text_regions.c``

under GCC ``-std=c11 -O1 -g -Wall -Wextra -Werror`` with ASan+UBSan (and TSan
for multi-thread concurrency), and drives them end-to-end through the REAL
unmodified Python host tools (``host/ptp_client.py``, ``host/ptp_rtos.py``,
``host/ptp_linux.py``, ``host/ptp_observe.py``, ``host/ptp_identity.py``).

Coverage matrix (Wave-5 Scales 1/2/3/4):
  1. Zero-mock live ``port_ptp_shell.c`` + ``port_observation.c`` wiring for ALL 9/9
     ``FX_PTP_CAPABILITIES = 511u`` operations + Capability Truth Invariant
     (unknown/unadvertised ops 0, 10, 15, 65535 -> ``FX_PTP_UNSUPPORTED (5)``).
  2. Live ``fx_port_ptp_ensure_buffers()`` / ``fx_port_ptp_try_detach_buffers()`` /
     ``fx_port_ptp_set_enabled()`` / ``fx_ptp_attach_buffers()`` /
     ``fx_ptp_detach_buffers()`` anchored to 5-ROM disassembly
     (``capacity() = 0x1FFFF8``, 0 calls to ``payload()`` during sizing/attach,
     stepped OOM fallback 256K -> 64K -> 16K -> inline 1K, busy-job refusal,
     zero-UAF detach under ASan & TSan).
  3. Live ``OBSERVATION (8)`` Template 1 (ZR 10 segments) AND generic Template 2
     (1..16 custom ``(address, bytes)`` segments with ``svc.observation == NULL``
     AND ``!= NULL``, invalid bounds/counts/overflows, offline disconnect survival,
     local revoke override, source read fault, real ``host/ptp_observe.py`` CLI).
  4. Live Scale-4 7-row About Page (``FX_NATIVE_ABOUT_PAGE``) + independent
     Fenestra/Port ``FxAboutEasterEgg`` gating (NULL, non-NULL empty, Fenestra-only,
     Port-only, both populated) compiled against real ``port_about_ui.c``.
  5. 5/5 target registry & v4 Core ABI contract check.

Note: All tests are host-compiled C + Python E2E verification; ``physical_qualified``
remains ``False`` until validated on physical camera hardware.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

_ENV_ROOT = os.environ.get('FENESTRA_TEST_ROOT', '').strip()
ROOT = Path(_ENV_ROOT).resolve() if _ENV_ROOT else Path(__file__).resolve().parents[1]
if str(ROOT / 'tests') not in sys.path:
    sys.path.insert(0, str(ROOT / 'tests'))
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))

import _native_runner as nr  # noqa: E402
from _native_runner import (  # noqa: E402
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    ensure_tsan_ready,
    is_native_posix,
    run_cmd,
    runner_prefix,
    to_runner_path,
    tsan_exec_prefix,
)
from profile_registry import builder_specs, observation_specs  # noqa: E402
from ptp_client import BackendError, Client, PtpError  # noqa: E402
from ptp_linux import LinuxBridge  # noqa: E402
from ptp_observe import Observation  # noqa: E402
from ptp_rtos import RtosDebug  # noqa: E402

TMP_ROOT = default_tmp_root()


def _c_bridge_source() -> str:
    """Return C11 harness linking unmodified v4 Core port_ptp_shell.c + port_observation.c."""
    obs_spec = next(iter(observation_specs().values()))
    base_bytes = bytes.fromhex(obs_spec['base_sha256'])
    pkg_bytes = bytes.fromhex(obs_spec['package_sha256'])
    segs = obs_spec['segments']
    seg_init = ',\n    '.join(
        f'{{{addr:#x}ULL, {size}u, 0u}}' for _label, addr, size in segs
    )
    base_arr = ', '.join(f'0x{b:02x}u' for b in base_bytes)
    pkg_arr = ', '.join(f'0x{b:02x}u' for b in pkg_bytes)

    return r'''
#include <assert.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "port_state.h"
#include "fenestra_core_port.h"
#include "fenestra_memory.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_ptp.h"
#include "fenestra_native_rtos.h"
#include "fenestra_observation.h"
#include "fenestra_ptp.h"
#include "fenestra_sha256.h"

/* ---------------- Global v4 Core state & counters ---------------- */
static FxPortState g_port_state;
static FxPtp g_ptp;
static FxRtos g_rtos;
static FxLinuxBridge g_linux;
static FxObservation g_obs;
static int g_active = 1;

static uint8_t g_usb_dma_buf[2u * 1024u * 1024u];
static uint32_t g_usb_capacity = 0x1FFFF8u; /* Exact 5-ROM stock PTP_LEN_FN immediate */
static uint8_t g_usb_incoming[12];
static uint32_t g_last_resp_code = 0u;
static uint8_t g_last_sent[FX_PTP_MAX_FRAME + 64u];
static uint32_t g_last_sent_len = 0u;
static uint32_t g_payload_fn_calls = 0u;
static uint32_t g_capacity_fn_calls = 0u;
static volatile uint32_t g_usb_session_id = 1u;
static uint8_t g_stock_ops[64];
static uint32_t g_disconnect_count = 0u;

/* Heap slab tracking for fx_port_allocate/fx_port_release + OOM injection */
static uint32_t g_slab_alloc_live = 0u;
static uint32_t g_oom_limit_bytes = UINT32_MAX;
static int g_task_start_fail = 0;
static FxObservation *g_active_obs_ptr = &g_obs;
static void (*g_captured_obs_fn)(void *) = NULL;
static void *g_captured_obs_arg = NULL;
static jmp_buf g_obs_worker_jmp;
static int g_obs_worker_jmp_active = 0;
static int g_obs_alloc_race_inject = 0;
static int g_obs_start_reenter = 0;
static FxObservation g_obs_reenter_tmp;
static uint32_t g_obs_reenter_rc = 0u;
static int g_pool_corrupt_w0 = 0;
static int g_pool_corrupt_w28 = 0;
static uint32_t g_board_delay_calls = 0u;
static int g_board_delay_unlock_and_enable = 0;
static int32_t mock_board_task_delay(uint32_t ticks) {
    (void)ticks;
    ++g_board_delay_calls;
    if (g_board_delay_unlock_and_enable && g_board_delay_calls == 1u) {
        atomic_store_explicit(&g_ptp.enabled, 1u, memory_order_release);
        atomic_store_explicit(&g_port_state.ptp_ext_lock, 0u, memory_order_release);
    }
    return 0;
}

/* Target-pinned ZR observation identity for real host/ptp_observe.py validation */
static const uint8_t g_app_sha[32] = { __BASE_ARR__ };
static const uint8_t g_pkg_sha[32] = { __PKG_ARR__ };
static const uint8_t g_build_sha[32] = {
    0x10u,0x21u,0x32u,0x43u,0x54u,0x65u,0x76u,0x87u,
    0x98u,0xa9u,0xbau,0xcbu,0xdcu,0xedu,0xfeu,0x0fu,
    0x11u,0x22u,0x33u,0x44u,0x55u,0x66u,0x77u,0x88u,
    0x99u,0xaau,0xbbu,0xccu,0xddu,0xeeu,0xffu,0x01u
};
static const FxPtpIdentity g_identity = {
    .firmware = 110u,
    .capabilities = FX_PTP_CAPABILITIES, /* 511u = all 9/9 ops */
    .flags = 1u | 2u | FX_PTP_FLAG_CONTROL,
    .model = "ZR",
    .revision = "C 1.10",
    .application = g_app_sha,
    .module_target = g_pkg_sha,
    .build = g_build_sha,
};

/* ---------------- Native PTP profile callbacks (v4 thin Port: NULL .state/.active/.disconnect) ---------------- */
static uint8_t *ptp_payload_cb(void) {
    ++g_payload_fn_calls;
    return g_usb_dma_buf;
}
static uint32_t ptp_capacity_cb(void) {
    ++g_capacity_fn_calls;
    return g_usb_capacity;
}
static const uint8_t *ptp_incoming_cb(void) { return g_usb_incoming; }
static void ptp_response_cb(const uint8_t *q, uint32_t code, uint32_t a, const void *b, uint32_t m) {
    (void)q; (void)a; (void)b; (void)m;
    g_last_resp_code = code;
}
static uint32_t ptp_send_cb(const uint8_t *q, const uint8_t *buf, uint32_t n, uint32_t timeout) {
    (void)q; (void)timeout;
    if (n <= sizeof(g_last_sent)) {
        memcpy(g_last_sent, buf, n);
        g_last_sent_len = n;
        return 1u;
    }
    return 0u;
}
static const FxNativePtpDescriptor *ptp_orig_lookup_cb(uint32_t op) { (void)op; return NULL; }
static void ptp_orig_session_cb(uint32_t s) { g_usb_session_id = s; }
static uint32_t ptp_orig_ops_cb(uint8_t *out, uint32_t cap, const uint8_t *ops) {
    (void)out; (void)cap; (void)ops; return 0u;
}
static _Atomic uint64_t g_obs_conn_epoch = 1u;

const FxNativePtpProfile fx_native_ptp_profile = {
    .state = NULL,
    .active = NULL,
    .payload = ptp_payload_cb,
    .capacity = ptp_capacity_cb,
    .incoming = ptp_incoming_cb,
    .response = ptp_response_cb,
    .send = ptp_send_cb,
    .original_lookup = ptp_orig_lookup_cb,
    .original_session = ptp_orig_session_cb,
    .original_operations = ptp_orig_ops_cb,
    .disconnect = NULL,
    .session = &g_usb_session_id,
    .operations = g_stock_ops,
    .operations_capacity = sizeof(g_stock_ops),
};

/* ---------------- Native RTOS profile callbacks (v4 thin Port: NULL .state/.ptp) ---------------- */
static _Alignas(4096) uint8_t g_rtos_ram[131072];
static uint32_t g_rtos_mmu_attr = 0x24u;
static uint32_t g_rtos_inv_calls = 0u;
static void rtos_cmd_cb(const char *cmd, char *args) {
    char msg[128];
    snprintf(msg, sizeof(msg), "CMD:%s:%s\n", cmd ? cmd : "", args ? args : "");
    (void)fx_rtos_vprintf(msg, NULL, (uintptr_t)&g_rtos.stack[1024]);
}
static int32_t rtos_fmt_cb(char *buf, uint64_t n, const char *fmt, const void *ap) {
    (void)ap;
    if (n > 1u && fmt) {
        size_t len = strlen(fmt);
        if (len >= n) len = (size_t)n - 1u;
        memcpy(buf, fmt, len);
        buf[len] = '\0';
    }
    return 0;
}
static int32_t rtos_create_cb(const FxRtosNativeTask *t) { (void)t; return 42; }
static int32_t rtos_resume_cb(int32_t tid) { (void)tid; return 0; }
static int32_t rtos_delay_cb(uint32_t ms) { (void)ms; return 0; }
static void *rtos_alloc_cb(uint32_t bytes, uint32_t flags) {
    (void)flags;
    size_t sz = ((size_t)bytes + 4095u) & ~(size_t)4095u;
    if (!sz) sz = 4096u;
    void *p = aligned_alloc(4096u, sz);
    if (p) memset(p, 0, sz);
    return p;
}
static void rtos_release_cb(void *p) { free(p); }
static int32_t rtos_mmu_attr_cb(uint64_t va, uint32_t *out) { (void)va; *out = g_rtos_mmu_attr; return 0; }
static int32_t rtos_mmu_prot_cb(uint64_t va, uint64_t bytes, uint32_t attr) { (void)va; (void)bytes; g_rtos_mmu_attr = attr; return 0; }
static void rtos_mmu_inv_cb(void) { ++g_rtos_inv_calls; }

const FxNativeRtosProfile fx_native_rtos_profile = {
    .state = NULL,
    .ptp = NULL,
    .command = rtos_cmd_cb,
    .format = rtos_fmt_cb,
    .create = rtos_create_cb,
    .resume = rtos_resume_cb,
    .delay = rtos_delay_cb,
    .allocate = rtos_alloc_cb,
    .release = rtos_release_cb,
    .mmu_attributes = rtos_mmu_attr_cb,
    .mmu_protect = rtos_mmu_prot_cb,
    .mmu_invalidate = rtos_mmu_inv_cb,
};

static uint64_t test_native_callee(uint64_t a, uint64_t b, uint64_t c, uint64_t d,
                                   uint64_t e, uint64_t f, uint64_t g, uint64_t h) {
    return a * 10u + b + c + d + e + f + g + h;
}

/* Host-safe implementation of fx_rtos_debug() called directly by port_ptp_shell.c */
uint32_t fx_rtos_debug(const uint8_t *in, uint32_t bytes, uint8_t *out, uint32_t *n) {
    if (bytes < 4u) return FX_PTP_ARGUMENT;
    uint32_t op = fx_ptp_get32(in);
    if (op >= 4u && op <= FX_RTOS_OP_CALL_EXT_RESULT)
        return fx_rtos_request(in, bytes, out, n);
    in += 4u; bytes -= 4u;
    if (op == 0u) {
        if (bytes) return FX_PTP_ARGUMENT;
        memset(out, 0, 96u); memcpy(out, "FXT1", 4u); fx_ptp_put32(out + 4u, 1u);
        fx_ptp_put32(out + 8u, 63u | 64u | 128u);
        fx_ptp_put64(out + 16u, 0x4u);
        fx_ptp_put64(out + 88u, 24000000u);
        *n = 96u; return FX_PTP_OK;
    }
    if (op == 1u) {
        if (bytes != 12u || fx_ptp_get32(in + 8u) > 1u) return FX_PTP_ARGUMENT;
        uint64_t addr = fx_ptp_get64(in);
        uint64_t base = (uint64_t)(uintptr_t)g_rtos_ram;
        uint64_t par = (addr >= base && addr < base + sizeof(g_rtos_ram))
            ? ((UINT64_C(0xff) << 56) | (addr & UINT64_C(0x0000fffffffff000)))
            : 1u;
        fx_ptp_put64(out, par); *n = 8u; return FX_PTP_OK;
    }
    if (op == 2u || op == 3u) {
        if (bytes < 12u) return FX_PTP_ARGUMENT;
        uint32_t p_lim = fx_ptp_payload_limit(&g_ptp);
        uint32_t max_rw = p_lim > 16u ? p_lim - 16u : 0u;
        uint64_t addr = fx_ptp_get64(in); uint32_t cnt = fx_ptp_get32(in + 8u);
        if (!cnt || cnt > max_rw || (op == 2u ? bytes != 12u : bytes != 12u + cnt)) return FX_PTP_ARGUMENT;
        uint64_t base = (uint64_t)(uintptr_t)g_rtos_ram;
        int ok_range = (addr >= base && addr <= base + sizeof(g_rtos_ram) && cnt <= (base + sizeof(g_rtos_ram)) - addr);
        for (uint32_t si = 0u; !ok_range && si < FX_RTOS_BIN_SLOTS; ++si) {
            if (g_rtos.binaries[si].state != FX_RTOS_BIN_EMPTY && g_rtos.binaries[si].address) {
                uint64_t sb = g_rtos.binaries[si].address;
                uint64_t sl = g_rtos.binaries[si].span;
                if (addr >= sb && addr <= sb + sl && cnt <= (sb + sl) - addr) ok_range = 1;
            }
        }
        if (!ok_range) return FX_PTP_ARGUMENT;
        if (op == 2u) {
            memcpy(out, (const void *)(uintptr_t)addr, cnt); *n = cnt;
        } else {
            memcpy((void *)(uintptr_t)addr, in + 12u, cnt); fx_ptp_put32(out, cnt); *n = 4u;
        }
        return FX_PTP_OK;
    }
    return FX_PTP_UNSUPPORTED;
}

/* ---------------- Native Linux bridge profile callbacks ---------------- */
static _Alignas(4096) uint8_t g_linux_pool[512u * 1024u];
static uint32_t g_linux_pool_off = 0u;
static volatile uint8_t g_linux_ready_flag = 1u;
static volatile uint64_t g_linux_pool_addr = 0u;
static volatile uint32_t g_linux_pool_sz = sizeof(g_linux_pool);
static _Atomic uintptr_t g_linux_cb_slot = 0u;
static volatile uintptr_t g_linux_queue_ptr = 0u;
static char g_last_linux_cmd[1024];

static uint32_t lin_receive_cb(uint32_t kind, const uint8_t *msg) { (void)kind; (void)msg; return 0u; }
static uint8_t *lin_alloc_cb(uint32_t bytes) {
    uint32_t aligned = (bytes + 4095u) & ~4095u;
    if (g_linux_pool_off + aligned > sizeof(g_linux_pool)) return NULL;
    uint8_t *p = g_linux_pool + g_linux_pool_off;
    g_linux_pool_off += aligned;
    memset(p, 0, aligned);
    return p;
}
static void lin_release_cb(void *p) { (void)p; }
static int32_t lin_offset_cb(const void *p) {
    uintptr_t pa = (uintptr_t)p, base = (uintptr_t)g_linux_pool;
    if (pa < base || pa >= base + sizeof(g_linux_pool)) return -1;
    return (int32_t)(pa - base);
}
static int32_t lin_try_lock_cb(void *l) { (void)l; return 0; }
static int32_t lin_unlock_cb(void *l) { (void)l; return 0; }
static int32_t lin_enqueue_cb(uintptr_t q, const void *msg, uint32_t n) {
    (void)q; (void)n;
    const uint8_t *m = (const uint8_t *)msg;
    uint32_t off = fx_ptp_get32(m + 8u);
    if (off < sizeof(g_linux_pool)) {
        const char *s = (const char *)(g_linux_pool + off);
        size_t len = 0u, lim = sizeof(g_last_linux_cmd) - 1u;
        while (len < lim && off + len < sizeof(g_linux_pool) && s[len]) ++len;
        memcpy(g_last_linux_cmd, s, len);
        g_last_linux_cmd[len] = '\0';
    }
    return 0;
}
static int32_t lin_notify_cb(uintptr_t q) { (void)q; return 0; }

const FxNativeLinuxProfile fx_native_linux_profile = {
    .state = NULL,
    .ptp = NULL,
    .ready = &g_linux_ready_flag,
    .pool_address = &g_linux_pool_addr,
    .pool_size = &g_linux_pool_sz,
    .callback = &g_linux_cb_slot,
    .queue = &g_linux_queue_ptr,
    .pool = (uint64_t)(uintptr_t)g_linux_pool,
    .queue_block_end = (uint64_t)(uintptr_t)g_linux_pool + sizeof(g_linux_pool),
    .pool_bytes = sizeof(g_linux_pool),
    .bootstrap_token = "FXL3",
    .receive = lin_receive_cb,
    .allocate = lin_alloc_cb,
    .release = lin_release_cb,
    .offset = lin_offset_cb,
    .try_lock = lin_try_lock_cb,
    .unlock = lin_unlock_cb,
    .enqueue = lin_enqueue_cb,
    .notify = lin_notify_cb,
    .release_opcode = 0x10u,
    .release_zero_offset = 0u,
};

/* ---------------- Observation Template 1 & Template 2 backing ---------------- */
static const FxObservationSegment g_obs_segs[FX_OBS_SEGMENTS] = {
    __SEG_INIT__
};
static FxPortObservationProfile g_obs_prof = {
    .segments = g_obs_segs,
    .segment_count = FX_OBS_SEGMENTS,
    .io_flags = FX_OBS_IO_PARAMETERIZED | FX_OBS_IO_VERIFY_PAIR,
    .describe_caps = 15u,
    .pool_start = UINT64_C(0x8af5d9c00),
    .pool_end = UINT64_C(0x8f025fc00),
    .verify_mgr_entry = 0x41239374u,
    .verify_pool_stride = 0x8a3400u,
    .verify_pool_w0 = 512u,
    .verify_pool_w1 = 0x40c86000u,
    .verify_pool_count = 120u,
    .verify_seg_a0 = 0u, .verify_seg_a1 = 8u,
    .verify_seg_b0 = 4u, .verify_seg_b1 = 9u,
};
static uint64_t g_obs_ticks = 1u;
static int g_obs_read_fail = 0;

/* Host-safe fx_rtos_read() called directly by port_observation.c */
int fx_rtos_read(uint64_t addr, uint32_t bytes, uint8_t *dst, uint64_t *par) {
    if (g_obs_read_fail) { if (par) *par = 1u; return 0; }
    if (par) *par = (UINT64_C(0xff) << 56) | (addr & UINT64_C(0x0000fffffffff000));
    /* Host RAM range for Template 2 generic custom-segment tests */
    uint64_t ram_lo = (uint64_t)(uintptr_t)g_rtos_ram;
    uint64_t ram_hi = ram_lo + sizeof(g_rtos_ram);
    if (addr >= ram_lo && addr <= ram_hi && bytes <= ram_hi - addr) {
        memcpy(dst, (const void *)(uintptr_t)addr, bytes);
        return 1;
    }
    /* Template 1 ZR fixed-segment addresses */
    memset(dst, 0, bytes);
    if (addr == g_obs_segs[3].address && bytes == 32u) {
        fx_ptp_put32(dst + 0, g_pool_corrupt_w0 ? 999u : 512u);
        fx_ptp_put32(dst + 4, 0x40c86000u);
        fx_ptp_put32(dst + 8, 0x8a3400u);
        fx_ptp_put32(dst + 12, 120u);
        fx_ptp_put64(dst + 16, UINT64_C(0x8af5d9c00));
        fx_ptp_put32(dst + 24, 1u);
        fx_ptp_put32(dst + 28, g_pool_corrupt_w28 ? 8u : 7u);
        return 1;
    }
    if (addr == g_obs_segs[5].address && bytes == 64u) {
        fx_ptp_put32(dst + 0, 1u);
        fx_ptp_put64(dst + 16, 0x41239374u);
        return 1;
    }
    for (uint32_t i = 0u; i < FX_OBS_SEGMENTS; ++i) {
        if (addr == g_obs_segs[i].address && bytes == g_obs_segs[i].bytes) {
            for (uint32_t k = 0u; k < bytes; ++k) dst[k] = (uint8_t)((addr + k) & 0xffu);
            return 1;
        }
    }
    if (par) *par = 1u;
    return 0;
}

static uint64_t step_obs_clock_cb(void *c) { (void)c; return g_obs_ticks; }
static int step_obs_read_cb(void *c, uint64_t a, uint32_t n, uint8_t *dst, uint64_t *par) {
    (void)c; return fx_rtos_read(a, n, dst, par);
}
static int step_obs_verify_cb(const uint8_t *const *payloads, uint32_t count) {
    if (count != FX_OBS_SEGMENTS) return 0;
    const uint8_t *pool = payloads[3], *mgr = payloads[5];
    int ok = fx_ptp_get32(pool) == 512u && fx_ptp_get32(pool + 4) == 0x40c86000u &&
             fx_ptp_get32(pool + 8) == 0x8a3400u && fx_ptp_get32(pool + 12) == 120u &&
             fx_ptp_get64(pool + 16) == UINT64_C(0x8af5d9c00) &&
             fx_ptp_get32(pool + 24) == 1u && fx_ptp_get32(pool + 28) == 7u &&
             fx_ptp_get32(mgr) == 1u && fx_ptp_get64(mgr + 16) == 0x41239374u;
    int eq = !memcmp(payloads[0], payloads[8], 408u) && !memcmp(payloads[4], payloads[9], 192u);
    return (ok ? 1 : 0) | (eq ? 2 : 0);
}

/* ---------------- Live FxPortState workers & residents for REAL port_ptp_shell.c ---------------- */
#define MAX_TEST_SLOTS 40u
struct FxPortModuleWorker {
    uint32_t phase;
    FxPortExecContext exec;
    const uint8_t *img;
    uint32_t img_bytes, entry_off, pkg_bytes;
};
struct FxResident {
    uint32_t phase;
    FxPlatformOwner owner;
};
static uint8_t g_region_big_img[98304];    /* 96 KiB for >64 KiB READ_REGION tests */
static uint8_t g_region_res_img[4096];     /* 4 KiB live resident image */
static struct FxPortModuleWorker g_workers_storage[MAX_TEST_SLOTS];
static struct FxResident g_residents_storage[MAX_TEST_SLOTS];
static FxPortModuleWorker *g_worker_ptrs[MAX_TEST_SLOTS];
static FxResident *g_resident_ptrs[MAX_TEST_SLOTS];

uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { return w ? w->phase : FX_PORT_WORKER_EMPTY; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) {
    return w ? &w->exec.diagnostics : NULL;
}
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **start, uint32_t *size,
                                uint32_t *entry_offset, uint32_t *package_bytes) {
    if (!w || !w->img || !w->img_bytes) return 0;
    if (start) *start = w->img;
    if (size) *size = w->img_bytes;
    if (entry_offset) *entry_offset = w->entry_off;
    if (package_bytes) *package_bytes = w->pkg_bytes;
    return 1;
}
uint32_t fx_resident_phase(const FxResident *r) { return r ? r->phase : FX_RESIDENT_EMPTY; }
FxPlatformOwner *fx_resident_owner(FxResident *r) { return r ? &r->owner : NULL; }

static void configure_live_owners(uint32_t count) {
    if (count > MAX_TEST_SLOTS) count = MAX_TEST_SLOTS;
    memset(g_worker_ptrs, 0, sizeof(g_worker_ptrs));
    memset(g_resident_ptrs, 0, sizeof(g_resident_ptrs));
    for (uint32_t i = 0u; i < count; ++i) {
        if (count >= 16u && i == 1u) continue; /* sparse retired owner slot 1 (owner 2) */
        if (i == 0u) {
            /* Slot 0: active EL0 worker with 96 KiB image & live diagnostics */
            g_workers_storage[0] = (struct FxPortModuleWorker){
                .phase = FX_PORT_WORKER_ACTIVE,
                .exec = {
                    .diagnostics = { .invocations = 12u, .context_checks = 4u, .context_errors = 0u,
                                     .faults = 1u, .esr = 0x96000004ULL, .elr = 0x40001000ULL, .far = 0xdeadbeefULL },
                    .user_entries = 5u, .user_exits = 5u,
                },
                .img = g_region_big_img, .img_bytes = sizeof(g_region_big_img),
                .entry_off = 0x100u, .pkg_bytes = 2048u,
            };
            g_worker_ptrs[0] = &g_workers_storage[0];
        } else if ((count == 2u && i == 1u) || (count >= 16u && i == 2u)) {
            /* Live native EL1 resident owner */
            memset(&g_residents_storage[i], 0, sizeof(g_residents_storage[i]));
            g_residents_storage[i].phase = FX_RESIDENT_RUNNING;
            g_residents_storage[i].owner.module_image = g_region_res_img;
            g_residents_storage[i].owner.module_bytes = sizeof(g_region_res_img);
            g_resident_ptrs[i] = &g_residents_storage[i];
        } else {
            g_workers_storage[i] = (struct FxPortModuleWorker){
                .phase = FX_PORT_WORKER_ACTIVE,
                .exec = { .diagnostics = { .invocations = 1u }, .user_entries = 1u, .user_exits = 1u },
                .img = g_region_res_img, .img_bytes = sizeof(g_region_res_img),
                .entry_off = 0x40u, .pkg_bytes = 512u,
            };
            g_worker_ptrs[i] = &g_workers_storage[i];
        }
    }
    g_port_state.workers = g_worker_ptrs;
    g_port_state.residents = g_resident_ptrs;
    atomic_store_explicit(&g_port_state.modules, count, memory_order_release);
}

/* ---------------- v4 Core runtime linkage for port_ptp_shell.c & port_observation.c ---------------- */
static FxPortHal g_hal = {
    .comm = {
        .ptp_capabilities = FX_PTP_CAPABILITIES,
        .ptp_identity = &g_identity,
    },
};
static FxPortBoardProfile g_board = {
    .model = "ZR",
    .version = "C 1.10",
    .tag = "zr-c110",
    .boot_flag_path = "A:\\FENESTRA\\BOOT",
    .startup_slot0_path = "A:\\FENESTRA\\S0",
    .startup_slot1_path = "A:\\FENESTRA\\S1",
    .application_sha256 = { __BASE_ARR__ },
    .module_identity = { __PKG_ARR__ },
    .record_identity = 0x5a520110u,
    .ptp_version_code = 110u,
    .ddr_min = UINT64_C(0x1000),
    .ddr_max = UINT64_C(0x7fffffffffff),
};
static const FxNativeDisplayProfile g_disp_prof = {
    .ram_begin = UINT64_C(0x1000),
    .ram_end = UINT64_C(0x7fffffffffff),
};
static FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = (uint32_t)sizeof(FxPortServicesV4),
    .hal = &g_hal,
    .board = &g_board,
    .observation = &g_obs_prof,
    .display_ui = {
        .display = &g_disp_prof,
    },
    .comm = {
        .ptp = &fx_native_ptp_profile,
        .linux_ipc = &fx_native_linux_profile,
        .rtos = &fx_native_rtos_profile,
        .startup_files = NULL,
    },
};

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_port_state; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
FxRtos *fx_port_menu_rtos(void) { return &g_rtos; }
FxLinuxBridge *fx_port_menu_linux(void) { return &g_linux; }
int fx_port_menu_ptp_active(void) { return g_active; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return NULL; }
char fx_core_boot_drive(void) { return 'A'; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p; (void)f; (void)a; return -1; }
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; return 1u; }
int32_t fx_native_mmu_query_attr_locked(FxNativeMmuContext *src, int32_t (*st)(void *), int32_t (*su)(void *),
    int32_t (*ca)(void *, uint64_t, uint32_t *, int32_t), uint64_t va, uint32_t *out) {
    (void)src; (void)st; (void)su; (void)ca; (void)va; if (out) *out = g_rtos_mmu_attr; return 0;
}
int32_t fx_native_mmu_protect_all_roots(FxNativeMmuContext *src, int32_t (*st)(void *), int32_t (*su)(void *),
    int32_t (*cp)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t), uint64_t va, uint64_t b, uint32_t attr) {
    (void)src; (void)st; (void)su; (void)cp; (void)va; (void)b; g_rtos_mmu_attr = attr; return 0;
}
FxObservation *fx_port_menu_observation(int create) { (void)create; return g_active_obs_ptr; }
uint64_t fx_port_menu_observation_boot(void) { return 0x11223344ULL; }
uint64_t fx_port_menu_observation_disconnect_epoch(int bump) {
    if (bump) {
        ++g_disconnect_count;
        return atomic_fetch_add_explicit(&g_obs_conn_epoch, 1u, memory_order_acq_rel) + 1u;
    }
    return atomic_load_explicit(&g_obs_conn_epoch, memory_order_acquire);
}
uint64_t fx_port_startup_token(void *ctx) { (void)ctx; return 0x55667788ULL; }
FxResult fx_port_task_start(FxPortTaskScope *scope, void (*entry)(void *), void *arg, void *stack, uint32_t stack_bytes) {
    (void)stack; (void)stack_bytes;
    g_captured_obs_fn = entry;
    g_captured_obs_arg = arg;
    if (g_obs_start_reenter) {
        g_obs_start_reenter = 0;
        /* Re-enter while os->created == 1 and os->task == 0 -> kills port_observation.c:146 > -> >=! */
        fx_observation_init(&g_obs_reenter_tmp);
        FxObservation *prev = g_active_obs_ptr;
        g_active_obs_ptr = &g_obs_reenter_tmp;
        uint8_t rreq[4u + 16u + 24u + 16u], rout[256];
        uint32_t rn = sizeof(rout);
        memset(rreq, 0, sizeof(rreq));
        fx_ptp_put32(rreq, FX_OBS_ARM);
        memset(rreq + 4u, 0x99, 16u);
        fx_ptp_put32(rreq + 20u, FX_OBS_TEMPLATE_CUSTOM);
        fx_ptp_put32(rreq + 24u, 100u); fx_ptp_put32(rreq + 28u, 5000u); fx_ptp_put32(rreq + 32u, 1u);
        fx_ptp_put32(rreq + 40u, 1u);
        fx_ptp_put64(rreq + 44u, (uint64_t)(uintptr_t)g_rtos_ram);
        fx_ptp_put32(rreq + 52u, 16u);
        g_obs_reenter_rc = fx_port_observation_request(&g_port_state, rreq, sizeof(rreq), rout, &rn);
        g_active_obs_ptr = prev;
    }
    if (g_task_start_fail) return FX_IO;
    if (scope) scope->id = 77;
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t ticks) {
    (void)ticks;
    if (g_obs_worker_jmp_active) {
        g_obs_worker_jmp_active = 0;
        longjmp(g_obs_worker_jmp, 1);
    }
    return FX_OK;
}

void *fx_port_allocate(uint32_t bytes) {
    if (bytes > g_oom_limit_bytes) return NULL;
    if (g_obs_alloc_race_inject && bytes >= 16384u && g_port_state.obs_state == NULL) {
        g_obs_alloc_race_inject = 0;
        /* Simulate a winning peer populating g_port_state.obs_state before CAS in obs_ensure_state! */
        void *winner = calloc(1u, bytes);
        assert(winner != NULL);
        ++g_slab_alloc_live;
        __atomic_store_n(&g_port_state.obs_state, (FxPortObservationState *)winner, __ATOMIC_RELEASE);
    }
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) ++g_slab_alloc_live;
    return p;
}
void fx_port_release(void *p) {
    if (!p) return;
    assert(g_slab_alloc_live > 0u);
    --g_slab_alloc_live;
    free(p);
}

/* ---------------- Helpers to drive native_ptp.c descriptors ---------------- */
static uint32_t native_hello(uint8_t out64[64]) {
    const FxNativePtpDescriptor *d = fx_port_ptp_lookup(FX_PTP_HELLO);
    assert(d != NULL);
    uint8_t cmd[12] = {0};
    fx_ptp_put32(cmd, 12u); cmd[4] = 1u; cmd[6] = (uint8_t)FX_PTP_HELLO; cmd[7] = (uint8_t)(FX_PTP_HELLO >> 8);
    g_last_resp_code = 0u; g_last_sent_len = 0u;
    d->execute(d, cmd);
    if (g_last_resp_code == 0x2001u && g_last_sent_len == 64u) memcpy(out64, g_last_sent, 64u);
    return g_last_resp_code;
}
static uint32_t native_submit(const uint8_t *frame, uint32_t frame_len) {
    const FxNativePtpDescriptor *d = fx_port_ptp_lookup(FX_PTP_SUBMIT);
    assert(d != NULL && d->buffer != NULL);
    uint8_t cmd[12] = {0};
    fx_ptp_put32(cmd, 12u); cmd[4] = 1u; cmd[6] = (uint8_t)FX_PTP_SUBMIT; cmd[7] = (uint8_t)(FX_PTP_SUBMIT >> 8);
    fx_ptp_put32(cmd + 8u, 99u);
    uint8_t *buf = NULL; uint32_t max_b = 0u;
    if (!d->buffer(d, cmd, &buf, &max_b)) return 0x2002u;
    if (frame_len > max_b) return 0x201du;
    memcpy(buf, frame, frame_len);
    fx_ptp_put32(g_usb_incoming, 12u + frame_len);
    g_usb_incoming[4] = 2u; g_usb_incoming[5] = 0u;
    g_usb_incoming[6] = (uint8_t)FX_PTP_SUBMIT; g_usb_incoming[7] = (uint8_t)(FX_PTP_SUBMIT >> 8);
    fx_ptp_put32(g_usb_incoming + 8u, 99u);
    g_last_resp_code = 0u;
    d->execute(d, cmd);
    return g_last_resp_code;
}
static uint32_t native_fetch(uint64_t sess, uint32_t req_id, uint32_t off, uint32_t max_len,
                             uint8_t *out, uint32_t *got) {
    const FxNativePtpDescriptor *d = fx_port_ptp_lookup(FX_PTP_FETCH);
    assert(d != NULL);
    uint8_t cmd[32] = {0};
    fx_ptp_put32(cmd, 32u); cmd[4] = 1u; cmd[6] = (uint8_t)FX_PTP_FETCH; cmd[7] = (uint8_t)(FX_PTP_FETCH >> 8);
    fx_ptp_put64(cmd + 12u, sess); fx_ptp_put32(cmd + 20u, req_id);
    fx_ptp_put32(cmd + 24u, off); fx_ptp_put32(cmd + 28u, max_len);
    g_last_resp_code = 0u; g_last_sent_len = 0u;
    d->execute(d, cmd);
    if (g_last_resp_code == 0x2001u && out && got) {
        memcpy(out, g_last_sent, g_last_sent_len);
        *got = g_last_sent_len;
    }
    return g_last_resp_code;
}
static uint32_t native_control(uint64_t sess, uint32_t req_id, uint32_t action, uint8_t out32[32]) {
    const FxNativePtpDescriptor *d = fx_port_ptp_lookup(FX_PTP_CONTROL);
    assert(d != NULL);
    uint8_t cmd[28] = {0};
    fx_ptp_put32(cmd, 28u); cmd[4] = 1u; cmd[6] = (uint8_t)FX_PTP_CONTROL; cmd[7] = (uint8_t)(FX_PTP_CONTROL >> 8);
    fx_ptp_put64(cmd + 12u, sess); fx_ptp_put32(cmd + 20u, req_id); fx_ptp_put32(cmd + 24u, action);
    g_last_resp_code = 0u; g_last_sent_len = 0u;
    d->execute(d, cmd);
    if (g_last_resp_code == 0x2001u && g_last_sent_len == 32u) memcpy(out32, g_last_sent, 32u);
    return g_last_resp_code;
}

static void init_all(void) {
    memset(&g_port_state, 0, sizeof(g_port_state));
    atomic_store_explicit(&g_port_state.phase, 4u, memory_order_release);
    atomic_store_explicit(&g_port_state.activation, 1u, memory_order_release);
    g_port_state.task.id = 77;
    memset(&g_rtos, 0, sizeof(g_rtos));
    memset(&g_linux, 0, sizeof(g_linux));
    fx_observation_init(&g_obs);
    fx_port_ptp_init(&g_ptp);
    g_linux_pool_addr = (uint64_t)(uintptr_t)g_linux_pool;
    g_linux_pool_off = 4096u;
    g_linux_queue_ptr = (uintptr_t)g_linux_pool;
    *(uintptr_t *)(g_linux_pool + 8u) = (uintptr_t)(g_linux_pool + 64u);
    atomic_store(&g_linux_cb_slot, (uintptr_t)lin_receive_cb);
    for (uint32_t i = 0u; i < sizeof(g_rtos_ram); ++i) g_rtos_ram[i] = (uint8_t)(i ^ 0xA5u);
    for (uint32_t i = 0u; i < sizeof(g_region_big_img); ++i) g_region_big_img[i] = (uint8_t)((i * 7u + 3u) & 0xffu);
    for (uint32_t i = 0u; i < sizeof(g_region_res_img); ++i) g_region_res_img[i] = (uint8_t)((i * 11u + 5u) & 0xffu);
    memset(g_stock_ops, 0, sizeof(g_stock_ops));
    fx_ptp_put32(g_stock_ops, 2u);
    g_stock_ops[4] = 0x01u; g_stock_ops[5] = 0x10u;
    g_stock_ops[6] = 0x02u; g_stock_ops[7] = 0x10u;
    configure_live_owners(2u);
}

static void cleanup_all(void) {
    fx_port_ptp_set_enabled(&g_port_state, 0);
    if (g_port_state.obs_state) {
        fx_port_release(g_port_state.obs_state);
        g_port_state.obs_state = NULL;
    }
}

/* ---------------- Direct C --self-verify (harvested by run_coverage_ledger.py) ---------------- */
static void run_self_verify(void) {
    init_all();
    /* 1. Pre-USB hazard check (#253): REAL fx_port_ptp_ensure_buffers MUST call capacity() ONLY, NEVER payload() */
    g_payload_fn_calls = 0u; g_capacity_fn_calls = 0u;
    g_usb_capacity = 0x1FFFF8u; /* 5-ROM stock capacity */
    fx_port_ptp_ensure_buffers(&g_port_state);
    assert(g_capacity_fn_calls == 1u && g_payload_fn_calls == 0u);
    assert(fx_ptp_payload_limit(&g_ptp) == FX_PTP_MAX_PAYLOAD);
    assert(g_port_state.ptp_ext_slab != NULL && g_slab_alloc_live == 1u);

    /* 2. Real fx_port_ptp_set_enabled(0) -> fx_port_ptp_try_detach_buffers -> fx_ptp_detach_buffers frees slab */
    fx_port_ptp_set_enabled(&g_port_state, 0);
    assert(g_port_state.ptp_ext_slab == NULL && g_slab_alloc_live == 0u);
    assert(fx_ptp_payload_limit(&g_ptp) == FX_PTP_PAYLOAD);

    /* 3. Clamp & alignment tests through real fx_port_ptp_ensure_buffers */
    g_usb_capacity = 16416u; /* 16384 + 32 */
    g_payload_fn_calls = 0u;
    fx_port_ptp_ensure_buffers(&g_port_state);
    assert(g_payload_fn_calls == 0u && fx_ptp_payload_limit(&g_ptp) == 16384u);
    fx_port_ptp_set_enabled(&g_port_state, 0);
    assert(g_slab_alloc_live == 0u && fx_ptp_payload_limit(&g_ptp) == FX_PTP_PAYLOAD);

    /* Small / below-min capacities stay cleanly on inline 1024 B */
    g_usb_capacity = 512u;
    fx_port_ptp_ensure_buffers(&g_port_state);
    assert(g_port_state.ptp_ext_slab == NULL && fx_ptp_payload_limit(&g_ptp) == FX_PTP_PAYLOAD);
    g_port_state.ptp_ext_tried = 0u;
    g_usb_capacity = 1056u;
    fx_port_ptp_ensure_buffers(&g_port_state);
    assert(g_port_state.ptp_ext_slab == NULL && fx_ptp_payload_limit(&g_ptp) == FX_PTP_PAYLOAD);

    /* Direct fx_ptp_attach_buffers & fx_ptp_detach_buffers edge cases */
    static uint8_t small_bufs[3u * (FX_PTP_HEADER + 4096u)];
    assert(fx_ptp_attach_buffers(NULL, small_bufs, small_bufs + 5000, small_bufs + 10000, 4096u) == FX_PTP_ARGUMENT);
    assert(fx_ptp_attach_buffers(&g_ptp, small_bufs, small_bufs + 16, small_bufs + 10000, 4096u) == FX_PTP_ARGUMENT);
    assert(fx_ptp_attach_buffers(&g_ptp, small_bufs, small_bufs + 4128, small_bufs + 8256, 4100u) == FX_PTP_ARGUMENT);
    assert(fx_ptp_attach_buffers(&g_ptp, small_bufs, small_bufs + 4128, small_bufs + 8256, 512u) == FX_PTP_ARGUMENT);
    assert(fx_ptp_attach_buffers(&g_ptp, small_bufs, small_bufs + 4128, small_bufs + 8256, FX_PTP_MAX_PAYLOAD + 64u) == FX_PTP_ARGUMENT);
    assert(fx_ptp_detach_buffers(NULL, NULL, NULL, NULL) == FX_PTP_ARGUMENT);

    uint32_t rounded = (20000u - FX_PTP_HEADER) & ~63u;
    assert(rounded == 19968u);
    uint8_t *rslab = (uint8_t *)calloc(3u, FX_PTP_HEADER + rounded);
    assert(rslab != NULL);
    assert(fx_ptp_attach_buffers(&g_ptp, rslab, rslab + FX_PTP_HEADER + rounded,
           rslab + 2u * (FX_PTP_HEADER + rounded), rounded) == FX_PTP_OK);
    /* #273 double-attach guard: attaching while ext buffers are already attached MUST fail with FX_PTP_BUSY */
    assert(fx_ptp_attach_buffers(&g_ptp, rslab, rslab + FX_PTP_HEADER + rounded,
           rslab + 2u * (FX_PTP_HEADER + rounded), rounded) == FX_PTP_BUSY);
    assert(fx_ptp_payload_limit(&g_ptp) == 19968u);
    uint8_t *o_req = NULL, *o_resp = NULL, *o_comp = NULL;
    assert(fx_ptp_detach_buffers(&g_ptp, &o_req, &o_resp, &o_comp) == FX_PTP_OK);
    assert(o_req == rslab && o_resp == rslab + FX_PTP_HEADER + rounded && o_comp == rslab + 2u * (FX_PTP_HEADER + rounded));
    assert(fx_ptp_payload_limit(&g_ptp) == FX_PTP_PAYLOAD);
    free(rslab);

    /* 4. Real stepped OOM fallback ladder: 256 KiB -> 64 KiB -> 16 KiB -> inline 1 KiB */
    g_usb_capacity = 0x1FFFF8u;
    g_port_state.ptp_ext_tried = 0u;
    g_oom_limit_bytes = 3u * (FX_PTP_HEADER + 65536u + 64u) + 64u; /* refuse 256K, allow 64K */
    fx_port_ptp_ensure_buffers(&g_port_state);
    assert(fx_ptp_payload_limit(&g_ptp) == 65536u && g_slab_alloc_live == 1u);
    fx_port_ptp_set_enabled(&g_port_state, 0);
    assert(g_slab_alloc_live == 0u);

    g_oom_limit_bytes = 3u * (FX_PTP_HEADER + 16384u + 64u) + 64u; /* refuse 256K & 64K, allow 16K */
    fx_port_ptp_ensure_buffers(&g_port_state);
    assert(fx_ptp_payload_limit(&g_ptp) == 16384u && g_slab_alloc_live == 1u);
    fx_port_ptp_set_enabled(&g_port_state, 0);
    assert(g_slab_alloc_live == 0u);

    g_oom_limit_bytes = 100u; /* refuse all tiers -> clean inline 1024 B fallback */
    fx_port_ptp_ensure_buffers(&g_port_state);
    assert(fx_ptp_payload_limit(&g_ptp) == FX_PTP_PAYLOAD && g_slab_alloc_live == 0u);
    g_oom_limit_bytes = UINT32_MAX;
    g_port_state.ptp_ext_tried = 0u;

    /* 5. Live 64 KiB ECHO through REAL fx_port_ptp_set_enabled(1) + fx_port_ptp_poll() + busy-job detach refusal */
    fx_port_ptp_set_enabled(&g_port_state, 1);
    assert(fx_ptp_payload_limit(&g_ptp) == FX_PTP_MAX_PAYLOAD);
    uint8_t h64[64] = {0};
    assert(native_hello(h64) == 0x2001u);
    assert(fx_ptp_get32(h64 + 16u) == FX_PTP_MAX_PAYLOAD);
    assert(fx_ptp_get32(h64 + 20u) == FX_PTP_CAPABILITIES);
    uint64_t sess = fx_ptp_get64(h64 + 8u);

    uint32_t echo_len = 65536u;
    uint8_t *eframe = (uint8_t *)calloc(1u, FX_PTP_HEADER + echo_len);
    assert(eframe != NULL);
    memcpy(eframe, "FXP2", 4u); eframe[4] = FX_PTP_VERSION;
    eframe[6] = FX_PTP_ECHO; fx_ptp_put64(eframe + 8u, sess);
    fx_ptp_put32(eframe + 16u, 1u); fx_ptp_put32(eframe + 20u, echo_len);
    for (uint32_t i = 0u; i < echo_len; ++i) eframe[FX_PTP_HEADER + i] = (uint8_t)(i * 13u + 7u);
    fx_ptp_put32(eframe + 28u, fx_ptp_crc(eframe, FX_PTP_HEADER + echo_len));
    assert(native_submit(eframe, FX_PTP_HEADER + echo_len) == 0x2001u);
    /* While enabled + QUEUED, direct fx_ptp_detach_buffers MUST return FX_PTP_BUSY! */
    assert(fx_ptp_detach_buffers(&g_ptp, NULL, NULL, NULL) == FX_PTP_BUSY);
    fx_port_ptp_poll();
    uint8_t *ebak = (uint8_t *)calloc(1u, FX_PTP_HEADER + echo_len);
    uint32_t egot = 0u;
    assert(native_fetch(sess, 1u, 0u, FX_PTP_HEADER + echo_len, ebak, &egot) == 0x2001u);
    assert(egot == FX_PTP_HEADER + echo_len);
    assert(memcmp(ebak + FX_PTP_HEADER, eframe + FX_PTP_HEADER, echo_len) == 0);
    free(eframe); free(ebak);

    /* 6. fx_port_ptp_operations appends 0x95e0..0x95e3 & fx_port_ptp_session disconnects */
    uint8_t ops_out[64] = {0};
    uint32_t ops_n = fx_port_ptp_operations(ops_out, sizeof(ops_out), g_stock_ops);
    assert(ops_n == 4u + 6u * 2u && fx_ptp_get32(ops_out) == 6u);
    uint32_t disc_before = g_disconnect_count;
    fx_port_ptp_session(2u);
    assert(g_disconnect_count == disc_before + 1u);

    /* 7. Exercise fx_port_startup_file_profile allocation path cleanly */
    const FxStartupFileProfile *sfp = fx_port_startup_file_profile(&g_port_state);
    assert(sfp != NULL && sfp->paths[0] == g_board.boot_flag_path);
    fx_port_release((void *)sfp);

    /* 8. Disable via fx_port_ptp_poll (!active) -> zero-UAF inline 1024 B HELLO */
    g_active = 0;
    fx_port_ptp_poll();
    assert(g_port_state.ptp_ext_slab == NULL && g_slab_alloc_live == 0u);
    g_active = 1;
    g_oom_limit_bytes = 64u; /* stay inline on re-enable */
    fx_port_ptp_set_enabled(&g_port_state, 1);
    assert(native_hello(h64) == 0x2001u && fx_ptp_get32(h64 + 16u) == FX_PTP_PAYLOAD);
    g_oom_limit_bytes = UINT32_MAX;

    /* 9. #273 R35-01: obs_start_worker failure MUST roll back FX_OBS_ARMED -> FX_OBS_IDLE & allow retry */
    {
        uint8_t arm_req[4u + 16u + 24u + 16u];
        uint8_t arm_out[256];
        uint32_t arm_n = sizeof(arm_out);
        memset(arm_req, 0, sizeof(arm_req));
        fx_ptp_put32(arm_req + 0u, FX_OBS_ARM);
        memset(arm_req + 4u, 0x91, 16u);
        fx_ptp_put32(arm_req + 20u, FX_OBS_TEMPLATE_CUSTOM);
        fx_ptp_put32(arm_req + 24u, 100u);
        fx_ptp_put32(arm_req + 28u, 5000u);
        fx_ptp_put32(arm_req + 32u, 1u);
        fx_ptp_put32(arm_req + 36u, 0u);
        fx_ptp_put32(arm_req + 40u, 1u);
        fx_ptp_put64(arm_req + 44u, (uint64_t)(uintptr_t)g_rtos_ram);
        fx_ptp_put32(arm_req + 52u, 32u);
        fx_ptp_put32(arm_req + 56u, 0u);
        g_task_start_fail = 1;
        assert(fx_port_observation_request(&g_port_state, arm_req, sizeof(arm_req), arm_out, &arm_n) == FX_PTP_UNSUPPORTED);
        assert(arm_n == 0u);
        assert(atomic_load_explicit(&g_obs.phase, memory_order_acquire) == FX_OBS_IDLE);
        /* Retry with task start succeeding & fresh nonce MUST succeed cleanly */
        g_task_start_fail = 0;
        memset(arm_req + 4u, 0x92, 16u);
        arm_n = sizeof(arm_out);
        g_obs_start_reenter = 1;
        g_obs_reenter_rc = 0u;
        assert(fx_port_observation_request(&g_port_state, arm_req, sizeof(arm_req), arm_out, &arm_n) == FX_PTP_OK);
        /* Re-entrant obs_start_worker saw created==1, task==0 -> MUST return FX_PTP_UNSUPPORTED (kills port_observation.c:146)! */
        assert(g_obs_reenter_rc == FX_PTP_UNSUPPORTED);
        assert(atomic_load_explicit(&g_obs.phase, memory_order_acquire) == FX_OBS_ARMED);
        fx_port_observation_cancel(&g_port_state, FX_OBS_LOCAL_REVOKE);
        /* Step REAL obs_worker once to verify clean cancellation & capture obs_worker handle */
        assert(g_captured_obs_fn != NULL && g_captured_obs_arg != NULL);
        if (setjmp(g_obs_worker_jmp) == 0) { g_obs_worker_jmp_active = 1; g_captured_obs_fn(g_captured_obs_arg); }
        assert(atomic_load_explicit(&g_obs.phase, memory_order_acquire) == FX_OBS_CANCELLED);
    }

    /* 10. Kill remaining port_ptp_shell.c & port_observation.c mutation survivors directly */
    {
        /* 10a. port_ptp_shell.c:12 (ptp_now_ms()==0 on host), L273 (QUIESCED not outstanding -> kills AM632),
         *      L233 (!count || id>2*count), L246 (oversized resident) */
        configure_live_owners(2u);
        uint32_t saved_w0_ph = g_workers_storage[0].phase;
        g_workers_storage[0].phase = FX_PORT_WORKER_QUIESCED;
        uint8_t dreq[FX_PTP_HEADER], dresp[256];
        uint32_t dgot = 0u;
        memset(dreq, 0, sizeof(dreq));
        memcpy(dreq, "FXP2", 4u); dreq[4] = FX_PTP_VERSION; dreq[6] = FX_PTP_DIAGNOSTICS;
        fx_ptp_put64(dreq + 8u, sess); fx_ptp_put32(dreq + 16u, 90u); fx_ptp_put32(dreq + 20u, 0u);
        fx_ptp_put32(dreq + 28u, fx_ptp_crc(dreq, FX_PTP_HEADER));
        assert(native_hello(h64) == 0x2001u);
        sess = fx_ptp_get64(h64 + 8u);
        fx_ptp_put64(dreq + 8u, sess);
        fx_ptp_put32(dreq + 28u, fx_ptp_crc(dreq, FX_PTP_HEADER));
        assert(native_submit(dreq, FX_PTP_HEADER) == 0x2001u);
        fx_port_ptp_poll();
        assert(native_fetch(sess, 90u, 0u, sizeof(dresp), dresp, &dgot) == 0x2001u);
        assert(dgot == FX_PTP_HEADER + 128u && memcmp(dresp + FX_PTP_HEADER, "FXD1", 4u) == 0);
        assert(fx_ptp_get64(dresp + FX_PTP_HEADER + 16u) == 0u); /* kills port_ptp_shell.c:12 0u->1u! */
        assert(fx_ptp_get32(dresp + FX_PTP_HEADER + 96u) == 1u); /* slot0 QUIESCED (0) + slot1 RUNNING resident (1) == 1 (kills AM632)! */
        g_workers_storage[0].phase = saved_w0_ph;

        /* L233 (!count || id > 2*count -> &&): count=2, leave valid worker in slot 2, query id=6 -> FX_PTP_ARGUMENT! */
        configure_live_owners(2u);
        g_workers_storage[2] = g_workers_storage[0];
        g_worker_ptrs[2] = &g_workers_storage[2];
        uint8_t rr_req[FX_PTP_HEADER + 12u];
        memset(rr_req, 0, sizeof(rr_req));
        memcpy(rr_req, "FXP2", 4u); rr_req[4] = FX_PTP_VERSION; rr_req[6] = FX_PTP_READ_REGION;
        fx_ptp_put64(rr_req + 8u, sess); fx_ptp_put32(rr_req + 16u, 91u); fx_ptp_put32(rr_req + 20u, 12u);
        fx_ptp_put32(rr_req + FX_PTP_HEADER + 0u, 6u); fx_ptp_put32(rr_req + FX_PTP_HEADER + 4u, 0u);
        fx_ptp_put32(rr_req + FX_PTP_HEADER + 8u, 16u);
        fx_ptp_put32(rr_req + 28u, fx_ptp_crc(rr_req, sizeof(rr_req)));
        assert(native_submit(rr_req, sizeof(rr_req)) == 0x2001u);
        fx_port_ptp_poll();
        assert(native_fetch(sess, 91u, 0u, sizeof(dresp), dresp, &dgot) == 0x2001u);
        assert(fx_ptp_get32(dresp + 24u) == (0x80000000u | FX_PTP_ARGUMENT)); /* kills port_ptp_shell.c:233 ||->&&! */
        g_worker_ptrs[2] = NULL;

        /* L246 (oversized resident > 128 MiB -> return 0, not 1!): slot 1 is live resident (id 4) */
        uint32_t saved_rb = g_residents_storage[1].owner.module_bytes;
        g_residents_storage[1].owner.module_bytes = 128u * 1024u * 1024u + 1u;
        fx_ptp_put32(rr_req + 16u, 92u);
        fx_ptp_put32(rr_req + FX_PTP_HEADER + 0u, 4u);
        fx_ptp_put32(rr_req + 28u, fx_ptp_crc(rr_req, sizeof(rr_req)));
        assert(native_submit(rr_req, sizeof(rr_req)) == 0x2001u);
        fx_port_ptp_poll();
        assert(native_fetch(sess, 92u, 0u, sizeof(dresp), dresp, &dgot) == 0x2001u);
        assert(fx_ptp_get32(dresp + 24u) == (0x80000000u | FX_PTP_ARGUMENT));
        /* FX_PTP_REGIONS (FXR2) MUST also omit the oversized resident (rows==1, NOT 2 -> kills port_ptp_shell.c:246!) */
        uint8_t rg_req[FX_PTP_HEADER];
        memset(rg_req, 0, sizeof(rg_req));
        memcpy(rg_req, "FXP2", 4u); rg_req[4] = FX_PTP_VERSION; rg_req[6] = FX_PTP_REGIONS;
        fx_ptp_put64(rg_req + 8u, sess); fx_ptp_put32(rg_req + 16u, 93u); fx_ptp_put32(rg_req + 20u, 0u);
        fx_ptp_put32(rg_req + 28u, fx_ptp_crc(rg_req, sizeof(rg_req)));
        assert(native_submit(rg_req, sizeof(rg_req)) == 0x2001u);
        fx_port_ptp_poll();
        assert(native_fetch(sess, 93u, 0u, sizeof(dresp), dresp, &dgot) == 0x2001u);
        assert(fx_ptp_get32(dresp + 24u) == (0x80000000u | FX_PTP_OK));
        assert(memcmp(dresp + FX_PTP_HEADER, "FXR2", 4u) == 0 && fx_ptp_get32(dresp + FX_PTP_HEADER + 8u) == 1u);
        g_residents_storage[1].owner.module_bytes = saved_rb;

        /* src/ptp.c:146/163: FX_PTP_IDENTITY NULL guards and non-zero request payload MUST return FX_PTP_ARGUMENT! */
        assert(fx_ptp_identity(NULL, NULL, 0u, dresp, &dgot) == FX_PTP_ARGUMENT); /* kills src/ptp.c:163! */
        uint8_t id_bad[FX_PTP_HEADER + 4u];
        memset(id_bad, 0, sizeof(id_bad));
        memcpy(id_bad, "FXP2", 4u); id_bad[4] = FX_PTP_VERSION; id_bad[6] = FX_PTP_IDENTITY;
        fx_ptp_put64(id_bad + 8u, sess); fx_ptp_put32(id_bad + 16u, 94u); fx_ptp_put32(id_bad + 20u, 4u);
        fx_ptp_put32(id_bad + 28u, fx_ptp_crc(id_bad, sizeof(id_bad)));
        assert(native_submit(id_bad, sizeof(id_bad)) == 0x2001u);
        fx_port_ptp_poll();
        assert(native_fetch(sess, 94u, 0u, sizeof(dresp), dresp, &dgot) == 0x2001u);
        assert(fx_ptp_get32(dresp + 24u) == (0x80000000u | FX_PTP_ARGUMENT));

        /* ccd32a9 (#282) src/ptp.c:73: stale-generation completed job while enabled==1 MUST reconcile and allow attach! */
        {
            FxPtp p_stale;
            fx_ptp_init(&p_stale);
            fx_ptp_enable(&p_stale, 1);
            uint8_t sh[64];
            assert(fx_ptp_hello(&p_stale, sh) == FX_PTP_OK);
            uint32_t gen_old = atomic_load_explicit(&p_stale.generation, memory_order_acquire);
            /* Simulate completed-but-unpublished job whose generation became stale after USB reconnect while enabled==1 */
            p_stale.job = FX_PTP_RUNNING;
            p_stale.completion_generation = gen_old;
            p_stale.completion_bytes = FX_PTP_HEADER;
            atomic_store_explicit(&p_stale.completed, 1u, memory_order_release);
            fx_ptp_disconnect(&p_stale); /* bumps generation -> gen_old + 1 while enabled stays 1! */
            static uint8_t sbuf[3u * (FX_PTP_HEADER + 4096u)];
            assert(fx_ptp_attach_buffers(&p_stale, sbuf, sbuf + FX_PTP_HEADER + 4096u,
                                         sbuf + 2u * (FX_PTP_HEADER + 4096u), 4096u) == FX_PTP_OK); /* kills src/ptp.c:73 != -> ==! */
            fx_ptp_enable(&p_stale, 0);
            assert(fx_ptp_detach_buffers(&p_stale, NULL, NULL, NULL) == FX_PTP_OK);
        }

        /* 10b. port_ptp_shell.c:53 (i < 500 -> <=), L60 (return 0 -> 1), L89 & L150 (SKIP:ptp_ext_unlock) */
        fx_port_ptp_set_enabled(&g_port_state, 0);
        assert(g_port_state.ptp_ext_slab == NULL);
        g_board.task_delay = (uintptr_t)mock_board_task_delay;
        g_board_delay_calls = 0u;
        g_board_delay_unlock_and_enable = 0;
        atomic_store_explicit(&g_port_state.ptp_ext_lock, 1u, memory_order_release);
        atomic_store_explicit(&g_port_state.ptp_ext_tried, 0u, memory_order_release);
        fx_port_ptp_ensure_buffers(&g_port_state);
        assert(g_board_delay_calls == 500u); /* kills port_ptp_shell.c:53 < -> <=! */
        assert(g_port_state.ptp_ext_slab == NULL && atomic_load(&g_port_state.ptp_ext_lock) == 1u); /* kills L60 0->1! */
        atomic_store_explicit(&g_port_state.ptp_ext_lock, 0u, memory_order_release);

        /* L89 SKIP:ptp_ext_unlock: ptp_ext_slab non-NULL while attached==0 & tried==0 -> MUST release lock! */
        int dummy_slab_marker = 0;
        g_port_state.ptp_ext_slab = &dummy_slab_marker;
        fx_port_ptp_ensure_buffers(&g_port_state);
        assert(atomic_load_explicit(&g_port_state.ptp_ext_lock, memory_order_acquire) == 0u); /* kills L89! */
        g_port_state.ptp_ext_slab = NULL;

        /* L150 SKIP:ptp_ext_unlock: p->enabled flips to 1 while waiting on ptp_ext_lock -> MUST release lock! */
        g_board_delay_calls = 0u;
        g_board_delay_unlock_and_enable = 1;
        atomic_store_explicit(&g_ptp.enabled, 0u, memory_order_release);
        atomic_store_explicit(&g_port_state.ptp_ext_detach_pending, 1u, memory_order_release);
        atomic_store_explicit(&g_port_state.ptp_ext_lock, 1u, memory_order_release);
        fx_port_ptp_try_detach_buffers(&g_port_state);
        assert(atomic_load_explicit(&g_port_state.ptp_ext_lock, memory_order_acquire) == 0u); /* kills L150! */
        g_board_delay_unlock_and_enable = 0;
        g_board.task_delay = 0u;
        fx_port_ptp_set_enabled(&g_port_state, 0);

        /* 10c. port_observation.c:181 (out_cap < 224 -> 223) */
        uint8_t d_in[4] = {0}, d_out[256] = {0};
        fx_ptp_put32(d_in, FX_OBS_DESCRIBE);
        uint32_t d_cap = 223u;
        assert(fx_port_observation_request(&g_port_state, d_in, 4u, d_out, &d_cap) == FX_PTP_ARGUMENT); /* kills L181! */

        /* 10d. port_observation.c:134 (SKIP:fx_port_release(fresh) on CAS race in obs_ensure_state) */
        if (g_port_state.obs_state) {
            fx_port_release(g_port_state.obs_state);
            g_port_state.obs_state = NULL;
        }
        uint32_t live_before_race = g_slab_alloc_live;
        g_obs_alloc_race_inject = 1;
        d_cap = sizeof(d_out);
        assert(fx_port_observation_request(&g_port_state, d_in, 4u, d_out, &d_cap) == FX_PTP_OK);
        /* Exactly 1 live allocation (winner), loser `fresh` MUST have been released (kills L134)! */
        assert(g_slab_alloc_live == live_before_race + 1u);
        fx_port_release(g_port_state.obs_state);
        g_port_state.obs_state = NULL;
        assert(g_slab_alloc_live == live_before_race);

        /* 10e. Step REAL port_observation.c::obs_worker + obs_clock + obs_verify_profile (kills L23, L46x3, L49, L55, L59!) */
        fx_port_ptp_set_enabled(&g_port_state, 1);
        uint8_t t1_arm[44], t1_out[256];
        memset(t1_arm, 0, sizeof(t1_arm));
        fx_ptp_put32(t1_arm, FX_OBS_SNAPSHOT);
        fx_ptp_put32(t1_arm + 20u, FX_OBS_TEMPLATE_FIXED);
        fx_ptp_put32(t1_arm + 24u, 100u); fx_ptp_put32(t1_arm + 28u, 5000u); fx_ptp_put32(t1_arm + 32u, 1u);

        /* Valid Template 1 run through REAL obs_worker -> COMPLETE, start == 1u (kills L23, L46<=10, L46!=->==, L49, L55)! */
        fx_observation_init(&g_obs);
        memset(t1_arm + 4u, 0xA1, 16u);
        uint32_t t1_n = sizeof(t1_out);
        assert(fx_port_observation_request(&g_port_state, t1_arm, sizeof(t1_arm), t1_out, &t1_n) == FX_PTP_OK);
        if (setjmp(g_obs_worker_jmp) == 0) { g_obs_worker_jmp_active = 1; g_captured_obs_fn(g_captured_obs_arg); }
        assert(atomic_load_explicit(&g_obs.phase, memory_order_acquire) == FX_OBS_COMPLETE);
        assert(g_obs.start == 1u); /* kills port_observation.c:23 1u->0u! */

        /* Corrupt pool[0] -> FAULT (kills L49) */
        fx_observation_init(&g_obs);
        g_pool_corrupt_w0 = 1;
        memset(t1_arm + 4u, 0xA2, 16u);
        t1_n = sizeof(t1_out);
        assert(fx_port_observation_request(&g_port_state, t1_arm, sizeof(t1_arm), t1_out, &t1_n) == FX_PTP_OK);
        if (setjmp(g_obs_worker_jmp) == 0) { g_obs_worker_jmp_active = 1; g_captured_obs_fn(g_captured_obs_arg); }
        assert(atomic_load_explicit(&g_obs.phase, memory_order_acquire) == FX_OBS_FAULT);
        g_pool_corrupt_w0 = 0;

        /* Corrupt pool[28] -> FAULT (kills L55) */
        fx_observation_init(&g_obs);
        g_pool_corrupt_w28 = 1;
        memset(t1_arm + 4u, 0xA3, 16u);
        t1_n = sizeof(t1_out);
        assert(fx_port_observation_request(&g_port_state, t1_arm, sizeof(t1_arm), t1_out, &t1_n) == FX_PTP_OK);
        if (setjmp(g_obs_worker_jmp) == 0) { g_obs_worker_jmp_active = 1; g_captured_obs_fn(g_captured_obs_arg); }
        assert(atomic_load_explicit(&g_obs.phase, memory_order_acquire) == FX_OBS_FAULT);
        g_pool_corrupt_w28 = 0;

        /* segment_count == 9 (< 10u) -> obs_verify_profile returns 0 -> FAULT (kills L46 10u->9u!) */
        fx_observation_init(&g_obs);
        g_obs_prof.segment_count = 9u;
        memset(t1_arm + 4u, 0xA4, 16u);
        t1_n = sizeof(t1_out);
        assert(fx_port_observation_request(&g_port_state, t1_arm, sizeof(t1_arm), t1_out, &t1_n) == FX_PTP_OK);
        if (setjmp(g_obs_worker_jmp) == 0) { g_obs_worker_jmp_active = 1; g_captured_obs_fn(g_captured_obs_arg); }
        assert(atomic_load_explicit(&g_obs.phase, memory_order_acquire) == FX_OBS_FAULT);
        g_obs_prof.segment_count = FX_OBS_SEGMENTS;

        /* verify_seg_a0 == count (10u) -> original skips OOB payloads[10] & completes; mutant <= reads OOB (kills L59)! */
        fx_observation_init(&g_obs);
        g_obs_prof.verify_seg_a0 = FX_OBS_SEGMENTS;
        memset(t1_arm + 4u, 0xA5, 16u);
        t1_n = sizeof(t1_out);
        assert(fx_port_observation_request(&g_port_state, t1_arm, sizeof(t1_arm), t1_out, &t1_n) == FX_PTP_OK);
        if (setjmp(g_obs_worker_jmp) == 0) { g_obs_worker_jmp_active = 1; g_captured_obs_fn(g_captured_obs_arg); }
        assert(atomic_load_explicit(&g_obs.phase, memory_order_acquire) == FX_OBS_COMPLETE);
        g_obs_prof.verify_seg_a0 = 0u;
    }

    cleanup_all();
    assert(g_slab_alloc_live == 0u);
    puts("SELF_VERIFY_USB_DEBUG_9OF9_OK");
}

/* ---------------- Interactive --stdio-bridge for real Python host tools ---------------- */
static int hex_val(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}
static uint32_t decode_hex(const char *s, uint8_t *out, uint32_t cap) {
    uint32_t n = 0u;
    while (s[0] && s[1] && n < cap) {
        int hi = hex_val(s[0]), lo = hex_val(s[1]);
        if (hi < 0 || lo < 0) break;
        out[n++] = (uint8_t)((hi << 4) | lo);
        s += 2;
    }
    return n;
}
static void print_hex(const uint8_t *buf, uint32_t n) {
    static const char hd[] = "0123456789abcdef";
    for (uint32_t i = 0u; i < n; ++i) {
        putchar(hd[buf[i] >> 4]);
        putchar(hd[buf[i] & 15u]);
    }
}

static void run_stdio_bridge(void) {
    init_all();
    static char line[600000];
    static uint8_t tmp[FX_PTP_MAX_FRAME + 64u];
    while (fgets(line, sizeof(line), stdin)) {
        size_t l = strlen(line);
        while (l && (line[l - 1] == '\n' || line[l - 1] == '\r')) line[--l] = '\0';
        if (!l) continue;
        if (strcmp(line, "QUIT") == 0) {
            cleanup_all();
            puts("OK");
            fflush(stdout);
            break;
        } else if (strncmp(line, "ENABLE ", 7) == 0) {
            int on = atoi(line + 7);
            g_active = on;
            fx_port_ptp_set_enabled(&g_port_state, on);
            uint64_t sess = atomic_load_explicit(&g_ptp.backend_session, memory_order_acquire);
            uint32_t gen = atomic_load_explicit(&g_ptp.generation, memory_order_acquire);
            fx_linux_tick(sess, gen, on);
            puts("OK");
        } else if (strcmp(line, "DISCONNECT") == 0) {
            fx_port_ptp_session(g_usb_session_id + 1u);
            puts("OK");
        } else if (strncmp(line, "ATTACH ", 7) == 0) {
            uint32_t cap = 0u, oom = UINT32_MAX;
            sscanf(line + 7, "%u %u", &cap, &oom);
            g_usb_capacity = cap;
            g_oom_limit_bytes = oom;
            if (!g_port_state.ptp_ext_slab) g_port_state.ptp_ext_tried = 0u;
            fx_port_ptp_ensure_buffers(&g_port_state);
            printf("RES 0 %u %u %u\n", fx_ptp_payload_limit(&g_ptp), g_payload_fn_calls, g_capacity_fn_calls);
        } else if (strcmp(line, "DETACH") == 0) {
            atomic_store_explicit(&g_port_state.ptp_ext_detach_pending, 1u, memory_order_release);
            fx_port_ptp_try_detach_buffers(&g_port_state);
            uint32_t r = g_port_state.ptp_ext_slab ? FX_PTP_BUSY : FX_PTP_OK;
            printf("RES %u %u %u\n", r, fx_ptp_payload_limit(&g_ptp),
                   g_port_state.ptp_ext_slab ? 1u : 0u);
        } else if (strncmp(line, "OWNERS ", 7) == 0) {
            configure_live_owners((uint32_t)strtoul(line + 7, NULL, 10));
            puts("OK");
        } else if (strncmp(line, "OBS_PROFILE ", 12) == 0) {
            int has_t1 = atoi(line + 12);
            g_svc.observation = has_t1 ? &g_obs_prof : NULL;
            puts("OK");
        } else if (strcmp(line, "ADDRS") == 0) {
            printf("ADDRS %llu %u %llu\n",
                   (unsigned long long)(uintptr_t)g_rtos_ram, (unsigned)sizeof(g_rtos_ram),
                   (unsigned long long)(uintptr_t)test_native_callee);
        } else if (strcmp(line, "HELLO") == 0) {
            uint8_t h64[64] = {0};
            uint32_t code = native_hello(h64);
            printf("PTP %u ", code);
            if (code == 0x2001u) print_hex(h64, 64u);
            putchar('\n');
        } else if (strncmp(line, "SUBMIT ", 7) == 0) {
            uint32_t n = decode_hex(line + 7, tmp, sizeof(tmp));
            uint32_t code = native_submit(tmp, n);
            printf("PTP %u\n", code);
        } else if (strcmp(line, "POLL") == 0) {
            fx_port_ptp_poll();
            puts("RES 0");
        } else if (strncmp(line, "FETCH ", 6) == 0) {
            unsigned long long slo = 0, shi = 0; unsigned rid = 0, off = 0, lim = 0;
            sscanf(line + 6, "%llu %llu %u %u %u", &slo, &shi, &rid, &off, &lim);
            uint64_t sess = (uint64_t)slo | ((uint64_t)shi << 32);
            uint32_t got = 0u;
            uint32_t code = native_fetch(sess, rid, off, lim, tmp, &got);
            printf("PTP %u ", code);
            if (code == 0x2001u) print_hex(tmp, got);
            putchar('\n');
        } else if (strncmp(line, "CONTROL ", 8) == 0) {
            unsigned long long slo = 0, shi = 0; unsigned rid = 0, act = 0;
            sscanf(line + 8, "%llu %llu %u %u", &slo, &shi, &rid, &act);
            uint64_t sess = (uint64_t)slo | ((uint64_t)shi << 32);
            uint8_t c32[32] = {0};
            uint32_t code = native_control(sess, rid, act, c32);
            printf("PTP %u ", code);
            if (code == 0x2001u) print_hex(c32, 32u);
            putchar('\n');
        } else if (strcmp(line, "RTOS_STEP") == 0) {
            fx_rtos_worker_step(&g_rtos);
            puts("OK");
        } else if (strncmp(line, "RTOS_BUSY ", 10) == 0) {
            atomic_store_explicit(&g_rtos.worker_busy, (uint32_t)atoi(line + 10), memory_order_release);
            puts("OK");
        } else if (strcmp(line, "RTOS_REVOKE") == 0) {
            fx_rtos_revoke();
            puts("OK");
        } else if (strncmp(line, "OBS_STEP ", 9) == 0) {
            unsigned long long adv = 0; int allowed = 1; int fail_rd = 0;
            sscanf(line + 9, "%llu %d %d", &adv, &allowed, &fail_rd);
            if (adv == 0u) g_obs_ticks = 1u;
            else g_obs_ticks += (uint64_t)adv;
            g_obs_read_fail = fail_rd;
            const FxPortObservationProfile *prof = g_svc.observation;
            uint32_t p_lim = fx_ptp_payload_limit(&g_ptp);
            FxObservationIO io = {
                .context = NULL, .clock = step_obs_clock_cb, .read = step_obs_read_cb,
                .frequency = UINT64_C(24000000),
                .boot = fx_port_menu_observation_boot(),
                .activation = fx_port_startup_token(&g_port_state),
                .connection = fx_port_menu_observation_disconnect_epoch(0),
                .segments = prof ? prof->segments : NULL,
                .segment_count = prof ? prof->segment_count : 0u,
                .io_flags = prof ? prof->io_flags : 0u,
                .max_read_bytes = p_lim > 16u ? p_lim - 16u : 0u,
                .verify = (prof && (prof->io_flags & FX_OBS_IO_VERIFY_PAIR)) ? step_obs_verify_cb : NULL,
            };
            memcpy(io.build, g_build_sha, 32u);
            fx_observation_step(&g_obs, &io, allowed);
            printf("OBS %u %u %u\n", g_obs.phase, g_obs.records, g_obs.reason);
        } else if (strcmp(line, "LINUX_CMD") == 0) {
            printf("CMD ");
            print_hex((const uint8_t *)g_last_linux_cmd, (uint32_t)strlen(g_last_linux_cmd));
            putchar('\n');
        } else if (strcmp(line, "STATS") == 0) {
            printf("STATS %u %u %u %u\n", g_payload_fn_calls, g_capacity_fn_calls,
                   fx_ptp_payload_limit(&g_ptp), g_slab_alloc_live);
        } else {
            puts("ERR unknown");
        }
        fflush(stdout);
    }
}

int main(int argc, char **argv) {
    alarm(60);
    if (argc > 1 && strcmp(argv[1], "--stdio-bridge") == 0) {
        run_stdio_bridge();
        return 0;
    }
    run_self_verify();
    return 0;
}
'''.replace('__BASE_ARR__', base_arr).replace('__PKG_ARR__', pkg_arr).replace('__SEG_INIT__', seg_init)


def _c_about_scale4_source() -> str:
    """Return C11 ASan+UBSan harness exercising real src/platform/common/port_about_ui.c."""
    return r'''
#include <assert.h>
#include <setjmp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "port_state.h"
#include "fenestra_about.h"
#include "fenestra_memory.h"

/* ---------------- Live v4 Core state for real port_about_ui.c ---------------- */
static FxPortState g_state;
static FxNativeMenu g_menu_storage;
static FxTextRegions g_text_regions;
static FxTextRegion g_text_slot_about;
static FxNativeFont g_font_storage;
static uint32_t g_alloc_live = 0u;

static uint32_t g_gui_locks = 0u, g_gui_unlocks = 0u, g_compositor_submits = 0u;
static uint32_t g_disp_attach_calls = 0u, g_disp_detach_calls = 0u;
static const FxDemoScene *g_last_attached_scene = NULL;
static uint32_t g_last_attached_obj_id = 0u;
static uint32_t g_backdrop_opens = 0u, g_backdrop_closes = 0u;
static uint32_t g_font_enters = 0u, g_font_leaves = 0u;
static FxNativePage *g_current_page_ptr = NULL;
static int g_text_prep_en_prev = -1, g_text_prep_en_next = -1;
static int16_t g_bounds_h = 200;

static void mock_gui_lock(void *m) { (void)m; ++g_gui_locks; }
static void mock_gui_unlock(void *m) { (void)m; ++g_gui_unlocks; }
static void *mock_current_page(void) { return g_current_page_ptr; }
static void *mock_find_row(uint32_t id, void *rows) { (void)rows; return (void *)(uintptr_t)id; }
static void mock_mark_dirty(void *row, uint32_t flag) { (void)row; (void)flag; }
static void mock_compositor_submit(void *ctx, uint32_t a, uint32_t b) { (void)ctx; (void)a; (void)b; ++g_compositor_submits; }

static uint8_t g_fake_title_obj[256];
static uint32_t mock_release_text(void *o) { (void)o; return 0u; }
static void mock_bounds(void *o, int16_t out[4]) { (void)o; out[0] = 0; out[1] = 0; out[2] = 200; out[3] = g_bounds_h; }
static uint32_t mock_measure(void *o, int16_t sz[2]) {
    (void)o;
    int32_t lines = 1;
    FxAboutState *ab = atomic_load(&g_state.about);
    if (ab) {
        for (uint32_t i = 0u; i < FX_TEXT_PAGE_UNITS && ab->work.text[i]; ++i)
            if (ab->work.text[i] == (uint16_t)'\n') ++lines;
    }
    int32_t h = lines * 20;
    if (h > 30000) h = 30000;
    sz[0] = 120; sz[1] = (int16_t)h;
    return 1u;
}

static uint8_t g_dialog_hdr[340];
static const FxNativeRow g_dialog_rows[2] = { {{0}}, {{0}} };
static const FxNativeDescriptor g_dialog_desc = {
    .flags = UINT32_C(0x80000008), .header = (uintptr_t)g_dialog_hdr, .rows = (uintptr_t)g_dialog_rows, .count = 2u,
};
static const FxNativeDialogStyle g_dialog_style = {
    .descriptor = &g_dialog_desc, .rows = g_dialog_rows, .header_bytes = sizeof(g_dialog_hdr), .row_count = 2u,
};
static const FxNativeUiReaderProfile g_reader_prof = {
    .title = { .release_text = (uintptr_t)mock_release_text },
    .bounds = (uintptr_t)mock_bounds,
    .measure = (uintptr_t)mock_measure,
    .width = 720u,
    .height = 480u,
};
static const FxNativeFontProfile g_font_prof = {0};

static FxPortHal g_hal = {
    .menu = {
        .nav_terminal = 0xFFFFu,
        .nav_back_event = 0x0010u,
        .nav_select_events = { 0x0001u, 0x0002u, 0x0003u, 0x0004u },
    },
    .ui = {
        .current_page = mock_current_page,
        .dialog = &g_dialog_style,
        .reader = &g_reader_prof,
    },
};

static FxPortBoardProfile g_board = {
    .model = "Z9",
    .version = "C 5.33",
    .tag = "z9-c533",
    .record_identity = 0x5a390533u,
    .stock_text_count = 1000u,
    .stock_language_count = 20u,
    .menu_stay_selector = 0x9999u,
    .menu_back_selector = 0x8888u,
    .gui_lock_fn = (uintptr_t)mock_gui_lock,
    .gui_unlock_fn = (uintptr_t)mock_gui_unlock,
    .gui_find_row = (uintptr_t)mock_find_row,
    .gui_mark_dirty = (uintptr_t)mock_mark_dirty,
    .gui_compositor_submit = (uintptr_t)mock_compositor_submit,
    .about = {
        .port_version = "1.0.0",
        .port_author = "Port Maintainer",
        .port_copyright = "Copyright (c) 2026 Port Maintainer",
        .port_tag = "P_21EE53.BIN",
        .route_count = 22u,
        .easter_egg = NULL, /* Default: strictly non-enterable */
    },
};

static FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = (uint32_t)sizeof(FxPortServicesV4),
    .hal = &g_hal,
    .board = &g_board,
    .display_ui = { .font = &g_font_prof },
};

/* ---------------- Core linkage stubs for port_about_ui.c ---------------- */
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return g_svc.hal; }
const FxPortBoardProfile *fx_port_board(void) { return g_svc.board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxNativeMenu *fx_port_core_menu(FxPortState *s) { (void)s; return &g_menu_storage; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_text_regions; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) { (void)s; (void)slot; return &g_text_slot_about; }
FxNativeFont *fx_port_core_font(FxPortState *s) { (void)s; return &g_font_storage; }
uint32_t fx_port_about_text_base(void) { return 1200u; }
uint32_t fx_port_noop(void *p) { (void)p; return 1u; }
uint32_t fx_port_page_opened(void *ctx) { (void)ctx; return 1u; }

void *fx_port_allocate(uint32_t bytes) {
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) ++g_alloc_live;
    return p;
}
void fx_port_release(void *p) {
    if (!p) return;
    assert(g_alloc_live > 0u);
    --g_alloc_live;
    free(p);
}

static FxNativeEvent g_nav_tpl[5] = {
    { .event = 0x0001u, .next = 0u },
    { .event = 0x0004u, .next = 0u }, /* 4th select slot (k=3) -> kills port_about_ui.c:45 4u->3u! */
    { .event = 0x0010u, .next = 0u }, /* back event -> MUST NOT be overwritten by sync_easter_egg_row (kills L46 ==->!=)! */
    { .event = 0xFFFFu, .next = 0u },
};
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *template_row, uint64_t back) {
    (void)s;
    FxNativeMenuProfile p;
    memset(&p, 0, sizeof(p));
    p.page = parent;
    p.row = template_row;
    p.navigation = g_nav_tpl;
    p.terminal = 0xFFFFu;
    p.back_event = 0x0010u;
    p.select_events[0] = 0x0001u;
    p.select_events[1] = 0x0002u;
    p.select_events[2] = 0x0003u;
    p.select_events[3] = 0x0004u;
    p.stay = g_board.menu_stay_selector;
    p.back = back;
    return p;
}

FxResult fx_native_display_attach(FxNativeDisplay *d, void *page, const FxDemoScene *scene) {
    (void)page;
    ++g_disp_attach_calls;
    g_last_attached_scene = scene;
    g_last_attached_obj_id = d ? d->object_id : 0u;
    return FX_OK;
}
void fx_native_display_detach(FxNativeDisplay *d) { (void)d; ++g_disp_detach_calls; }
FxResult fx_native_backdrop_open(FxNativePage *p) { (void)p; ++g_backdrop_opens; return FX_OK; }
void fx_native_backdrop_close(FxNativePage *p) { (void)p; ++g_backdrop_closes; }
FxResult fx_native_backdrop_restore(const FxNativePage *p) { (void)p; return FX_OK; }
FxResult fx_native_title_object(const FxNativeTitleProfile *p, FxNativePage *pg, void **out) {
    (void)p; (void)pg; *out = g_fake_title_obj; return FX_OK;
}
FxResult fx_native_title_prepare(const FxNativeTitleProfile *p, FxNativePage *pg) { (void)p; (void)pg; return FX_OK; }
FxResult fx_native_text_prepare(const FxNativeTextProfile *p, FxNativePage *pg, uint32_t r, uint32_t t,
                                uint32_t v, int en, FxNativeUi *u) {
    (void)p; (void)pg; (void)t; (void)v; (void)u;
    if (r == FX_ABOUT_READER_PREV) g_text_prep_en_prev = en;
    if (r == FX_ABOUT_READER_NEXT) g_text_prep_en_next = en;
    return FX_OK;
}
void fx_native_font_enter(FxNativeFont *f, const FxNativeFontProfile *p, const FxTextRegions *tr, const void *req) {
    (void)f; (void)p; (void)tr; (void)req; ++g_font_enters;
}
uint32_t fx_native_font_line_metrics(FxNativeFont *f, const FxNativeFontProfile *p, uintptr_t e, uintptr_t l, int32_t d[2]) {
    (void)f; (void)p; (void)e; (void)l; d[0] = 100; d[1] = 20; return 1u;
}
void fx_native_font_leave(FxNativeFont *f, const FxNativeFontProfile *p) { (void)f; (void)p; ++g_font_leaves; }

/* ---------------- Helper to inspect row next selector & call action ---------------- */
static uint64_t row_select_next(const FxAboutState *ab, uint32_t row_id) {
    for (uint32_t i = 0u; i < ab->menu.descriptor.count; ++i) {
        if (ab->menu.rows[i].word[6] == row_id) {
            return ab->menu.handlers[i][0].next;
        }
    }
    assert(0 && "row_id not found");
    return 0u;
}
static uint32_t invoke_row_action(FxAboutState *ab, uint32_t row_id) {
    for (uint32_t i = 0u; i < ab->menu.descriptor.count; ++i) {
        if (ab->menu.rows[i].word[6] == row_id) {
            uint32_t (*fn)(void *) = (uint32_t (*)(void *))(uintptr_t)ab->menu.handlers[i][0].callback;
            assert(fn != NULL);
            return fn(NULL);
        }
    }
    assert(0 && "row_id not found");
    return 0u;
}
static uint32_t invoke_page_cb(const FxNativePage *pg, uint32_t idx) {
    const uintptr_t *cbs = (const uintptr_t *)pg->callbacks;
    assert(cbs != NULL && cbs[idx] != 0u);
    return ((uint32_t (*)(void *))cbs[idx])((void *)pg);
}

/* ---------------- Easter-egg callbacks ---------------- */
typedef struct { uint32_t opened, closed; } EggTrack;
static void egg_on_open(void *c) { ++((EggTrack *)c)->opened; }
static void egg_on_close(void *c) { ++((EggTrack *)c)->closed; }

int main(void) {
    alarm(30);
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_menu_storage, 0, sizeof(g_menu_storage));
    memset(&g_text_regions, 0, sizeof(g_text_regions));
    memset(&g_text_slot_about, 0, sizeof(g_text_slot_about));
    g_menu_storage.descriptor.header = (uintptr_t)g_menu_storage.header;
    g_menu_storage.page.descriptor = (uintptr_t)&g_menu_storage.descriptor;
    uint32_t bg_id = 30u, txt_id = 31u;
    memcpy(g_dialog_hdr + 4u, &bg_id, 4u);
    memcpy(g_dialog_hdr + 72u, &txt_id, 4u);

    /* 1. Default build: pre-init egg update while s->about==NULL must not crash (kills port_about_ui.c:57 ||->&&);
     *    7 rows, NULL Fenestra egg & NULL Port egg -> BOTH author rows strictly non-enterable */
    fx_about_set_fenestra_easter_egg(NULL);
    assert(fx_about_get_fenestra_easter_egg() == NULL);
    assert(fx_port_about_open_action(NULL) == 1u);
    FxAboutState *ab = fx_port_about_ensure(&g_state);
    assert(ab != NULL && atomic_load(&ab->initialized) == 1u);
    assert(ab->menu.descriptor.count == FX_ABOUT_ROW_COUNT && FX_ABOUT_ROW_COUNT == 7u);
    assert((ab->menu.page.identity >> 16u) == FX_NATIVE_ABOUT_PAGE);
    assert(ab->menu.rows[0].word[6] == FX_ABOUT_ROW_FENESTRA);
    assert(ab->menu.rows[1].word[6] == FX_ABOUT_ROW_FENESTRA_AUTHOR);
    assert(ab->menu.rows[2].word[6] == FX_ABOUT_ROW_PORT);
    assert(ab->menu.rows[3].word[6] == FX_ABOUT_ROW_PORT_AUTHOR);
    assert(ab->menu.rows[4].word[6] == FX_ABOUT_ROW_LICENSE);
    assert(ab->menu.rows[5].word[6] == FX_ABOUT_ROW_CREDITS);
    assert(ab->menu.rows[6].word[6] == FX_ABOUT_ROW_BACK);

    /* All 6 info/contributors rows enter reader; Back returns to Fenestra! */
    assert(row_select_next(ab, FX_ABOUT_ROW_FENESTRA) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_FENESTRA_CONTRIBUTORS) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_PORT) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_PORT_CONTRIBUTORS) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_LICENSE) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_CREDITS) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_BACK) == FX_NATIVE_FENESTRA_PAGE);
    assert(invoke_row_action(ab, FX_ABOUT_ROW_FENESTRA_CONTRIBUTORS) == 1u);
    assert(ab->doc_kind == FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS && ab->active_egg == NULL);
    assert(strstr(ab->doc_buf, "Fenestra Contributors") != NULL);
    assert(strstr(ab->doc_buf, "- R3tr0ooo") != NULL);
    assert(invoke_row_action(ab, FX_ABOUT_ROW_PORT_CONTRIBUTORS) == 1u);
    assert(ab->doc_kind == FX_ABOUT_DOC_PORT_CONTRIBUTORS && ab->active_egg == NULL);
    assert(strstr(ab->doc_buf, "Port Contributors") != NULL);
    assert(strstr(ab->doc_buf, "- Port Maintainer") != NULL);

    /* 1b. Multi-contributor summary & UTF-8 decoding checks (single vs multi " et al." + list) */
    {
        uint16_t u16[48];
        fx_about_format_contributors_summary(u16, 48u, "R3tr0ooo");
        assert(memcmp(u16, u"R3tr0ooo", sizeof(u"R3tr0ooo")) == 0);
        fx_about_format_contributors_summary(u16, 48u, "  R3tr0ooo ,  ");
        assert(memcmp(u16, u"R3tr0ooo", sizeof(u"R3tr0ooo")) == 0);
        fx_about_format_contributors_summary(u16, 48u, "R3tr0ooo, Alice, Bob");
        assert(memcmp(u16, u"R3tr0ooo et al.", sizeof(u"R3tr0ooo et al.")) == 0);
        fx_about_format_contributors_summary(u16, 48u, "R3tr0ooo\nAlice\r\nBob");
        assert(memcmp(u16, u"R3tr0ooo et al.", sizeof(u"R3tr0ooo et al.")) == 0);
        fx_about_format_contributors_summary(u16, 48u, "R3tr0ooo; Alice");
        assert(memcmp(u16, u"R3tr0ooo et al.", sizeof(u"R3tr0ooo et al.")) == 0);
        fx_about_format_contributors_summary(u16, 48u, ", ; ");
        assert(memcmp(u16, u"R3tr0ooo", sizeof(u"R3tr0ooo")) == 0);
        fx_about_format_contributors_summary(u16, 48u, NULL);
        assert(memcmp(u16, u"R3tr0ooo", sizeof(u"R3tr0ooo")) == 0);
        /* Long first contributor + 2nd contributor preserves " et al." without overflow */
        fx_about_format_contributors_summary(u16, 48u,
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789abcdefghijklm, SecondPerson");
        uint32_t ulen = 0u;
        while (ulen < 48u && u16[ulen]) ++ulen;
        assert(ulen == 47u);
        assert(memcmp(u16 + 40u, u" et al.", sizeof(u" et al.")) == 0);
        /* Valid UTF-8 multi-byte + malformed UTF-8 fallback */
        uint16_t uutf[16];
        uint32_t nu = fx_about_utf8_to_u16(uutf, 16u, "A\xc3\xa9\xe4\xb8\xad\xf0\x9f\x93\xb7\xff", UINT32_MAX);
        assert(nu == 6u && uutf[0] == 'A' && uutf[1] == 0x00e9u && uutf[2] == 0x4e2du &&
               uutf[3] == 0xd83du && uutf[4] == 0xdcf7u && uutf[5] == '?' && uutf[6] == 0u);
        /* Multi-contributor document renders bullet list for every contributor */
        FxPortAboutInfo multi_pa = g_board.about;
        multi_pa.port_author = "R3tr0ooo, Alice, Bob";
        char mdoc[512]; uint32_t mbytes = 0u;
        fx_about_format_document_v4(FX_ABOUT_DOC_PORT_CONTRIBUTORS, "Z9", "C 5.33", 0x90533u,
                                    &multi_pa, mdoc, sizeof(mdoc), &mbytes);
        assert(mbytes > 0u && strstr(mdoc, "- R3tr0ooo\n- Alice\n- Bob\n") != NULL);
    }

    /* 2. Verify all 4 About documents (exact copy, PolyForm Noncommercial, NOT GPL) */
    assert(invoke_row_action(ab, FX_ABOUT_ROW_FENESTRA) == 1u);
    assert(strstr(ab->doc_buf, "Fenestra v1.0.0") != NULL);
    assert(strstr(ab->doc_buf, "FxCorePort v4") != NULL);
    assert(strstr(ab->doc_buf, "R3tr0ooo & Fenestra Contributors") != NULL);
    assert(strstr(ab->doc_buf, "Copyright (c) 2026 R3tr0ooo and the Fenestra contributors") != NULL);
    assert(strstr(ab->doc_buf, "PolyForm-Noncommercial-1.0.0") != NULL);

    assert(invoke_row_action(ab, FX_ABOUT_ROW_PORT) == 1u);
    assert(strstr(ab->doc_buf, "Model: Z9") != NULL);
    assert(strstr(ab->doc_buf, "Firmware: C 5.33") != NULL);
    assert(strstr(ab->doc_buf, "Port Image: P_21EE53.BIN") != NULL);
    assert(strstr(ab->doc_buf, "Hook Routes: 22") != NULL);
    assert(strstr(ab->doc_buf, "Port Contributors: Port Maintainer") != NULL);
    assert(strstr(ab->doc_buf, "FxCorePort v4 verified.") != NULL);

    /* Empty/separator-only port_author and empty port_version/port_copyright fall back consistently in About > Port & Port Contributors */
    FxPortAboutInfo empty_pa = { "", " , ; ", "", "P_21EE53.BIN", 22u, 0u, NULL };
    char empty_doc[512]; uint32_t empty_pos = 0u;
    fx_about_format_port("Z9", "C 5.33", 0x90533u, &empty_pa, empty_doc, (uint32_t)sizeof(empty_doc), &empty_pos);
    assert(strstr(empty_doc, "Port Version: 1.0.0\n") != NULL);
    assert(strstr(empty_doc, "Port Contributors: R3tr0ooo\n") != NULL);
    assert(strstr(empty_doc, "Port Copyright: Copyright (c) 2026 R3tr0ooo\n") != NULL);
    uint32_t empty_cbytes = 0u;
    fx_about_format_document_v4(FX_ABOUT_DOC_PORT_CONTRIBUTORS, "Z9", "C 5.33", 0x90533u, &empty_pa, empty_doc, (uint32_t)sizeof(empty_doc), &empty_cbytes);
    assert(strstr(empty_doc, "Z9 C 5.33 (Port v1.0.0)") != NULL);
    assert(strstr(empty_doc, "- R3tr0ooo\n") != NULL);
    assert(strstr(empty_doc, "Copyright (c) 2026 R3tr0ooo") != NULL);

    assert(invoke_row_action(ab, FX_ABOUT_ROW_LICENSE) == 1u);
    assert(strstr(ab->doc_buf, "PolyForm Noncommercial License 1.0.0") != NULL);
    assert(strstr(ab->doc_buf, "EXCEPTIONS.md") != NULL);
    assert(strstr(ab->doc_buf, "GPL") == NULL);

    assert(invoke_row_action(ab, FX_ABOUT_ROW_CREDITS) == 1u);
    assert(strstr(ab->doc_buf, "Copyright (c) 2026 R3tr0ooo and the Fenestra contributors") != NULL);
    assert(strstr(ab->doc_buf, "Not affiliated with or endorsed by Nikon or RED") != NULL);

    /* Open & close About page (verifies logo attach/detach) */
    assert(invoke_page_cb(&ab->menu.page, 0u) == 1u);
    assert(g_disp_attach_calls == 1u && g_last_attached_obj_id == FX_ABOUT_LOGO_OBJ);
    assert(invoke_page_cb(&ab->menu.page, 1u) == 1u && g_disp_detach_calls == 1u);

    /* 3. Non-NULL EMPTY easter egg struct MUST fall back to Contributors list (not easter egg)! */
    static const FxAboutEasterEgg empty_egg = {
        .title = "Empty Title Ignored", .body = "", .body_bytes = 0u, .on_open = NULL, .scene = NULL,
    };
    assert(fx_about_easter_egg_active(NULL) == 0);
    assert(fx_about_easter_egg_active(&empty_egg) == 0);
    fx_about_set_fenestra_easter_egg(&empty_egg);
    g_board.about.easter_egg = &empty_egg;
    assert(invoke_page_cb(&ab->menu.page, 0u) == 1u);
    assert(row_select_next(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_PORT_AUTHOR) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(invoke_row_action(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR) == 1u && ab->doc_kind == FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS && ab->active_egg == NULL);
    assert(invoke_row_action(ab, FX_ABOUT_ROW_PORT_AUTHOR) == 1u && ab->doc_kind == FX_ABOUT_DOC_PORT_CONTRIBUTORS && ab->active_egg == NULL);
    assert(invoke_page_cb(&ab->menu.page, 1u) == 1u);

    /* 4. Fenestra easter egg populated ONLY -> Fenestra opens easter egg, Port opens Contributors list */
    EggTrack f_track = {0, 0}, p_track = {0, 0};
    FxAboutEasterEgg f_egg = {
        .title = "Fenestra Secret", .body = "Hello from Fenestra Core!",
        .on_open = egg_on_open, .on_close = egg_on_close, .ctx = &f_track,
    };
    fx_about_set_fenestra_easter_egg(&f_egg);
    g_board.about.easter_egg = NULL;
    assert(invoke_page_cb(&ab->menu.page, 0u) == 1u);
    assert(row_select_next(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_PORT_AUTHOR) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(invoke_row_action(ab, FX_ABOUT_ROW_PORT_AUTHOR) == 1u && ab->doc_kind == FX_ABOUT_DOC_PORT_CONTRIBUTORS && ab->active_egg == NULL);
    assert(invoke_row_action(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR) == 1u);
    assert(ab->doc_kind == FX_ABOUT_DOC_EASTER_EGG && ab->active_egg == &f_egg);
    assert(strstr(ab->doc_buf, "Fenestra Secret") != NULL && strstr(ab->doc_buf, "Hello from Fenestra Core!") != NULL);
    /* Open reader -> fires f_egg.on_open, refreshes reader; close reader -> fires f_egg.on_close & clears active_egg */
    g_current_page_ptr = &ab->reader.page;
    assert(invoke_page_cb(&ab->reader.page, 0u) == 1u);
    assert(f_track.opened == 1u && f_track.closed == 0u && g_backdrop_opens == 1u);
    assert(invoke_page_cb(&ab->reader.page, 1u) == 1u);
    assert(f_track.closed == 1u && ab->active_egg == NULL && g_backdrop_closes == 1u);

    /* 5. Port easter egg populated ONLY (with custom scene!) -> Fenestra opens Contributors list, Port opens easter egg */
    FxDemoScene port_scene = { .width = 320u, .height = 240u };
    FxAboutEasterEgg p_egg = {
        .title = "Z9 Port Easter Egg", .body = "Long-exposure secret", .body_bytes = 20u,
        .on_open = egg_on_open, .on_close = egg_on_close, .ctx = &p_track, .scene = &port_scene,
    };
    fx_about_set_fenestra_easter_egg(NULL);
    g_board.about.easter_egg = &p_egg;
    assert(invoke_page_cb(&ab->menu.page, 0u) == 1u);
    assert(row_select_next(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_PORT_AUTHOR) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(invoke_row_action(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR) == 1u && ab->doc_kind == FX_ABOUT_DOC_FENESTRA_CONTRIBUTORS && ab->active_egg == NULL);
    assert(invoke_row_action(ab, FX_ABOUT_ROW_PORT_AUTHOR) == 1u);
    assert(ab->active_egg == &p_egg && strstr(ab->doc_buf, "Z9 Port Easter Egg") != NULL);
    uint32_t att_before = g_disp_attach_calls, det_before = g_disp_detach_calls;
    assert(invoke_page_cb(&ab->reader.page, 0u) == 1u);
    assert(p_track.opened == 1u && ab->egg_scene_attached == 1u);
    assert(g_disp_attach_calls == att_before + 1u && g_last_attached_scene == &port_scene && g_last_attached_obj_id == FX_ABOUT_EGG_OBJ);
    assert(invoke_page_cb(&ab->reader.page, 1u) == 1u);
    assert(p_track.closed == 1u && ab->egg_scene_attached == 0u && ab->active_egg == NULL);
    assert(g_disp_detach_calls == det_before + 1u);

    /* 6. BOTH populated simultaneously -> BOTH independently enterable (including 4th select event 0x0004, while back 0x0010 stays FX_NATIVE_FENESTRA_PAGE!) */
    fx_about_set_fenestra_easter_egg(&f_egg);
    g_board.about.easter_egg = &p_egg;
    assert(invoke_page_cb(&ab->menu.page, 0u) == 1u);
    assert(row_select_next(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(row_select_next(ab, FX_ABOUT_ROW_PORT_AUTHOR) == FX_NATIVE_ABOUT_READER_PAGE);
    assert(ab->menu.handlers[1][1].event == 0x0004u && ab->menu.handlers[1][1].next == FX_NATIVE_ABOUT_READER_PAGE); /* kills L45 4u->3u! */
    assert(ab->menu.handlers[1][2].event == 0x0010u && ab->menu.handlers[1][2].next == FX_NATIVE_FENESTRA_PAGE);    /* kills L46 ==->!=! */
    assert(invoke_row_action(ab, FX_ABOUT_ROW_FENESTRA_AUTHOR) == 1u && ab->active_egg == &f_egg);
    assert(invoke_row_action(ab, FX_ABOUT_ROW_PORT_AUTHOR) == 1u && ab->active_egg == &p_egg);

    /* 6b. Multi-page reader prev/next enabled state (kills port_about_ui.c:235 == -> !=) + NULL board guard (kills L124 || -> &&) */
    g_bounds_h = 40;
    assert(invoke_row_action(ab, FX_ABOUT_ROW_LICENSE) == 1u);
    {
        int16_t b_small[4] = {0, 0, 200, 40};
        memcpy(g_fake_title_obj + 0xd0u, b_small, sizeof(b_small));
    }
    ab->reader.page.surface = (uintptr_t)g_fake_title_obj;
    ab->reader.page.content = (uintptr_t)g_fake_title_obj;
    g_current_page_ptr = &ab->reader.page;
    assert(invoke_page_cb(&ab->reader.page, 0u) == 1u);
    assert(ab->ready == 1u && ab->next < ab->doc_bytes);
    uint32_t (*rdr_prev)(void *) = (uint32_t (*)(void *))ab->reader.handlers[0][0].callback;
    uint32_t (*rdr_next)(void *) = (uint32_t (*)(void *))ab->reader.handlers[1][0].callback;
    assert(rdr_prev != NULL && rdr_next != NULL);
    /* Page 0 -> Next steps to page 1 (if 2 pages: prev enabled=1, next enabled=0; if >2: step back to page 0 where prev=0, next=1) */
    assert(rdr_next(NULL) == 1u);
    g_text_prep_en_prev = -1; g_text_prep_en_next = -1;
    assert(rdr_prev(NULL) == 1u); /* back on page 0 -> prev disabled (0), next enabled (1)! */
    assert(g_text_prep_en_prev == 0 && g_text_prep_en_next == 1); /* kills port_about_ui.c:235 == -> !=! */
    assert(invoke_page_cb(&ab->reader.page, 1u) == 1u);
    g_bounds_h = 200;

    /* NULL board while ab != NULL -> about_select MUST return 0u without NULL deref (kills L124 || -> &&)! */
    g_svc.board = NULL;
    assert(invoke_row_action(ab, FX_ABOUT_ROW_FENESTRA) == 0u);
    g_svc.board = &g_board;

    /* 7. Font hooks & menu text lookup (including Contributors labels & NULL font profile guard!) */
    const uint16_t *tptr = NULL; uint32_t tbytes = 0u;
    for (uint32_t off = 0u; off < FX_ABOUT_TEXT_COUNT; ++off) {
        assert(fx_about_menu_text(ab, off, &tptr, &tbytes) == 1 && tptr != NULL && tbytes > 0u);
    }
    assert(fx_about_menu_text(ab, 2u, &tptr, &tbytes) == 1 &&
           tbytes == sizeof(u"Fenestra Contributors") - 2u &&
           memcmp(tptr, u"Fenestra Contributors", tbytes) == 0);
    assert(fx_about_menu_text(ab, 4u, &tptr, &tbytes) == 1 &&
           tbytes == sizeof(u"Port Contributors") - 2u &&
           memcmp(tptr, u"Port Contributors", tbytes) == 0);
    assert(fx_about_menu_text(ab, 9u, &tptr, &tbytes) == 1 &&
           tbytes == sizeof(u"R3tr0ooo") - 2u &&
           memcmp(tptr, u"R3tr0ooo", tbytes) == 0);
    assert(fx_about_menu_text(ab, FX_ABOUT_TEXT_COUNT, &tptr, &tbytes) == 0);
    atomic_store_explicit(&g_state.menu_attached, 1u, memory_order_release);
    int32_t dims[2] = {0, 0};
    fx_port_font_enter(NULL);
    assert(fx_port_font_line_metrics(0u, 0u, dims) == 1u && dims[0] == 100);
    g_svc.display_ui.font = NULL;
    assert(fx_port_font_line_metrics(0u, 0u, dims) == 0u); /* kills port_about_ui.c:274 0u -> 1u! */
    g_svc.display_ui.font = &g_font_prof;
    fx_port_font_leave();
    assert(g_font_enters == 1u && g_font_leaves == 1u);

    /* Clean teardown with zero leaks under ASan+LSan */
    fx_about_set_fenestra_easter_egg(NULL);
    fx_port_release(ab);
    atomic_store_explicit(&g_state.about, NULL, memory_order_release);
    assert(g_alloc_live == 0u);
    puts("SCALE4_ABOUT_7ROW_AND_EASTER_EGG_OK");
    return 0;
}
'''


class _CProcessTransport:
    """Real PTP Transport backed by the live ASan+UBSan compiled v4 Core bridge."""

    def __init__(self, exe_runner_path: str) -> None:
        cmd = [*runner_prefix(), *asan_exec_prefix(), exe_runner_path, '--stdio-bridge']
        env = nr._wsl_subprocess_env() if not is_native_posix() else None
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.auto_poll = True

    def _cmd(self, line: str) -> str:
        assert self.proc.stdin is not None and self.proc.stdout is not None
        self.proc.stdin.write(line + '\n')
        self.proc.stdin.flush()
        reply = self.proc.stdout.readline()
        if not reply:
            err = self.proc.stderr.read() if self.proc.stderr else ''
            raise RuntimeError(f'C bridge EOF on {line!r}; stderr={err}')
        return reply.rstrip('\r\n')

    def enable(self, on: bool) -> None:
        assert self._cmd(f'ENABLE {1 if on else 0}') == 'OK'

    def disconnect(self) -> None:
        assert self._cmd('DISCONNECT') == 'OK'

    def attach(self, capacity: int = 0x1FFFF8, oom_limit: int = 0xFFFFFFFF) -> tuple[int, int, int, int]:
        parts = self._cmd(f'ATTACH {capacity} {oom_limit}').split()
        assert parts[0] == 'RES'
        return int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])

    def detach(self) -> tuple[int, int, int]:
        parts = self._cmd('DETACH').split()
        assert parts[0] == 'RES'
        return int(parts[1]), int(parts[2]), int(parts[3])

    def set_owners(self, count: int) -> None:
        assert self._cmd(f'OWNERS {count}') == 'OK'

    def set_obs_profile(self, has_t1: bool) -> None:
        assert self._cmd(f'OBS_PROFILE {1 if has_t1 else 0}') == 'OK'

    def addrs(self) -> tuple[int, int, int]:
        parts = self._cmd('ADDRS').split()
        assert parts[0] == 'ADDRS'
        return int(parts[1]), int(parts[2]), int(parts[3])

    def poll(self) -> int:
        parts = self._cmd('POLL').split()
        assert parts[0] == 'RES'
        return int(parts[1])

    def rtos_step(self) -> None:
        assert self._cmd('RTOS_STEP') == 'OK'

    def rtos_busy(self, busy: int) -> None:
        assert self._cmd(f'RTOS_BUSY {busy}') == 'OK'

    def rtos_revoke(self) -> None:
        assert self._cmd('RTOS_REVOKE') == 'OK'

    def obs_step(self, adv_ticks: int, allowed: int = 1, fail_read: int = 0) -> tuple[int, int, int]:
        parts = self._cmd(f'OBS_STEP {adv_ticks} {allowed} {fail_read}').split()
        assert parts[0] == 'OBS'
        return int(parts[1]), int(parts[2]), int(parts[3])

    def last_linux_cmd(self) -> str:
        reply = self._cmd('LINUX_CMD')
        hx = reply[4:] if reply.startswith('CMD ') else reply
        return bytes.fromhex(hx).decode('utf-8', errors='replace')

    def stats(self) -> tuple[int, int, int, int]:
        parts = self._cmd('STATS').split()
        assert parts[0] == 'STATS'
        return int(parts[1]), int(parts[2]), int(parts[3]), int(parts[4])

    # ---- ptp_client.Client Transport interface ----
    def write(self, op: int, params: tuple, payload: bytes) -> None:
        assert op == 0x95E1
        reply = self._cmd('SUBMIT ' + bytes(payload).hex())
        code = int(reply.split()[1])
        if code != 0x2001:
            raise PtpError(code)
        if self.auto_poll:
            self.poll()

    def read(self, op: int, params: tuple, maximum: int) -> bytes:
        if op == 0x95E0:
            reply = self._cmd('HELLO')
        elif op == 0x95E2:
            slo, shi, rid, off, lim = params
            reply = self._cmd(f'FETCH {slo} {shi} {rid} {off} {lim}')
        elif op == 0x95E3:
            slo, shi, rid, act = params
            reply = self._cmd(f'CONTROL {slo} {shi} {rid} {act}')
        else:
            raise ValueError(f'unexpected PTP op 0x{op:x}')
        parts = reply.split(' ', 2)
        code = int(parts[1])
        if code != 0x2001:
            raise PtpError(code)
        return bytes.fromhex(parts[2]) if len(parts) > 2 and parts[2] else b''

    def close(self) -> None:
        try:
            self._cmd('QUIT')
        except Exception:
            pass
        out_err = self.proc.communicate(timeout=15)
        if self.proc.returncode != 0:
            raise AssertionError(f'C bridge exited with rc={self.proc.returncode}:\n{out_err[1]}')


class UsbDebug9Of9ParityE2eTests(unittest.TestCase):
    """Real compiled v4 Core C <-> Python host tool E2E suite for Scales 2/3/4."""

    def _compile_bridge(self, td: Path) -> str:
        c_path = td / 'usb_debug_e2e.c'
        exe_path = td / 'usb_debug_e2e.elf'
        c_path.write_text(_c_bridge_source(), encoding='utf-8', newline='\n')
        srcs = [
            ROOT / 'src/platform/common/port_ptp_shell.c',
            ROOT / 'src/platform/common/port_observation.c',
            ROOT / 'src/ptp.c',
            ROOT / 'src/native_ptp.c',
            ROOT / 'src/ptp_device_info.c',
            ROOT / 'src/observation.c',
            ROOT / 'src/native_rtos.c',
            ROOT / 'src/native_linux.c',
            ROOT / 'src/transfers.c',
            ROOT / 'src/sha256.c',
            ROOT / 'src/memory.c',
        ]
        cmd = [
            'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
            '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
            '-DFX_UNIVERSAL_CORE=1',
            '-DFX_PORT_DDR_MIN=0x1000ULL', '-DFX_PORT_DDR_MAX=0x7fffffffffffULL',
            '-I', to_runner_path(ROOT / 'include'),
            '-I', to_runner_path(ROOT / 'src'),
            '-I', to_runner_path(ROOT / 'src/platform/common'),
            to_runner_path(c_path),
            *(to_runner_path(s) for s in srcs),
            '-o', to_runner_path(exe_path),
        ]
        comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
        self.assertEqual(comp.returncode, 0, f'compile failed:\n{comp.stdout}\n{comp.stderr}')
        return to_runner_path(exe_path)

    def test_01_c_v4_core_ptp_shell_attach_oom_pre_usb_hazard_and_detach_self_verify(self) -> None:
        """Runs real port_ptp_shell.c --self-verify via nr.run_cmd (harvested by coverage ledger)."""
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_usb9_sv_') as td_s:
            exe_r = self._compile_bridge(Path(td_s))
            res = run_cmd([*asan_exec_prefix(), exe_r, '--self-verify'], capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, f'--self-verify failed:\n{res.stdout}\n{res.stderr}')
            self.assertIn('SELF_VERIFY_USB_DEBUG_9OF9_OK', res.stdout)

    def test_02_real_python_clients_all_9of9_v4_core_ops_inline_and_256k_e2e(self) -> None:
        """Drives real Client, RtosDebug, LinuxBridge, Observation over live v4 Core port_ptp_shell.c."""
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_usb9_e2e_') as td_s:
            td = Path(td_s)
            exe_r = self._compile_bridge(td)
            tr = _CProcessTransport(exe_r)
            try:
                # 1. Pre-USB attach with 5-ROM stock capacity 0x1FFFF8 -> 256 KiB payload, 0 payload() calls!
                r_att, plim, pcalls, ccalls = tr.attach(0x1FFFF8)
                self.assertEqual((r_att, plim, pcalls, ccalls), (0, 262144, 0, 1))
                tr.enable(True)

                # 2. HELLO + Op 9 IDENTITY (FXI1) via real Client.hello()
                client = Client(tr)
                hello = client.hello()
                self.assertEqual(hello['payload_limit'], 262144)
                self.assertEqual(hello['capabilities'], 511)
                self.assertTrue(hello['job_control'])
                self.assertTrue(hello['identity_available'])
                self.assertEqual(hello['model'], 'ZR')
                self.assertEqual(hello['identity']['capabilities'], 511)

                # 2b. Scale-2 Capability Truth Invariant:
                #     - Every unknown/unadvertised op (0, 10, 15, 65535) MUST return FX_PTP_UNSUPPORTED (5)
                for bad_op in (0, 10, 15, 65535):
                    client.submit(bad_op, b'')
                    with self.assertRaises(BackendError) as bad_ctx:
                        client.fetch()
                    self.assertEqual(bad_ctx.exception.code, 5, f'op={bad_op} must return FX_PTP_UNSUPPORTED(5)')
                with self.assertRaises(RuntimeError):
                    client.query(10, b'')

                # 3. Op 1 STATUS + Op 2 ECHO (0 B, 1 B, 1 KiB, 64 KiB, 256 KiB max negotiated!)
                st = client.query(1)
                self.assertEqual(len(st), 32)
                self.assertEqual(struct.unpack_from('<3I', st, 0), (110, 1, 511))
                for sz in (0, 1, 1024, 65536, 262144):
                    pat = bytes(((i * 37 + 11) & 0xFF) for i in range(sz))
                    self.assertEqual(client.query(2, pat), pat)

                # 4. Out-of-band CONTROL (0x95e3): QUEUED -> STATUS -> CANCEL -> RELEASE
                tr.auto_poll = False
                req_id = client.submit(2, b'queued-job')
                jc_q = client.job_control(0, req_id)
                self.assertEqual(jc_q['state'], 1)  # QUEUED
                jc_c = client.cancel()
                self.assertEqual(jc_c['state'], 4)  # CANCELLED
                self.assertTrue(jc_c['cancel_requested'])
                self.assertIsNone(client.pending)
                jc_r = client.release(req_id)
                self.assertEqual(jc_r['state'], 5)  # RELEASED
                tr.auto_poll = True

                # 5. Op 3 DIAGNOSTICS (FXD1 128 B from live Core FxPortState worker + resident!)
                diag = client.diagnostics()
                self.assertEqual((diag['phase'], diag['task_id'], diag['capabilities']), (4, 77, 511))
                self.assertEqual((diag['invocations'], diag['el0_entries'], diag['el0_exits']), (12, 5, 5))
                self.assertEqual((diag['faults'], diag['outstanding'], diag['card_load_attempts']), (1, 2, 2))
                self.assertEqual(diag['esr'], '0x96000004')
                self.assertEqual(diag['module_bytes'], 98304 + 4096)
                # 5b. Op 3 DIAGNOSTICS + b'PERF' -> FXP1 200 B boot-perf schema + malformed rejections
                perf = client.boot_perf()
                self.assertEqual((perf['version'], perf['bytes']), (1, 200))
                self.assertIn('dir_scan', perf['ms'])
                self.assertIn('deferred_load', perf['ms'])
                for bad_p in (b'PER', b'XXXX', b'PERFX'):
                    with self.assertRaises(BackendError):
                        client.query(3, bad_p)

                # 6. Op 4 REGIONS (0, 2, and 35 owners -> multi-page FXR3) + Op 5 READ_REGION (64 KiB!)
                tr.set_owners(0)
                self.assertEqual(client.regions(), [])
                tr.set_owners(2)
                regs2 = client.regions()
                # Real Core port_ptp_shell.c retires odd package holes (id 1, 3) and serves even module-images (2, 4)
                self.assertEqual([r['id'] for r in regs2], [2, 4])
                self.assertEqual([r['name'] for r in regs2], ['module-image', 'module-image'])
                self.assertEqual([r['size'] for r in regs2], [98304, 4096])
                # Legacy FXR2 (0-byte request) works for <= 4 owners (verify owner field == 1, kills port_ptp_shell.c:386 +1u->+2u)
                fxr2 = client.query(4, b'')
                self.assertEqual(fxr2[:4], b'FXR2')
                self.assertEqual(struct.unpack_from('<I', fxr2, 16 + 24)[0], 1)
                # 35 owners -> 34 live module-images (>31 rows/page -> multi-page FXR3!) + sparse owner 2 hole!
                tr.set_owners(35)
                regs35 = client.regions()
                self.assertEqual(len(regs35), 34)
                self.assertNotIn(2, {r['owner'] for r in regs35})
                self.assertEqual(regs35[-1]['owner'], 35)
                # Legacy FXR2 rejects > 4 owners
                with self.assertRaises(BackendError):
                    client.query(4, b'')
                # Op 5 READ_REGION: 65,536-byte high-throughput read + resident read + bounds/overflow/hole rejections
                big_chunk = client.read_region(2, 4096, 65536)
                expected_big = bytes((((i + 4096) * 7 + 3) & 0xFF) for i in range(65536))
                self.assertEqual(big_chunk, expected_big)
                res_chunk = client.read_region(6, 0, 256)  # slot 2 = owner 3 live FxResident
                self.assertEqual(res_chunk, bytes(((i * 11 + 5) & 0xFF) for i in range(256)))
                with self.assertRaises(BackendError):
                    client.read_region(1, 0, 16)  # retired odd package hole
                with self.assertRaises(BackendError):
                    client.read_region(4, 0, 16)  # sparse retired owner 2 gap
                with self.assertRaises(BackendError):
                    client.read_region(2, 98304, 1)  # past EOF
                with self.assertRaises(BackendError):
                    client.read_region(2, 0xFFFFFFF0, 32)  # uint32 overflow

                # 7. Op 7 RTOS_MONITOR (FXT1, translate, 16 KiB R/W, cmd, call, call_ext, op=9 bin, op=10 recover)
                rtos = RtosDebug(client)
                regs_t = rtos.registers()
                self.assertTrue(regs_t['binary_loader'])
                self.assertTrue(regs_t['recoverable'])
                ram_addr, _ram_sz, callee_addr = tr.addrs()
                self.assertFalse(rtos.translate(ram_addr)['fault'])
                self.assertTrue(rtos.translate(0x12340000)['fault'])
                blob16 = bytes(((i * 53 + 9) & 0xFF) for i in range(16384))
                self.assertEqual(rtos.write(ram_addr, blob16), 16384)
                self.assertEqual(rtos.read(ram_addr, 16384), blob16)
                jid = rtos.submit_command('diag hello')
                tr.rtos_step()
                js = rtos.job_status()
                self.assertEqual((js['state'], js['job']), ('done', jid))
                self.assertIn(b'CMD:diag:hello', rtos.read_output(jid, 0, js['produced']))
                rtos.acknowledge(jid)
                cid = rtos.submit_call(callee_addr, (7, 1, 2, 3, 4, 5, 6, 7))
                tr.rtos_step()
                self.assertEqual(rtos.job_status()['result'], 7 * 10 + 28)
                rtos.acknowledge(cid)
                frame560 = bytearray(560)
                struct.pack_into('<4I', frame560, 0, 1, 560, 0, 0)
                struct.pack_into('<8Q', frame560, 16, 9, 1, 1, 1, 1, 1, 1, 1)
                xid = rtos.submit_call_ext(callee_addr, bytes(frame560))
                tr.rtos_step()
                self.assertEqual(rtos.call_ext_result(xid)['result'][0], 97)
                rtos.acknowledge(xid)
                binfo = rtos.bin_info()
                self.assertEqual(binfo['max_slots'], 16)
                bcode = b'\xc0\x03\x5f\xd6' * 16
                balloc = rtos.bin_alloc(len(bcode))
                self.assertEqual(rtos.write(balloc['address'], bcode), len(bcode))
                rtos.bin_prepare(balloc['slot'], crc32=zlib.crc32(bcode) & 0xFFFFFFFF)
                rtos.request(9, struct.pack('<II', 3, balloc['slot']))
                tr.rtos_busy(1)
                tr.rtos_revoke()
                with self.assertRaises(BackendError):
                    rtos.recover()
                tr.rtos_busy(0)
                rtos.recover()
                self.assertEqual(rtos.job_status()['state'], 'idle')

                # 8. Op 6 LINUX_BRIDGE (FXB1 v3, op=1 shared alloc, op=8 12 KiB staging + CRC32 + stage 4 dd)
                lin = LinuxBridge(client)
                self.assertEqual(lin.status()['version'], 3)
                lin.call(1, struct.pack('<Q', lin.nonce))
                lst2 = lin.status()
                self.assertEqual(lst2['nonce'], lin.nonce)
                self.assertNotEqual(lst2['address'], 0)
                stage_payload = bytes(((i * 19 + 3) & 0xFF) for i in range(12000))
                self.assertEqual(len(lin.call(8, struct.pack('<II', 0, len(stage_payload)))), 12)
                lin.call(8, struct.pack('<II', 1, 0) + stage_payload[:6000])
                lin.call(8, struct.pack('<II', 1, 6000) + stage_payload[6000:])
                fin = lin.call(8, struct.pack('<I', 2))
                self.assertEqual(struct.unpack_from('<I', fin, 12)[0], zlib.crc32(stage_payload) & 0xFFFFFFFF)
                lin.call(7, struct.pack('<II', 4, 1))
                cmd_sent = tr.last_linux_cmd()
                self.assertIn('dd if=/dev/oscom_memhelper', cmd_sent)
                self.assertIn('FXL3', cmd_sent)

                # 9. Op 8 OBSERVATION through REAL port_observation.c — Template 1 + Template 2!
                obs = Observation(client)
                desc = obs.describe()
                self.assertGreater(desc['chunk_bytes'], 1024)
                self.assertTrue(desc['available']['generic_segments'])
                self.assertTrue(desc['available']['video_pool_read'])
                # 9a. Template 1 allow_disconnect=False -> USB disconnect cancels capture
                nonce_cancel = b'\x11' * 16
                obs.arm(nonce_cancel, period_ms=100, duration_ms=5000, maximum=4, allow_disconnect=False)
                tr.obs_step(0, 1)
                tr.disconnect()
                tr.obs_step(2400000, 1)
                client = Client(tr)
                client.hello()
                obs = Observation(client)
                obs.describe()
                found_c = obs.find(nonce_cancel)
                self.assertEqual((found_c['phase'], found_c['reason']), ('CANCELLED', 5))
                obs.release(found_c)

                # 9b. Template 1 allow_disconnect=True -> offline disconnect survival + FIND + export!
                nonce_surv = b'\x22' * 16
                tkt_s = obs.arm(nonce_surv, period_ms=100, duration_ms=5000, maximum=2, allow_disconnect=True)
                self.assertEqual(tkt_s['phase'], 'ARMED')
                tr.disconnect()
                self.assertEqual(tr.obs_step(0, 1)[:2], (2, 1))
                self.assertEqual(tr.obs_step(2400000, 1)[:2], (4, 2))
                client = Client(tr)
                client.hello()
                obs = Observation(client)
                obs.describe()
                found_s = obs.find(nonce_surv)
                self.assertEqual((found_s['phase'], found_s['records']), ('COMPLETE', 2))
                export_path = td / 'obs_t1_offline.bin'
                exp = obs.export(found_s, export_path)
                self.assertEqual(len(exp['records']), 2)
                self.assertTrue(exp['records'][0]['context_equal_before_after'])
                self.assertEqual(hashlib.sha256(export_path.read_bytes()).hexdigest(), found_s['sha256'])
                obs.release(found_s)
                # Replay of used nonce -> FX_PTP_STALE (3)
                with self.assertRaises(BackendError) as ctx_rep:
                    obs.arm(nonce_surv, period_ms=100, duration_ms=5000, maximum=1, allow_disconnect=False)
                self.assertEqual(ctx_rep.exception.code, 3)

                # 9c. Template 2 generic custom segments (1, 4, 16) in Z9/Z6III mode (svc.observation == NULL)!
                tr.set_obs_profile(False)
                obs2 = Observation(client)
                desc2 = obs2.describe()
                self.assertEqual((desc2['template'], desc2['record_bytes']), (2, 0))
                self.assertTrue(desc2['available']['generic_segments'])
                self.assertFalse(desc2['available']['video_pool_read'])
                # Template 1 MUST fail when svc.observation == NULL
                with self.assertRaises(BackendError):
                    obs2.arm(b'\x40' * 16, period_ms=100, duration_ms=5000, maximum=1, allow_disconnect=False)
                # Valid 1-segment snapshot
                segs1 = [(ram_addr + 0, 64)]
                t2_1 = obs2.arm(b'\x41' * 16, period_ms=100, duration_ms=5000, maximum=1, snapshot=True, segments=segs1)
                self.assertEqual(t2_1['template'], 2)
                self.assertEqual(tr.obs_step(0, 1)[:2], (4, 1))
                exp2_1 = obs2.export(t2_1, td / 'obs_t2_1seg.bin')
                self.assertEqual(len(exp2_1['records']), 1)
                self.assertEqual(bytes.fromhex(exp2_1['records'][0]['segments'][0]['raw_hex']), blob16[:64])
                obs2.release(t2_1)
                # Valid 16-segment offline disconnect survival capture!
                segs16 = [(ram_addr + i * 256, 128) for i in range(16)]
                nonce_t2 = b'\x42' * 16
                t2_16 = obs2.arm(nonce_t2, period_ms=100, duration_ms=5000, maximum=2, allow_disconnect=True, segments=segs16)
                tr.disconnect()
                self.assertEqual(tr.obs_step(0, 1)[:2], (2, 1))
                self.assertEqual(tr.obs_step(2400000, 1)[:2], (4, 2))
                client = Client(tr)
                client.hello()
                obs2 = Observation(client)
                obs2.describe()
                f_t2 = obs2.find(nonce_t2)
                self.assertEqual((f_t2['phase'], f_t2['template'], f_t2['records']), ('COMPLETE', 2, 2))
                exp2_16 = obs2.export(f_t2, td / 'obs_t2_16seg.bin')
                self.assertEqual(len(exp2_16['records']), 2)
                self.assertEqual(len(exp2_16['records'][0]['segments']), 16)
                for idx, (saddr, slen) in enumerate(segs16):
                    seg_dec = exp2_16['records'][0]['segments'][idx]
                    self.assertEqual(int(seg_dec['address'], 16), saddr)
                    self.assertEqual(bytes.fromhex(seg_dec['raw_hex']), blob16[idx * 256:idx * 256 + slen])
                obs2.release(f_t2)
                # Invalid Template 2 wire inputs: 0 segs, 17 segs, 0-len seg, reserved!=0, truncated, oversized >524288
                for bad_t2_body in (
                    b'\x51' * 16 + struct.pack('<6I', 2, 100, 5000, 1, 0, 0),  # 0 segments
                    b'\x52' * 16 + struct.pack('<6I', 2, 100, 5000, 1, 0, 17) + struct.pack('<QII', ram_addr, 8, 0) * 17,
                    b'\x53' * 16 + struct.pack('<6I', 2, 100, 5000, 1, 0, 1) + struct.pack('<QII', ram_addr, 0, 0),
                    b'\x54' * 16 + struct.pack('<6I', 2, 100, 5000, 1, 0, 1) + struct.pack('<QII', ram_addr, 8, 1),
                    b'\x55' * 16 + struct.pack('<6I', 2, 100, 5000, 1, 0, 2) + struct.pack('<QII', ram_addr, 8, 0),
                    b'\x56' * 16 + struct.pack('<6I', 2, 100, 5000, 1, 0, 1) + struct.pack('<QII', ram_addr, 524288, 0),
                ):
                    with self.assertRaises(BackendError):
                        obs2.query(2, bad_t2_body)
                # Source read error on Template 2 transitions to FX_OBS_FAULT (7) / FX_OBS_SOURCE_ERROR (6) with error=1
                t2_err = obs2.arm(b'\x57' * 16, period_ms=100, duration_ms=5000, maximum=1, snapshot=True, segments=segs1)
                self.assertEqual(tr.obs_step(0, 1, fail_read=1), (7, 1, 6))
                exp_err = obs2.export(t2_err, td / 'obs_t2_err.bin')
                self.assertEqual(exp_err['status']['phase'], 'FAULT')
                self.assertEqual(exp_err['records'][0]['segments'][0]['error'], 1)
                obs2.release(t2_err)
                # Local revoke (allowed=0) ALWAYS revokes even with allow_disconnect=True
                obs2.arm(b'\x58' * 16, period_ms=100, duration_ms=5000, maximum=4, allow_disconnect=True, segments=segs1)
                pr, _, rsn = tr.obs_step(0, 0, fail_read=0)
                self.assertEqual((pr, rsn), (6, 4))  # CANCELLED, FX_OBS_LOCAL_REVOKE
                tr.set_obs_profile(True)

                # 10. Real fx_port_ptp_set_enabled(0) + stepped OOM fallback through Client.hello() (256K->64K->1K)
                tr.enable(False)
                self.assertEqual(tr.detach(), (0, 1024, 0))
                r_oom64, pl_oom64, _, _ = tr.attach(0x1FFFF8, 3 * (32 + 65536 + 64) + 64)
                self.assertEqual((r_oom64, pl_oom64), (0, 65536))
                tr.enable(True)
                client = Client(tr)
                h_oom64 = client.hello()
                self.assertEqual(h_oom64['payload_limit'], 65536)
                self.assertEqual(client.query(2, b'Z' * 8192), b'Z' * 8192)
                tr.enable(False)
                self.assertEqual(tr.detach(), (0, 1024, 0))
                r_oom1k, pl_oom1k, _, _ = tr.attach(0x1FFFF8, 128)
                self.assertEqual((r_oom1k, pl_oom1k), (0, 1024))
                tr.enable(True)
                client = Client(tr)
                h_after = client.hello()
                self.assertEqual(h_after['payload_limit'], 1024)
                self.assertEqual(client.query(2, b'inline-ok'), b'inline-ok')
            finally:
                tr.close()

    def test_03_ptp_multithread_tsan_concurrency_torture(self) -> None:
        """3-thread TSan torture: USB submit/fetch/control vs worker poll vs disconnect/attach/detach."""
        ensure_tsan_ready(self)
        c_src = r'''
#include <assert.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "fenestra_ptp.h"

static FxPtp g_ptp;
static _Atomic int g_stop = 0;
static const uint8_t g_id32[32] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,
                                   17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32};
static const FxPtpIdentity g_id = {
    .firmware = 110u, .capabilities = FX_PTP_CAPABILITIES, .flags = 1u | FX_PTP_FLAG_CONTROL,
    .model = "ZR", .revision = "C 1.10", .application = g_id32, .module_target = g_id32, .build = g_id32,
};

static uint32_t echo_backend(void *ctx, uint16_t op, const uint8_t *in, uint32_t bytes,
                             uint8_t *out, uint32_t *n) {
    (void)ctx;
    if (op == FX_PTP_ECHO) {
        if (bytes > *n) return FX_PTP_ARGUMENT;
        if (bytes) memcpy(out, in, bytes);
        *n = bytes;
        return FX_PTP_OK;
    }
    return FX_PTP_UNSUPPORTED;
}

static void *worker_thread(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        (void)fx_ptp_poll(&g_ptp, echo_backend, NULL);
    }
    return NULL;
}

static uint8_t *g_slab_a = NULL;
static uint32_t g_fl = 0u;
static void *disconnect_thread(void *arg) {
    (void)arg;
    for (int i = 0; i < 400; ++i) {
        if ((i & 7) == 0) {
            fx_ptp_disconnect(&g_ptp);
        } else if ((i & 31) == 15) {
            fx_ptp_enable(&g_ptp, 0);
            uint8_t *o0 = NULL, *o1 = NULL, *o2 = NULL;
            if (fx_ptp_detach_buffers(&g_ptp, &o0, &o1, &o2) == FX_PTP_OK && o0) {
                assert(o0 == g_slab_a);
                (void)fx_ptp_attach_buffers(&g_ptp, g_slab_a, g_slab_a + g_fl, g_slab_a + 2u * g_fl, 16384u);
            }
            fx_ptp_enable(&g_ptp, 1);
        }
        sched_yield();
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    return NULL;
}

int main(void) {
    alarm(30);
    fx_ptp_init_target(&g_ptp, &g_id);
    uint32_t pl = 16384u;
    g_fl = FX_PTP_HEADER + pl;
    g_slab_a = (uint8_t *)calloc(3u, g_fl);
    assert(g_slab_a != NULL);
    assert(fx_ptp_attach_buffers(&g_ptp, g_slab_a, g_slab_a + g_fl, g_slab_a + 2u * g_fl, pl) == FX_PTP_OK);
    fx_ptp_enable(&g_ptp, 1);

    pthread_t tw, td;
    assert(pthread_create(&tw, NULL, worker_thread, NULL) == 0);
    assert(pthread_create(&td, NULL, disconnect_thread, NULL) == 0);

    uint8_t *frame = (uint8_t *)calloc(1u, g_fl);
    uint8_t *resp = (uint8_t *)calloc(1u, g_fl);
    uint8_t h64[64], c32[32];
    uint32_t req_id = 0u;
    uint64_t sess = 0u;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        if (fx_ptp_hello(&g_ptp, h64) == FX_PTP_OK) {
            sess = fx_ptp_get64(h64 + 8u);
            req_id = 1u;
        }
        if (!sess) continue;
        uint32_t n = 1024u;
        memset(frame, 0, FX_PTP_HEADER + n);
        memcpy(frame, "FXP2", 4u); frame[4] = FX_PTP_VERSION; frame[6] = FX_PTP_ECHO;
        fx_ptp_put64(frame + 8u, sess); fx_ptp_put32(frame + 16u, req_id); fx_ptp_put32(frame + 20u, n);
        memset(frame + FX_PTP_HEADER, (int)(req_id & 0xffu), n);
        fx_ptp_put32(frame + 28u, fx_ptp_crc(frame, FX_PTP_HEADER + n));
        uint32_t sr = fx_ptp_submit(&g_ptp, frame, FX_PTP_HEADER + n);
        if (sr == FX_PTP_OK) {
            uint32_t got = 0u;
            (void)fx_ptp_control(&g_ptp, sess, req_id, FX_PTP_JOB_STATUS, c32);
            uint32_t fr = fx_ptp_fetch(&g_ptp, sess, req_id, 0u, resp, g_fl, &got);
            if (fr == FX_PTP_OK) {
                assert(got == FX_PTP_HEADER + n);
                assert(resp[FX_PTP_HEADER] == (uint8_t)(req_id & 0xffu));
                ++req_id;
            }
        }
    }

    assert(pthread_join(td, NULL) == 0);
    assert(pthread_join(tw, NULL) == 0);
    fx_ptp_enable(&g_ptp, 0);
    (void)fx_ptp_poll(&g_ptp, echo_backend, NULL);
    assert(fx_ptp_detach_buffers(&g_ptp, NULL, NULL, NULL) == FX_PTP_OK);
    free(frame); free(resp); free(g_slab_a);
    puts("TSAN_PTP_CONCURRENCY_OK");
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_usb9_tsan_') as td_s:
            td = Path(td_s)
            c_path = td / 'ptp_tsan.c'
            exe_path = td / 'ptp_tsan.elf'
            c_path.write_text(c_src, encoding='utf-8', newline='\n')
            cmd = [
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=thread', '-pthread',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                to_runner_path(c_path),
                to_runner_path(ROOT / 'src/ptp.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(exe_path),
            ]
            comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
            self.assertEqual(comp.returncode, 0, f'TSan compile failed:\n{comp.stdout}\n{comp.stderr}')
            res = run_cmd([*tsan_exec_prefix(), to_runner_path(exe_path)], capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, f'TSan run failed:\n{res.stdout}\n{res.stderr}')
            self.assertIn('TSAN_PTP_CONCURRENCY_OK', res.stdout)

    def test_04_scale4_about_page_7row_and_easter_egg_asan_ubsan(self) -> None:
        """Compiles & runs real src/platform/common/port_about_ui.c verifying 7-row About + Easter Eggs."""
        ensure_gcc_ready(self)
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_usb9_about_') as td_s:
            td = Path(td_s)
            c_path = td / 'about_scale4.c'
            exe_path = td / 'about_scale4.elf'
            c_path.write_text(_c_about_scale4_source(), encoding='utf-8', newline='\n')
            srcs = [
                ROOT / 'src/platform/common/port_about_ui.c',
                ROOT / 'src/native_menu.c',
                ROOT / 'src/text_fit.c',
                ROOT / 'src/text_page.c',
                ROOT / 'src/text_regions.c',
                ROOT / 'src/memory.c',
            ]
            cmd = [
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-DFX_UNIVERSAL_CORE=1',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(c_path),
                *(to_runner_path(s) for s in srcs),
                '-o', to_runner_path(exe_path),
            ]
            comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
            self.assertEqual(comp.returncode, 0, f'about compile failed:\n{comp.stdout}\n{comp.stderr}')
            res = run_cmd([*asan_exec_prefix(), to_runner_path(exe_path)], capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, f'about run failed:\n{res.stdout}\n{res.stderr}')
            self.assertIn('SCALE4_ABOUT_7ROW_AND_EASTER_EGG_OK', res.stdout)

    def test_05_five_target_registry_and_compiled_v4_core_parity_contract(self) -> None:
        """Verifies all 5 targets exist and compiles real C v4 ABI/wire/CLI contract assertions."""
        ensure_gcc_ready(self)
        expected_targets = {'zr-c110', 'zr-c200', 'z9-c532', 'z9-c533', 'z63-c201'}
        actual_targets = set(builder_specs(ROOT).keys())
        self.assertTrue(expected_targets.issubset(actual_targets),
                        f'missing targets: {expected_targets - actual_targets}')
        c_check = r'''
#include <assert.h>
#include <stdio.h>
#include "fenestra_about.h"
#include "fenestra_core_port.h"
#include "fenestra_observation.h"
#include "fenestra_port_services.h"
#include "fenestra_ptp.h"

int main(void) {
    _Static_assert(FX_CORE_PORT_ABI == 4, "FxCorePort ABI must be v4");
    _Static_assert(FX_PORT_SERVICES_ABI == 4u, "FxPortServices ABI must be v4");
    _Static_assert(FX_PTP_CAPABILITIES == 511u, "all 9/9 USB debug capabilities must be advertised");
    _Static_assert(FX_PTP_PAYLOAD == 1024u, "inline PTP payload floor");
    _Static_assert(FX_PTP_MAX_PAYLOAD == 262144u, "negotiated PTP payload ceiling 256 KiB");
    _Static_assert(FX_OBS_MAX_SEGMENTS == 16u, "observation max custom segments");
    _Static_assert(FX_ABOUT_ROW_COUNT == 7u, "About page 7-row layout");
    FxPtp p;
    fx_ptp_init(&p);
    assert(fx_ptp_detach_buffers(&p, NULL, NULL, NULL) == FX_PTP_OK);
    printf("CORE_PORT_ABI=%u CAPS=%u\n", (unsigned)FX_CORE_PORT_ABI, (unsigned)FX_PTP_CAPABILITIES);
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_usb9_abi_') as td_s:
            td = Path(td_s)
            c_p = td / 'abi_check.c'
            e_p = td / 'abi_check.elf'
            c_p.write_text(c_check, encoding='utf-8', newline='\n')
            comp = run_cmd([
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=address,undefined', '-fno-omit-frame-pointer',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                to_runner_path(c_p),
                to_runner_path(ROOT / 'src/ptp.c'),
                to_runner_path(ROOT / 'src/memory.c'),
                '-o', to_runner_path(e_p),
            ], capture_output=True, text=True, timeout=60)
            self.assertEqual(comp.returncode, 0, f'abi check compile failed:\n{comp.stdout}\n{comp.stderr}')
            ran = run_cmd([*asan_exec_prefix(), to_runner_path(e_p)], capture_output=True, text=True, timeout=30)
            self.assertEqual(ran.returncode, 0, f'abi check run failed:\n{ran.stdout}\n{ran.stderr}')
            self.assertIn('CORE_PORT_ABI=4 CAPS=511', ran.stdout)
            help_r = subprocess.run(
                [sys.executable, '-B', str(ROOT / 'host/ptp_observe.py'), '--help'],
                capture_output=True, text=True, timeout=15,
            )
            self.assertEqual(help_r.returncode, 0, help_r.stderr)
            self.assertIn('--segment', help_r.stdout, 'v4 host/ptp_observe.py must support --segment ADDR:LEN')

    def test_06_port_ptp_shell_multithread_tsan_set_enabled_vs_poll_torture(self) -> None:
        """#273 3-thread TSan torture on REAL port_ptp_shell.c: GUI set_enabled(1/0) vs Loader poll vs USB traffic."""
        ensure_tsan_ready(self)
        c_src = r'''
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
#include "fenestra_ptp.h"
#include "fenestra_native_ptp.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_linux.h"
#include "fenestra_observation.h"

static FxPortState g_state;
static FxPtp g_ptp;
static FxRtos g_rtos;
static FxLinuxBridge g_linux;
static FxObservation g_obs;
static _Atomic int g_stop = 0;
static _Atomic int g_active = 1;
static _Atomic uint32_t g_alloc_live = 0u;
static _Atomic uint64_t g_disc_epoch = 1u;
static _Atomic uint32_t g_toggles = 0u;
static _Atomic uint32_t g_polls = 0u;
static _Atomic uint32_t g_usb_ok = 0u;

static const uint8_t g_sha[32] = {1,2,3,4,5,6,7,8,9,10,11,12,13,14,15,16,
                                  17,18,19,20,21,22,23,24,25,26,27,28,29,30,31,32};
static const FxPtpIdentity g_id = {
    .firmware = 110u, .capabilities = FX_PTP_CAPABILITIES, .flags = 1u | FX_PTP_FLAG_CONTROL,
    .model = "ZR", .revision = "C 1.10", .application = g_sha, .module_target = g_sha, .build = g_sha,
};

static FxPtp *ptp_state_cb(void) { return &g_ptp; }
static int ptp_active_cb(void) { return atomic_load_explicit(&g_active, memory_order_acquire); }
static uint32_t ptp_cap_cb(void) { return 32768u + FX_PTP_HEADER; }
static const FxNativePtpProfile g_ptp_prof = {
    .state = ptp_state_cb,
    .active = ptp_active_cb,
    .capacity = ptp_cap_cb,
};
static const FxNativeDisplayProfile g_disp_prof = {
    .ram_begin = UINT64_C(0x1000),
    .ram_end = UINT64_C(0x7fffffffffff),
};
static FxPortHal g_hal = {
    .comm = { .ptp_capabilities = FX_PTP_CAPABILITIES, .ptp_identity = &g_id },
};
static FxPortBoardProfile g_board = {
    .model = "ZR", .version = "C 1.10", .tag = "zr-c110",
    .ptp_version_code = 110u,
    .ddr_min = UINT64_C(0x1000), .ddr_max = UINT64_C(0x7fffffffffff),
};
static FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = (uint32_t)sizeof(FxPortServicesV4),
    .hal = &g_hal,
    .board = &g_board,
    .display_ui = { .display = &g_disp_prof },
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
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; return 1u; }
FxObservation *fx_port_menu_observation(int c) { (void)c; return &g_obs; }
uint64_t fx_port_menu_observation_boot(void) { return 1u; }
uint64_t fx_port_menu_observation_disconnect_epoch(int bump) {
    if (bump) return atomic_fetch_add_explicit(&g_disc_epoch, 1u, memory_order_acq_rel) + 1u;
    return atomic_load_explicit(&g_disc_epoch, memory_order_acquire);
}
uint64_t fx_port_startup_token(void *ctx) { (void)ctx; return 1u; }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *arg, void *st, uint32_t sz) {
    (void)fn; (void)arg; (void)st; (void)sz; if (sc) sc->id = 1; return FX_OK;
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
int fx_rtos_read(uint64_t a, uint32_t n, uint8_t *d, uint64_t *p) {
    (void)a; (void)n; (void)d; if (p) *p = 1u; return 0;
}
int fx_rtos_quiesced(void) { return 1; }
void fx_linux_tick(uint64_t s, uint32_t g, int e) { (void)s; (void)g; (void)e; }
void fx_linux_revoke(void) {}
int fx_linux_quiesced(void) { return 1; }
uint32_t fx_linux_request(const uint8_t *i, uint32_t n, uint8_t *o, uint32_t *c) {
    (void)i; (void)n; (void)o; *c = 0u; return FX_PTP_UNSUPPORTED;
}

void *fx_port_allocate(uint32_t bytes) {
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

static void *gui_toggle_thread(void *arg) {
    (void)arg;
    for (int i = 0; i < 600; ++i) {
        fx_port_ptp_set_enabled(&g_state, 1);
        sched_yield();
        if ((i & 15) == 7) {
            fx_port_ptp_disconnect();
            fx_ptp_disconnect(&g_ptp);
        }
        fx_port_ptp_set_enabled(&g_state, 0);
        if ((i & 7) == 3) {
            atomic_store_explicit(&g_active, 0, memory_order_release);
            sched_yield();
            atomic_store_explicit(&g_active, 1, memory_order_release);
        }
        atomic_fetch_add_explicit(&g_toggles, 1u, memory_order_relaxed);
        sched_yield();
    }
    atomic_store_explicit(&g_stop, 1, memory_order_release);
    return NULL;
}

static void *loader_poll_thread(void *arg) {
    (void)arg;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        fx_port_ptp_poll();
        atomic_fetch_add_explicit(&g_polls, 1u, memory_order_relaxed);
        sched_yield();
    }
    return NULL;
}

int main(void) {
    alarm(30);
    memset(&g_state, 0, sizeof(g_state));
    memset(&g_rtos, 0, sizeof(g_rtos));
    memset(&g_linux, 0, sizeof(g_linux));
    fx_observation_init(&g_obs);
    fx_port_ptp_init(&g_ptp);
    fx_port_ptp_set_enabled(&g_state, 1);

    pthread_t t_gui, t_poll;
    assert(pthread_create(&t_gui, NULL, gui_toggle_thread, NULL) == 0);
    assert(pthread_create(&t_poll, NULL, loader_poll_thread, NULL) == 0);

    uint32_t max_frame = FX_PTP_HEADER + 32768u;
    uint8_t *req = (uint8_t *)calloc(1u, max_frame);
    uint8_t *resp = (uint8_t *)calloc(1u, max_frame);
    uint8_t h64[64], c32[32];
    uint64_t sess = 0u;
    uint32_t req_id = 1u;
    while (!atomic_load_explicit(&g_stop, memory_order_acquire)) {
        if (fx_ptp_hello(&g_ptp, h64) == FX_PTP_OK) {
            sess = fx_ptp_get64(h64 + 8u);
            req_id = 1u;
        }
        if (!sess) { sched_yield(); continue; }
        uint32_t plim = fx_ptp_payload_limit(&g_ptp);
        uint32_t n = plim >= 8192u ? 4096u : 512u;
        memset(req, 0, FX_PTP_HEADER + n);
        memcpy(req, "FXP2", 4u); req[4] = FX_PTP_VERSION; req[6] = FX_PTP_ECHO;
        fx_ptp_put64(req + 8u, sess); fx_ptp_put32(req + 16u, req_id); fx_ptp_put32(req + 20u, n);
        memset(req + FX_PTP_HEADER, (int)(req_id & 0xffu), n);
        fx_ptp_put32(req + 28u, fx_ptp_crc(req, FX_PTP_HEADER + n));
        if (fx_ptp_submit(&g_ptp, req, FX_PTP_HEADER + n) == FX_PTP_OK) {
            uint32_t got = 0u;
            (void)fx_ptp_control(&g_ptp, sess, req_id, FX_PTP_JOB_STATUS, c32);
            if (fx_ptp_fetch(&g_ptp, sess, req_id, 0u, resp, max_frame, &got) == FX_PTP_OK) {
                assert(got == FX_PTP_HEADER + n);
                assert(resp[FX_PTP_HEADER] == (uint8_t)(req_id & 0xffu));
                atomic_fetch_add_explicit(&g_usb_ok, 1u, memory_order_relaxed);
                ++req_id;
            }
        }
        sched_yield();
    }

    assert(pthread_join(t_gui, NULL) == 0);
    assert(pthread_join(t_poll, NULL) == 0);

    /* Final quiesce & leak-free teardown */
    atomic_store_explicit(&g_active, 1, memory_order_release);
    fx_port_ptp_set_enabled(&g_state, 0);
    fx_port_ptp_poll();
    fx_port_ptp_try_detach_buffers(&g_state);
    assert(g_state.ptp_ext_slab == NULL);
    assert(atomic_load_explicit(&g_state.ptp_ext_attached, memory_order_acquire) == 0u);
    assert(fx_ptp_payload_limit(&g_ptp) == FX_PTP_PAYLOAD);
    if (g_state.obs_state) {
        fx_port_release(g_state.obs_state);
        g_state.obs_state = NULL;
    }
    assert(atomic_load_explicit(&g_alloc_live, memory_order_acquire) == 0u);
    free(req); free(resp);
    printf("TSAN_PORT_PTP_SHELL_OK toggles=%u polls=%u usb_ok=%u\n",
           atomic_load(&g_toggles), atomic_load(&g_polls), atomic_load(&g_usb_ok));
    return 0;
}
'''
        with tempfile.TemporaryDirectory(dir=TMP_ROOT, prefix='fx_usb9_tsan_shell_') as td_s:
            td = Path(td_s)
            c_path = td / 'port_ptp_shell_tsan.c'
            exe_path = td / 'port_ptp_shell_tsan.elf'
            c_path.write_text(c_src, encoding='utf-8', newline='\n')
            srcs = [
                ROOT / 'src/platform/common/port_ptp_shell.c',
                ROOT / 'src/platform/common/port_observation.c',
                ROOT / 'src/ptp.c',
                ROOT / 'src/native_ptp.c',
                ROOT / 'src/ptp_device_info.c',
                ROOT / 'src/observation.c',
                ROOT / 'src/transfers.c',
                ROOT / 'src/sha256.c',
                ROOT / 'src/memory.c',
            ]
            cmd = [
                'gcc', '-std=c11', '-O1', '-g', '-Wall', '-Wextra', '-Werror',
                '-fsanitize=thread', '-pthread',
                '-DFX_UNIVERSAL_CORE=1',
                '-DFX_PORT_DDR_MIN=0x1000ULL', '-DFX_PORT_DDR_MAX=0x7fffffffffffULL',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                to_runner_path(c_path),
                *(to_runner_path(s) for s in srcs),
                '-o', to_runner_path(exe_path),
            ]
            comp = run_cmd(cmd, capture_output=True, text=True, timeout=120)
            self.assertEqual(comp.returncode, 0, f'port_ptp_shell TSan compile failed:\n{comp.stdout}\n{comp.stderr}')
            res = run_cmd([*tsan_exec_prefix(), to_runner_path(exe_path)], capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, f'port_ptp_shell TSan run failed:\n{res.stdout}\n{res.stderr}')
            self.assertIn('TSAN_PORT_PTP_SHELL_OK', res.stdout)


if __name__ == '__main__':
    unittest.main()
