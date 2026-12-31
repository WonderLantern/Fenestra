"""Instruction-quantum preemptive Unicorn ARM64 chaos & race convergence engine for Fenestra v3.

Drives the actual linked production AArch64 binaries (0x401fd000 Frozen Card Loader + BOOT.BIN +
P_<TAG6>.BIN + ABI-1 EL0 / ABI-2 Native Resident .wlm + FNOR .nor overlays) under adversarial
17..257-instruction quantum preemption across simulated 4-core SMP RTOS threads:
  - Hardware exclusive monitor clear (`clrex`, 0xD5033F5F) on every thread context switch
  - Full per-thread ARM64 GPR/SIMD/EL1/EL0/virtual-sysreg context save & restore
  - Real lower-EL AArch64 asynchronous IRQ delivery (`VBAR_EL1 + 0x480` -> `fx_port_private_irq`
    -> `FX_INTERRUPTED` -> `user_call.S` continuation resume) on EL0 quantum expiry
  - Hardware `DAIF.I` IRQ-masking enforcement + 4-core SMP recursive spinlocks + real blocking
    non-recursive ownership-tracking mutexes (`GUI_MUTEX`, `FONT_LOCK`, `GFX_LOCK`, `rtos.mutex.*`)
    with recursive-lock and cycle deadlock detection
  - Concurrent ABI-2 `FxFrameBroker` v2 publish/acquire/release/unsubscribe, `FxOwnerUi` V2 UI
    updates, `core.ui.document` atomic version commits, `camera.display.scene` global & per-page
    rendering (`fxi_native_display_draw`), `.nor` resource lookups, About Reader pagination,
    PTP `HELLO`/`SUBMIT`/`CONTROL`/`FETCH` roundtrips, Virtual NVM A/B writes/flushes, transient
    OOM & Card I/O fault spikes, and `SHUTDOWN -> mid-stop SHUTDOWN_CANCEL -> resume -> SHUTDOWN`
    thrashing.

Includes `--self-test` planted-race negative control proving the scheduler preempts mid-function
with `clrex` and deterministically catches non-atomic RMW and broken-lock multi-word races while
preserving exact atomic `ldaxr`/`stlxr` CAS invariants under real `stlxr` contention retries.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
import copy
import gc
import hashlib
import json
import os
from pathlib import Path
import pickle
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'host') not in sys.path:
    sys.path.insert(0, str(ROOT / 'host'))
if str(ROOT / 'emulation') not in sys.path:
    sys.path.insert(0, str(ROOT / 'emulation'))

import platform_profiles as pp
import run_binary_e2e as e2e
import verify_target_rom_contracts as rom_audit
from module_header import HEADER_FLAG_INIT_ARRAY
from nor_file import pack_nor
from pack_module import pack as pack_wlm, pack_nor_module

PAGE = e2e.PAGE
DDR_MIN = e2e.DDR_MIN
DDR_MAX = e2e.DDR_MAX
WORK_RAM_BASE = e2e.WORK_RAM_BASE
NVM_SCRATCH_BASE = e2e.NVM_SCRATCH_BASE
PAGE_ARRAY_BASE = e2e.PAGE_ARRAY_BASE
CONTROL_ADDR = e2e.CONTROL_ADDR
ARENA_ADDRESS = e2e.ARENA_ADDRESS
HALT_ADDR = e2e.HALT_ADDR
CNTFRQ_HZ = e2e.CNTFRQ_HZ

# Dedicated 2 MiB DDR chaos arena [0xA07800000, 0xA07A00000) disjoint from WORK_RAM, PTP_BUF & HEAP
CHAOS_RAM_BASE = 0xA07800000
CHAOS_RAM_SIZE = 0x00200000
CLREX_TRAMP_ADDR = CHAOS_RAM_BASE + 0x000000
EXT_DRAW_TRAMP_ADDR = CHAOS_RAM_BASE + 0x000100
CHAOS_SHM_VA = CHAOS_RAM_BASE + 0x001000       # Shared resident export & stats mailbox (4 KiB)
CHAOS_SCRATCH_VA = CHAOS_RAM_BASE + 0x002000   # Per-driver scratch buffers (64 KiB)
CHAOS_STACKS_BASE = CHAOS_RAM_BASE + 0x020000  # Up to 28 x 64 KiB isolated thread stacks
CHAOS_STACK_STRIDE = 0x010000

CHAOS_SHM_MAGIC = 0x46584348  # 'FXCH'
INF_TICKS = 1 << 62

CHAOS_RES_C_SOURCE = r'''
#include "fenestra_resident.h"
#include "fenestra_frame_broker.h"
#include "fenestra_ui_document.h"
#include "fenestra_scene.h"
#include "fenestra_memory.h"
#include <stdatomic.h>

#define CHAOS_SHM_VA UINT64_C(0xA07801000)
#define CHAOS_SHM_MAGIC UINT32_C(0x46584348)

typedef struct {
    uint32_t magic;
    _Atomic uint32_t ready;
    _Atomic uint32_t stop_workers;
    _Atomic uint32_t active_workers;
    uint64_t prod_fn;
    uint64_t cons0_fn;
    uint64_t cons1_fn;
    uint64_t broker_va;
    _Atomic uint32_t published_frames;
    _Atomic uint32_t acquired_latest;
    _Atomic uint32_t acquired_ordered;
    _Atomic uint32_t churn_cycles;
    _Atomic uint32_t ui_updates;
    _Atomic uint32_t doc_commits;
    _Atomic uint32_t scene_submits;
    _Atomic uint32_t corruption_errors;
    _Atomic uint32_t stale_release_errors;
    _Atomic uint32_t order_errors;
    _Atomic uint32_t quiesce_ok;
    _Atomic uint32_t notify_calls;
} ChaosResMailbox;

static volatile uint32_t g_ctor_cookie = 0u;
static FxNativeBootstrap g_boot;
static _Alignas(64) FxFrameBroker g_broker;
static _Alignas(64) uint64_t g_frame_bufs[4][8];
static FxSceneCommand g_scene_cmds[3];
static int32_t (*g_delay_fn)(uint32_t) = 0;
static uint64_t g_doc_handle = 0u;
static uint64_t g_scene_handle = 0u;
static uint32_t g_global_scene_cap = 0u;

__attribute__((constructor)) static void init_chaos_cookie(void) {
    g_ctor_cookie = 0xC7A05001u;
}

static void copy_str(char *dst, uint32_t cap, const char *src) {
    uint32_t i = 0u;
    if (!cap) return;
    while (i + 1u < cap && src[i]) {
        dst[i] = src[i];
        ++i;
    }
    dst[i] = 0;
}

static FxResult send_req(uint32_t op, uint64_t a0, uint64_t a1, uint64_t a2, uint64_t a3,
                         const void *data, uint32_t bytes, FxServiceReply *rep) {
    FxServiceRequest req;
    memset(&req, 0, sizeof(req));
    req.sequence = 1u;
    req.operation = op;
    req.bytes = bytes;
    req.arg[0] = a0;
    req.arg[1] = a1;
    req.arg[2] = a2;
    req.arg[3] = a3;
    if (bytes && data) memcpy(req.data, data, bytes);
    memset(rep, 0, sizeof(*rep));
    for (uint32_t spin = 0u; spin < 8u; ++spin) {
        FxResult r = g_boot.request(g_boot.context, &req, rep);
        if (r != FX_BUSY) return r;
        __asm__ volatile("yield" ::: "memory");
    }
    return FX_BUSY;
}

static FxResult open_device(const char *name, uint32_t ver, uint64_t *out_handle) {
    char buf[64];
    FxServiceReply rep;
    memset(buf, 0, sizeof(buf));
    copy_str(buf, sizeof(buf), name);
    FxResult r = send_req(FX_S_PLATFORM, FX_BIND_OPEN, ver, 0u, 0u, buf, sizeof(buf), &rep);
    if (r == FX_OK && rep.result == FX_OK) {
        *out_handle = rep.value[0];
        return FX_OK;
    }
    return r != FX_OK ? r : (FxResult)rep.result;
}

static void publish_v2_ui_step(ChaosResMailbox *mb, uint32_t step) {
    FxUiControl ctrl;
    FxServiceReply rep;
    memset(&ctrl, 0, sizeof(ctrl));
    ctrl.abi = FX_UI_CONTROL_ABI;
    ctrl.bytes = sizeof(ctrl);
    ctrl.id = 101u;
    ctrl.parent = 100u;
    ctrl.kind = FX_UI_SWITCH;
    ctrl.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
    ctrl.value = step & 1u;
    copy_str(ctrl.label, sizeof(ctrl.label), "Broker Stream Gate");
    copy_str(ctrl.text, sizeof(ctrl.text), (step & 1u) ? "Active" : "Standby");
    if (send_req(FX_S_UI, FX_UI_PUT, 0u, 0u, 0u, &ctrl, sizeof(ctrl), &rep) == FX_OK &&
        rep.result == FX_OK) {
        atomic_fetch_add_explicit(&mb->ui_updates, 1u, memory_order_relaxed);
    }
}

static void commit_v2_doc_step(ChaosResMailbox *mb, uint32_t step) {
    if (!g_doc_handle) return;
    FxUiDocumentRequest dreq;
    FxServiceReply rep;
    memset(&dreq, 0, sizeof(dreq));
    dreq.control = 103u;
    dreq.bytes = 24u;
    if (send_req(FX_S_PLATFORM, FX_BIND_CALL, g_doc_handle, FX_DOCUMENT_BEGIN, 0u,
                 &dreq, sizeof(dreq), &rep) != FX_OK || rep.result != FX_OK)
        return;
    uint64_t tok = rep.value[0];
    uint8_t payload[sizeof(FxUiDocumentRequest) + 24u];
    FxUiDocumentRequest wreq;
    memset(&wreq, 0, sizeof(wreq));
    wreq.control = 103u;
    wreq.offset = 0u;
    wreq.bytes = 24u;
    wreq.token = tok;
    memcpy(payload, &wreq, sizeof(wreq));
    static const char prefix[20] = "ChaosDoc Revision #";
    memcpy(payload + sizeof(wreq), prefix, 19u);
    payload[sizeof(wreq) + 19u] = (uint8_t)('0' + ((step / 100u) % 10u));
    payload[sizeof(wreq) + 20u] = (uint8_t)('0' + ((step / 10u) % 10u));
    payload[sizeof(wreq) + 21u] = (uint8_t)('0' + (step % 10u));
    payload[sizeof(wreq) + 22u] = '!';
    payload[sizeof(wreq) + 23u] = '\n';
    if (send_req(FX_S_PLATFORM, FX_BIND_CALL, g_doc_handle, FX_DOCUMENT_WRITE, 0u,
                 payload, sizeof(payload), &rep) != FX_OK || rep.result != FX_OK) {
        memset(&dreq, 0, sizeof(dreq));
        dreq.control = 103u;
        dreq.token = tok;
        (void)send_req(FX_S_PLATFORM, FX_BIND_CALL, g_doc_handle, FX_DOCUMENT_ABORT, 0u,
                       &dreq, sizeof(dreq), &rep);
        return;
    }
    memset(&dreq, 0, sizeof(dreq));
    dreq.control = 103u;
    dreq.token = tok;
    if (send_req(FX_S_PLATFORM, FX_BIND_CALL, g_doc_handle, FX_DOCUMENT_COMMIT, 0u,
                 &dreq, sizeof(dreq), &rep) == FX_OK && rep.result == FX_OK) {
        atomic_fetch_add_explicit(&mb->doc_commits, 1u, memory_order_relaxed);
    }
}

static void submit_scene_step(ChaosResMailbox *mb, uint32_t step) {
    if (!g_scene_handle) return;
    if (step & 1u)
        g_scene_cmds[0] = (FxSceneCommand){FX_SCENE_CLEAR, 0u, 0u, 0u, FX_SCENE_CLEAR_TRANSPARENT, 0u};
    else
        g_scene_cmds[0] = (FxSceneCommand){FX_SCENE_CLEAR, 0u, 0u, 0u, 0u, 0x001020u};
    g_scene_cmds[1] = (FxSceneCommand){FX_SCENE_RECT, (uint16_t)(8u + (step & 15u)), 12u, 120u, 36u, 0x20A0FFu};
    g_scene_cmds[2] = (FxSceneCommand){FX_SCENE_GLYPH, 16u, 20u, (uint16_t)('A' + (step % 26u)), 2u, 0xFFFFFFu};
    uint32_t target_page = (g_global_scene_cap && (step & 1u)) ? FX_SCENE_GLOBAL_PAGE : 100u;
    FxSceneSubmission sub = {FX_SCENE_ABI, sizeof(sub), target_page, 320u, 180u, 3u, (uintptr_t)g_scene_cmds};
    FxServiceReply rep;
    if (send_req(FX_S_PLATFORM, FX_BIND_CALL, g_scene_handle, FX_SCENE_SUBMIT, 0u,
                 &sub, sizeof(sub), &rep) == FX_OK && rep.result == FX_OK) {
        atomic_fetch_add_explicit(&mb->scene_submits, 1u, memory_order_relaxed);
        if ((step & 3u) == 3u) {
            (void)send_req(FX_S_PLATFORM, FX_BIND_CALL, g_scene_handle, FX_SCENE_SET_ZORDER,
                           64u + (step & 31u), 0, 0u, &rep);
        }
    }
}

static void chaos_res_producer_loop(void *arg) {
    ChaosResMailbox *mb = (ChaosResMailbox *)(uintptr_t)arg;
    atomic_fetch_add_explicit(&mb->active_workers, 1u, memory_order_acq_rel);
    uint32_t step = 0u;
    while (!atomic_load_explicit(&mb->stop_workers, memory_order_acquire)) {
        ++step;
        uint32_t buf_idx = step & 3u;
        /* Only stamp backing buffer when no consumer holds a lease on this slot, or
         * stamp immutable pattern keyed by buf_idx so zero-copy reads verify integrity. */
        uint64_t tag = UINT64_C(0xF00DCAFE00000000) | (uint64_t)buf_idx;
        FxFrameDescriptor desc;
        memset(&desc, 0, sizeof(desc));
        desc.address = (uint64_t)(uintptr_t)&g_frame_bufs[buf_idx][0];
        desc.timestamp = (uint64_t)step * 1000u;
        desc.user_tag = tag;
        desc.bytes = sizeof(g_frame_bufs[buf_idx]);
        desc.width = 64u;
        desc.height = 1u;
        desc.stride = 64u;
        desc.format = 1u;
        uint64_t out_seq = 0u;
        FxResult pr = fx_frame_broker_publish(&g_broker, &desc, &out_seq);
        if (pr == FX_OK) {
            if (out_seq == 0u)
                atomic_fetch_add_explicit(&mb->corruption_errors, 1u, memory_order_relaxed);
            atomic_fetch_add_explicit(&mb->published_frames, 1u, memory_order_relaxed);
        } else if (pr != FX_BUSY && pr != FX_STATE) {
            atomic_fetch_add_explicit(&mb->corruption_errors, 1u, memory_order_relaxed);
        }
        if ((step & 1u) == 0u) publish_v2_ui_step(mb, step >> 1u);
        if ((step % 3u) == 0u) commit_v2_doc_step(mb, step / 3u);
        if ((step % 2u) == 0u) submit_scene_step(mb, step >> 1u);
        if (g_delay_fn) (void)g_delay_fn(1u);
    }
    atomic_fetch_sub_explicit(&mb->active_workers, 1u, memory_order_acq_rel);
}

static void verify_leased_frame(ChaosResMailbox *mb, const FxFrameLease *lease) {
    const uint64_t *words = (const uint64_t *)(uintptr_t)lease->desc.address;
    if (!words || lease->desc.sequence == 0u || lease->lease_token == 0u) {
        atomic_fetch_add_explicit(&mb->corruption_errors, 1u, memory_order_relaxed);
        return;
    }
    uint64_t idx = lease->desc.user_tag & UINT64_C(0xFFFFFFFF);
    if (idx >= 4u || (lease->desc.user_tag >> 32u) != UINT32_C(0xF00DCAFE)) {
        atomic_fetch_add_explicit(&mb->corruption_errors, 1u, memory_order_relaxed);
        return;
    }
    for (uint32_t k = 0u; k < 8u; ++k) {
        uint64_t expected = (UINT64_C(0xA5A55A5A00000000) | (idx << 16u) | k);
        if (words[k] != expected) {
            atomic_fetch_add_explicit(&mb->corruption_errors, 1u, memory_order_relaxed);
            break;
        }
    }
}

static void chaos_res_consumer0_loop(void *arg) {
    ChaosResMailbox *mb = (ChaosResMailbox *)(uintptr_t)arg;
    atomic_fetch_add_explicit(&mb->active_workers, 1u, memory_order_acq_rel);
    while (!atomic_load_explicit(&mb->stop_workers, memory_order_acquire)) {
        FxFrameLease lease;
        FxResult ar = fx_frame_broker_acquire(&g_broker, 0u, &lease);
        if (ar == FX_OK) {
            verify_leased_frame(mb, &lease);
            FxFrameLease stale_copy = lease;
            FxResult rr = fx_frame_broker_release(&g_broker, &lease);
            if (rr != FX_OK)
                atomic_fetch_add_explicit(&mb->corruption_errors, 1u, memory_order_relaxed);
            /* Duplicate release of already-consumed lease MUST fail with FX_STALE! */
            if (fx_frame_broker_release(&g_broker, &stale_copy) != FX_STALE)
                atomic_fetch_add_explicit(&mb->stale_release_errors, 1u, memory_order_relaxed);
            atomic_fetch_add_explicit(&mb->acquired_latest, 1u, memory_order_relaxed);
        } else if (ar != FX_EMPTY && ar != FX_BUSY && ar != FX_STATE) {
            atomic_fetch_add_explicit(&mb->corruption_errors, 1u, memory_order_relaxed);
        }
        if (g_delay_fn) (void)g_delay_fn(1u);
    }
    atomic_fetch_sub_explicit(&mb->active_workers, 1u, memory_order_acq_rel);
}

static void chaos_res_consumer1_loop(void *arg) {
    ChaosResMailbox *mb = (ChaosResMailbox *)(uintptr_t)arg;
    atomic_fetch_add_explicit(&mb->active_workers, 1u, memory_order_acq_rel);
    uint64_t last_seq = 0u;
    uint32_t iter = 0u;
    while (!atomic_load_explicit(&mb->stop_workers, memory_order_acquire)) {
        ++iter;
        FxFrameLease lease;
        FxResult ar = fx_frame_broker_acquire(&g_broker, 1u, &lease);
        if (ar == FX_OK) {
            if (lease.desc.sequence <= last_seq)
                atomic_fetch_add_explicit(&mb->order_errors, 1u, memory_order_relaxed);
            last_seq = lease.desc.sequence;
            verify_leased_frame(mb, &lease);
            if (fx_frame_broker_release(&g_broker, &lease) != FX_OK)
                atomic_fetch_add_explicit(&mb->corruption_errors, 1u, memory_order_relaxed);
            atomic_fetch_add_explicit(&mb->acquired_ordered, 1u, memory_order_relaxed);
        }
        if ((iter % 3u) == 0u) {
            if (fx_frame_broker_subscribe(&g_broker, 2u, FX_FRAME_POLICY_LATEST) == FX_OK) {
                FxFrameLease l2;
                if (fx_frame_broker_acquire(&g_broker, 2u, &l2) == FX_OK) {
                    verify_leased_frame(mb, &l2);
                    (void)fx_frame_broker_release(&g_broker, &l2);
                }
                if (fx_frame_broker_unsubscribe(&g_broker, 2u) == FX_OK)
                    atomic_fetch_add_explicit(&mb->churn_cycles, 1u, memory_order_relaxed);
            }
        }
        if (g_delay_fn) (void)g_delay_fn(1u);
    }
    atomic_fetch_sub_explicit(&mb->active_workers, 1u, memory_order_acq_rel);
}

static FxResult on_chaos_notify(void *ctx, uint32_t ev) {
    (void)ev;
    ChaosResMailbox *mb = (ChaosResMailbox *)ctx;
    uint32_t n = atomic_fetch_add_explicit(&mb->notify_calls, 1u, memory_order_acq_rel) + 1u;
    atomic_store_explicit(&mb->stop_workers, 1u, memory_order_release);
    /* Always return FX_BUSY on first notify poll or while worker threads drain
     * so SHUTDOWN vs mid-stop SHUTDOWN_CANCEL races against an active STOPPING resident! */
    if (n == 1u || atomic_load_explicit(&mb->active_workers, memory_order_acquire) != 0u)
        return FX_BUSY;
    fx_frame_broker_close(&g_broker);
    if (!fx_frame_broker_quiesced(&g_broker))
        return FX_BUSY;
    if (g_scene_handle) {
        FxServiceReply rep;
        (void)send_req(FX_S_PLATFORM, FX_BIND_CALL, g_scene_handle, FX_SCENE_HIDE, 0u, 0, 0u, &rep);
        (void)send_req(FX_S_PLATFORM, FX_BIND_CLOSE, g_scene_handle, 0u, 0u, 0, 0u, &rep);
        g_scene_handle = 0u;
    }
    if (g_doc_handle) {
        FxServiceReply rep;
        (void)send_req(FX_S_PLATFORM, FX_BIND_CLOSE, g_doc_handle, 0u, 0u, 0, 0u, &rep);
        g_doc_handle = 0u;
    }
    atomic_store_explicit(&mb->quiesce_ok, 1u, memory_order_release);
    return FX_OK;
}

int fenestra_native_entry(const FxNativeBootstrap *b, FxNativeExports *out) {
    if (!b || !out || out->bytes < FX_NATIVE_EXPORTS_V1_BYTES) return -1;
    if (g_ctor_cookie != 0xC7A05001u) return -2;
    g_boot = *b;
    for (uint32_t idx = 0u; idx < 4u; ++idx)
        for (uint32_t k = 0u; k < 8u; ++k)
            g_frame_bufs[idx][k] = UINT64_C(0xA5A55A5A00000000) | ((uint64_t)idx << 16u) | k;

    FxBindingInfo delay_info;
    if (b->resolve(b->context, "rtos.task.delay", 1u, &delay_info) == FX_OK && delay_info.available)
        g_delay_fn = (int32_t (*)(uint32_t))(uintptr_t)delay_info.address;

    if (fx_frame_broker_init(&g_broker, 4u, UINT64_C(0x4658425200000001)) != FX_OK) return -3;
    if (fx_frame_broker_subscribe(&g_broker, 0u, FX_FRAME_POLICY_LATEST) != FX_OK) return -4;
    if (fx_frame_broker_subscribe(&g_broker, 1u, FX_FRAME_POLICY_ORDERED) != FX_OK) return -5;

    /* Publish V2 root UI page (100) + switch (101) + action (102) + document (103) */
    FxUiControl root;
    FxServiceReply rep;
    memset(&root, 0, sizeof(root));
    root.abi = FX_UI_CONTROL_ABI;
    root.bytes = sizeof(root);
    root.id = 100u;
    root.parent = 0u;
    root.kind = FX_UI_PAGE;
    root.flags = FX_UI_ROOT | FX_UI_VISIBLE | FX_UI_ENABLED;
    copy_str(root.label, sizeof(root.label), "Chaos V2 Resident");
    if (send_req(FX_S_UI, FX_UI_PUT, 0u, 0u, 0u, &root, sizeof(root), &rep) != FX_OK || rep.result != FX_OK)
        return -6;

    FxUiControl act;
    memset(&act, 0, sizeof(act));
    act.abi = FX_UI_CONTROL_ABI;
    act.bytes = sizeof(act);
    act.id = 102u;
    act.parent = 100u;
    act.kind = FX_UI_ACTION;
    act.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
    copy_str(act.label, sizeof(act.label), "Pulse Telemetry");
    (void)send_req(FX_S_UI, FX_UI_PUT, 0u, 0u, 0u, &act, sizeof(act), &rep);

    FxUiControl doc_ctrl;
    memset(&doc_ctrl, 0, sizeof(doc_ctrl));
    doc_ctrl.abi = FX_UI_CONTROL_ABI;
    doc_ctrl.bytes = sizeof(doc_ctrl);
    doc_ctrl.id = 103u;
    doc_ctrl.parent = 100u;
    doc_ctrl.kind = FX_UI_DOCUMENT;
    doc_ctrl.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
    copy_str(doc_ctrl.label, sizeof(doc_ctrl.label), "Live Chaos Log");
    (void)send_req(FX_S_UI, FX_UI_PUT, 0u, 0u, 0u, &doc_ctrl, sizeof(doc_ctrl), &rep);

    (void)open_device("core.ui.document", 1u, &g_doc_handle);
    if (open_device("camera.display.scene", 1u, &g_scene_handle) == FX_OK && g_scene_handle) {
        if (send_req(FX_S_PLATFORM, FX_BIND_CALL, g_scene_handle, FX_SCENE_QUERY, 0u, 0, 0u, &rep) == FX_OK &&
            rep.result == FX_OK && rep.bytes >= sizeof(FxSceneInfo)) {
            FxSceneInfo sinfo;
            memcpy(&sinfo, rep.data, sizeof(sinfo));
            g_global_scene_cap = (sinfo.capabilities & FX_SCENE_CAP_GLOBAL) ? 1u : 0u;
        }
    }

    ChaosResMailbox *mb = (ChaosResMailbox *)(uintptr_t)CHAOS_SHM_VA;
    memset(mb, 0, sizeof(*mb));
    mb->magic = CHAOS_SHM_MAGIC;
    mb->prod_fn = (uint64_t)(uintptr_t)chaos_res_producer_loop;
    mb->cons0_fn = (uint64_t)(uintptr_t)chaos_res_consumer0_loop;
    mb->cons1_fn = (uint64_t)(uintptr_t)chaos_res_consumer1_loop;
    mb->broker_va = (uint64_t)(uintptr_t)&g_broker;
    commit_v2_doc_step(mb, 1u);
    publish_v2_ui_step(mb, 1u);
    atomic_store_explicit(&mb->ready, 1u, memory_order_release);

    out->abi = FX_RESIDENT_ABI;
    out->bytes = FX_NATIVE_EXPORTS_V1_BYTES;
    out->purpose = FX_MODULE_SERVICE;
    out->flags = 0u;
    out->context = mb;
    out->notify = on_chaos_notify;
    return 0;
}
'''

CHAOS_EL0_C_SOURCE = r'''
#include "fenestra_services.h"
#include "fenestra_platform.h"

static uint32_t g_seq = 0u;
static uint64_t g_accum_canary = UINT64_C(0x123456789ABCDEF0);

/* Multi-register arithmetic loop (~240 instructions) so 17..257-instruction quanta and
 * asynchronous VBAR_EL1+0x480 fx_port_private_irq preemptions interrupt EL0 mid-loop
 * and prove all GPRs + NZCV flags restore identically via user_call.S continuation! */
static uint64_t compute_el0_canary(uint64_t seed) {
    uint64_t a = seed ^ UINT64_C(0x9E3779B97F4A7C15);
    uint64_t b = seed + UINT64_C(0xBF58476D1CE4E5B9);
    uint64_t c = seed ^ UINT64_C(0x94D049BB133111EB);
    uint64_t d = ~seed;
    for (uint32_t i = 0u; i < 48u; ++i) {
        a = (a + b + i) ^ (c >> 7u);
        b = (b ^ c) + (d << 3u) + 0x55u;
        c = (c + d) ^ (a << 5u);
        d = (d ^ a) + (b >> 11u) + i;
    }
    return a ^ b ^ c ^ d;
}

static uint64_t reference_el0_canary(uint64_t seed) {
    volatile uint64_t s = seed;
    uint64_t a = s ^ UINT64_C(0x9E3779B97F4A7C15);
    uint64_t b = s + UINT64_C(0xBF58476D1CE4E5B9);
    uint64_t c = s ^ UINT64_C(0x94D049BB133111EB);
    uint64_t d = ~s;
    for (uint32_t i = 0u; i < 48u; ++i) {
        a = (a + b + i) ^ (c >> 7u);
        b = (b ^ c) + (d << 3u) + 0x55u;
        c = (c + d) ^ (a << 5u);
        d = (d ^ a) + (b >> 11u) + i;
    }
    return a ^ b ^ c ^ d;
}

int fenestra_module_entry(const FxServiceModule *api) {
    if (!api || !api->exchange) return -1;
    uint64_t probe = compute_el0_canary(g_accum_canary ^ (uint64_t)g_seq);
    uint64_t expect = reference_el0_canary(g_accum_canary ^ (uint64_t)g_seq);
    if (probe != expect) return -77; /* Caught GPR/NZCV corruption across EL0 preemption! */
    g_accum_canary = probe;

    FxServiceExchange *ex = api->exchange;
    ++g_seq;
    for (uint32_t i = 0u; i < sizeof(ex->request); ++i)
        ((uint8_t *)&ex->request)[i] = 0u;
    ex->request.sequence = g_seq;
    ex->request.generation = api->generation;

    if (api->event == FX_EVENT_STOP) {
        ex->request.operation = FX_S_LIFECYCLE;
        ex->request.arg[0] = FX_LIFE_FINISH;
        return 0;
    }
    if (g_seq == 1u) {
        ex->request.operation = FX_S_LIFECYCLE;
        ex->request.arg[0] = FX_LIFE_CONFIGURE;
        ex->request.arg[1] = FX_MODULE_SERVICE;
        return 0;
    }
    if (g_seq == 2u) {
        FxUiControl root;
        for (uint32_t i = 0u; i < sizeof(root); ++i) ((uint8_t *)&root)[i] = 0u;
        root.abi = FX_UI_CONTROL_ABI;
        root.bytes = sizeof(root);
        root.id = 200u;
        root.kind = FX_UI_PAGE;
        root.flags = FX_UI_ROOT | FX_UI_VISIBLE | FX_UI_ENABLED;
        const char *title = "EL0 Preempt Service";
        for (uint32_t i = 0u; title[i]; ++i) root.label[i] = title[i];
        ex->request.operation = FX_S_UI;
        ex->request.arg[0] = FX_UI_PUT;
        ex->request.bytes = sizeof(root);
        for (uint32_t i = 0u; i < sizeof(root); ++i)
            ex->request.data[i] = ((const uint8_t *)&root)[i];
        return 0;
    }
    if ((g_seq & 1u) == 1u) {
        FxUiControl row;
        for (uint32_t i = 0u; i < sizeof(row); ++i) ((uint8_t *)&row)[i] = 0u;
        row.abi = FX_UI_CONTROL_ABI;
        row.bytes = sizeof(row);
        row.id = 201u;
        row.parent = 200u;
        row.kind = FX_UI_ACTION;
        row.flags = FX_UI_VISIBLE | FX_UI_ENABLED;
        const char *lbl = "EL0 Canary Tick";
        for (uint32_t i = 0u; lbl[i]; ++i) row.label[i] = lbl[i];
        row.text[0] = '#';
        row.text[1] = (char)('0' + ((g_seq / 10u) % 10u));
        row.text[2] = (char)('0' + (g_seq % 10u));
        ex->request.operation = FX_S_UI;
        ex->request.arg[0] = FX_UI_PUT;
        ex->request.bytes = sizeof(row);
        for (uint32_t i = 0u; i < sizeof(row); ++i)
            ex->request.data[i] = ((const uint8_t *)&row)[i];
        return 0;
    }
    ex->request.operation = FX_S_UI;
    ex->request.arg[0] = FX_UI_STATUS;
    return 0;
}
'''


def build_chaos_wlm_packages(target: str, work_dir: Path, nor_patch_offset: int, orig_nor_bytes: bytes) -> dict:
    """Compile real AArch64 ABI-2 Chaos Resident (with FxFrameBroker/V2 UI/Doc/Scene) + ABI-1 EL0 + .nor."""
    cc = shutil.which('clang')
    ld = shutil.which('ld.lld')
    if not cc or not ld:
        raise RuntimeError('clang and ld.lld are required')
    prof = pp.PROFILES[target]
    target_mod_id = bytes.fromhex(prof['module_identity'])
    target_app_sha = bytes.fromhex(prof['sha256'])
    wdir = work_dir / f'chaos_wlms_{target}'
    wdir.mkdir(parents=True, exist_ok=True)
    e2e_fix = ROOT / 'tests/fixtures/e2e_v3'

    common_cflags = [
        cc, '--target=aarch64-none-elf', '-std=c11', '-O1', '-fpie',
        '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only', '-mstrict-align',
        '-fno-stack-protector', '-fno-unwind-tables', '-fno-asynchronous-unwind-tables',
        '-DFX_FREESTANDING=1', '-I', str(ROOT / 'include'),
    ]

    # 1. ABI-2 Chaos Resident linked with real src/frame_broker.c + src/memory.c
    res_c = wdir / 'chaos_res.c'
    res_c.write_text(CHAOS_RES_C_SOURCE, encoding='ascii')
    res_o = wdir / 'chaos_res.o'
    fb_o = wdir / 'frame_broker.o'
    mem_o = wdir / 'memory.o'
    res_elf = wdir / 'chaos_res.elf'
    subprocess.run([*common_cflags, '-c', str(res_c), '-o', str(res_o)], check=True, timeout=60)
    subprocess.run([*common_cflags, '-c', str(ROOT / 'src/frame_broker.c'), '-o', str(fb_o)], check=True, timeout=60)
    subprocess.run([*common_cflags, '-c', str(ROOT / 'src/memory.c'), '-o', str(mem_o)], check=True, timeout=60)
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-Bsymbolic', '-z', 'max-page-size=4096',
        '-T', str(e2e_fix / 'res.ld'), str(res_o), str(fb_o), str(mem_o), '-o', str(res_elf),
    ], check=True, timeout=60)
    chaos_res_wlm = pack_wlm(
        res_elf.read_bytes(), target_mod_id,
        e2e.FX_SDK_QUERY | e2e.FX_SDK_MENU | e2e.FX_SDK_BINDING | e2e.FX_SDK_NATIVE,
        entry_abi=2, header_flags=HEADER_FLAG_INIT_ARRAY,
    )

    # 2. ABI-1 EL0 Chaos Service with multi-register canary + V2 UI updates
    el0_c = wdir / 'chaos_el0.c'
    el0_c.write_text(CHAOS_EL0_C_SOURCE, encoding='ascii')
    el0_o = wdir / 'chaos_el0.o'
    el0_elf = wdir / 'chaos_el0.elf'
    subprocess.run([*common_cflags, '-c', str(el0_c), '-o', str(el0_o)], check=True, timeout=60)
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-Bsymbolic', '-z', 'max-page-size=4096',
        '-T', str(e2e_fix / 'el0.ld'), str(el0_o), '-o', str(el0_elf),
    ], check=True, timeout=60)
    chaos_el0_wlm = pack_wlm(
        el0_elf.read_bytes(), target_mod_id,
        e2e.FX_SDK_QUERY | e2e.FX_SDK_MENU,
        entry_abi=1,
    )

    # 3. Faulting EL0 module (unauthorized SVC #0xDEAD)
    bad_o, bad_elf = wdir / 'el0_bad.o', wdir / 'el0_bad.elf'
    subprocess.run([cc, '--target=aarch64-none-elf', '-c', str(e2e_fix / 'el0_bad.S'), '-o', str(bad_o)],
                   check=True, timeout=60)
    subprocess.run([
        ld, '-m', 'aarch64elf', '-pie', '-z', 'max-page-size=4096',
        '-T', str(e2e_fix / 'el0.ld'), str(bad_o), '-o', str(bad_elf),
    ], check=True, timeout=60)
    el0_bad_wlm = pack_wlm(bad_elf.read_bytes(), target_mod_id, e2e.FX_SDK_QUERY, entry_abi=1)

    # 4. External FNOR .nor resource patch + pure NOR-patch .wlm
    nor_replacement = b'FENESTRA_NOR_OK!'
    patch_nor = pack_nor(target_app_sha, [(nor_patch_offset, nor_replacement, orig_nor_bytes)])
    nor_mod_wlm = pack_nor_module(
        target_mod_id, [{'path': 'PATCH.NOR', 'sha256': hashlib.sha256(patch_nor).digest()}],
        capabilities=e2e.FX_SDK_QUERY | e2e.FX_SDK_BINDING | e2e.FX_SDK_NATIVE,
    )

    return {
        'chaos_res.wlm': chaos_res_wlm,
        'chaos_el0.wlm': chaos_el0_wlm,
        'el0_bad.wlm': el0_bad_wlm,
        'nor_mod.wlm': nor_mod_wlm,
        'PATCH.NOR': patch_nor,
        'nor_replacement': nor_replacement,
    }


class DeadlockError(RuntimeError):
    """Raised when ownership-tracking mutexes or wait graphs detect a recursive or cyclic deadlock."""


class PreemptiveChaosUnicornVM(e2e.FullBinaryUnicornVM):
    """Instruction-quantum preemptive 4-core SMP ARM64 Unicorn VM with CLREX & EL0 IRQ delivery."""

    def __init__(self, artifacts: dict, *, seed: int = 0, quanta_range: tuple[int, int] = (17, 257)) -> None:
        self.rng = random.Random(seed)
        self.seed = seed
        self.quanta_min, self.quanta_max = quanta_range

        # Preemptive scheduler & synchronization tracking (initialized before super().__init__)
        self.threads: list[dict] = []
        self._cur_thread: dict | None = None
        self._mutex_owners: dict[tuple[str, int], int] = {}
        self._mutex_waiters: dict[tuple[str, int], list[int]] = {}
        self._spin_owners: dict[int, int] = {}
        self._event_bits: dict[int, int] = {}
        self._next_rtos_mutex_id = 16
        self._block_current_at_trap = False
        self._force_reschedule = False

        # Chaos fault injection controls (armed only during active post-boot chaos windows)
        self.chaos_faults_armed = False
        self.oom_prob = 0.0
        self.card_io_err_prob = 0.0
        self.injected_oom_count = 0
        self.injected_card_io_errors = 0
        self.pool1_live_allocs: dict[int, int] = {}

        # Preemption & hardware verification counters
        self.total_quanta_executed = 0
        self.total_instructions_approx = 0
        self.total_context_switches = 0
        self.total_clrex_executed = 0
        self.total_el0_irq_preemptions = 0
        self.mutex_contentions = 0
        self.spinlock_contentions = 0
        self.attached_scene_objects: set[int] = set()
        self._surface_children: dict[int, list[int]] = {}

        super().__init__(artifacts, solid_xip=False)
        self._virt_sysregs['spsr'] = 0
        self._init_chaos_arena_and_display_profile()
        self._upgrade_traps_for_preemption()

        # Build full per-thread scalar register save list (all -mgeneral-regs-only GPRs + PSTATE + EL1/EL0 sysregs)
        a64 = self._a64
        reg_ids = [
            *(getattr(a64, f'UC_ARM64_REG_X{i}') for i in range(29)),
            a64.UC_ARM64_REG_FP, a64.UC_ARM64_REG_LR, a64.UC_ARM64_REG_SP,
            a64.UC_ARM64_REG_PC, a64.UC_ARM64_REG_PSTATE,
            a64.UC_ARM64_REG_SP_EL0, a64.UC_ARM64_REG_TPIDRRO_EL0,
            a64.UC_ARM64_REG_ELR_EL1, a64.UC_ARM64_REG_ESR_EL1,
            a64.UC_ARM64_REG_FAR_EL1, a64.UC_ARM64_REG_PAR_EL1,
            a64.UC_ARM64_REG_TTBR0_EL1, a64.UC_ARM64_REG_TTBR1_EL1,
            a64.UC_ARM64_REG_VBAR_EL1, a64.UC_ARM64_REG_CPACR_EL1,
            a64.UC_ARM64_REG_MAIR_EL1,
        ]
        for opt_name in ('UC_ARM64_REG_TPIDR_EL0', 'UC_ARM64_REG_TPIDR_EL1'):
            rid = getattr(a64, opt_name, None)
            if rid is not None:
                reg_ids.append(rid)
        self._full_reg_ids = tuple(reg_ids)

    def _instrument_code_span(self, base_va: int, code_bytes: bytes, *, trap_eret: bool = False) -> bytes:
        """Virtualize MRS/MSR SPSR_EL1 per-thread before delegating to base code instrumentation."""
        uc_mod = self._uc_mod
        a64 = self._a64
        patched = bytearray(code_bytes)
        for off in range(0, len(patched) - 3, 4):
            pc = base_va + off
            pg = pc & ~0xFFF
            if pg in self._at_hooked_pages:
                continue
            w = struct.unpack_from('<I', patched, off)[0]
            if (w & 0xFFFFFFE0) == 0xD5384000:  # mrs Xt, spsr_el1
                rt = w & 0x1F
                struct.pack_into('<I', patched, off, 0xD503201F)
                if rt < 31:
                    rid = getattr(a64, f'UC_ARM64_REG_X{rt}')

                    def _on_mrs_spsr(u, address, size, ud, _r=rid):
                        u.reg_write(_r, self._virt_sysregs.get('spsr', 0))

                    self.uc.hook_add(uc_mod.UC_HOOK_CODE, _on_mrs_spsr, begin=pc, end=pc)
            elif (w & 0xFFFFFFE0) == 0xD5184000:  # msr spsr_el1, Xt
                rt = w & 0x1F
                struct.pack_into('<I', patched, off, 0xD503201F)
                rid = getattr(a64, f'UC_ARM64_REG_X{rt}') if rt < 31 else None

                def _on_msr_spsr(u, address, size, ud, _r=rid):
                    self._virt_sysregs['spsr'] = u.reg_read(_r) if _r is not None else 0

                self.uc.hook_add(uc_mod.UC_HOOK_CODE, _on_msr_spsr, begin=pc, end=pc)
        return super()._instrument_code_span(base_va, bytes(patched), trap_eret=trap_eret)

    def _init_chaos_arena_and_display_profile(self) -> None:
        uc_mod = self._uc_mod
        self._map_mmu(CHAOS_RAM_BASE, CHAOS_RAM_SIZE, CHAOS_RAM_BASE, uc_mod.UC_PROT_ALL)
        # Write 1-instruction CLREX (0xD5033F5F) + NOP at CLREX_TRAMP_ADDR
        self._w32(CLREX_TRAMP_ADDR, 0xD5033F5F)
        self._w32(CLREX_TRAMP_ADDR + 4, 0xD503201F)
        # Write 6-instruction gui_extended_draw_body -> fxi_native_display_draw(x17, 0) thunk
        self.uc.mem_write(EXT_DRAW_TRAMP_ADDR, struct.pack(
            '<6I',
            0xA9BF7BFD,  # stp x29, x30, [sp, #-16]!
            0xAA1103E0,  # mov x0, x17
            0xD2800001,  # mov x1, #0
            0xD63F0200,  # blr x16
            0xA8C17BFD,  # ldp x29, x30, [sp], #16
            0xD65F03C0,  # ret
        ))

        # Dedicated DDR surfaces for per-page and global shooting-view scene rendering
        self.page_scene_surface_va = CHAOS_SCRATCH_VA + 0x4000
        self.global_scene_surface_va = CHAOS_SCRATCH_VA + 0x4800
        self.shooting_view_obj_va = CHAOS_SCRATCH_VA + 0x5000

        # Inspect FxNativeDisplayProfile directly from P_<TAG6>.BIN (after 144B FNP1 file header!)
        self._disp_prof: dict[str, int] = {}
        ptbl = self.artifacts.get('port_table', {})
        if 'fx_native_display_profile' in ptbl:
            off, sz, _ = ptbl['fx_native_display_profile']
            file_off = off
            fields = (
                'compound_draw', 'current_view_pointer', 'ram_begin', 'ram_end',
                'native_menu_progress', 'gui_base_initialize', 'gui_bind_target',
                'gui_draw_body', 'gui_extended_draw_body', 'gui_get_visible',
                'gui_mark_object_dirty', 'gui_mutex', 'gui_object_insert',
                'gui_object_remove', 'gui_set_visible', 'gui_target_dimensions',
                'native_constant_paint_rectangle', 'native_current_page',
                'native_global_surface', 'global_surface_index', 'shooting_view_id',
                'native_global_target', 'gui_surface_initialize',
                'native_graphics_current_device', 'native_graphics_target_enabled',
                'native_graphics_target_enable', 'native_graphics_acquire',
                'native_graphics_backing_rectangle', 'native_graphics_release',
                'native_list_begin', 'native_list_count', 'native_list_next',
                'native_menu_compositor_submit', 'native_menu_find_row_by_id',
                'native_mutex_acquire', 'native_mutex_release', 'native_object_dispatch',
                'native_rgba_float_conversion', 'native_transparent_clear_rectangle',
                'native_view_id', 'native_view_state', 'row_draw', 'row_children_offset',
                'second_compound_draw', 'vgAppendPathData', 'vgClear', 'vgClearPath',
                'vgCreatePaint', 'vgCreatePath', 'vgDestroyPaint', 'vgDestroyPath',
                'vgDrawPath', 'vgGetError', 'vgGetPaint', 'vgGetfv', 'vgGeti',
                'vgSetPaint', 'vgSetParameterfv', 'vgSetParameteri', 'vgSetfv', 'vgSeti',
                'vgCreateImage', 'vgDestroyImage', 'vgImageSubData', 'vgDrawImage',
                'vgLoadMatrix', 'vgGetMatrix', 'vgGetPixels', 'vgSetPixels', 'draw_utf8_text',
            )
            n_words = min(len(fields), sz // 8)
            if file_off + n_words * 8 <= len(self.artifacts['port_bin']):
                vals = struct.unpack_from(f'<{n_words}Q', self.artifacts['port_bin'], file_off)
                self._disp_prof = dict(zip(fields[:n_words], vals))

        cvp = self._disp_prof.get('current_view_pointer', 0)
        if cvp:
            self._map_mmu(cvp & ~0xFFF, PAGE, cvp & ~0xFFF, uc_mod.UC_PROT_ALL)
            self._w64(cvp, self.shooting_view_obj_va)
            # Pre-initialize global foreground surface matching attach_resolve_surface checks
            ext_draw = self._disp_prof.get('gui_extended_draw_body', 0)
            self._w64(self.global_scene_surface_va + 0xB0, ext_draw)
            self._w32(self.global_scene_surface_va + 0x108, 1)  # device = 1
            self._w32(self.global_scene_surface_va + 0x10C, 1)  # layer = 1
            self._w32(self.global_scene_surface_va + 0x110, 7)  # target = 7

    def _acquire_blocking_mutex(self, key: tuple[str, int], *, allow_recursive: bool = False) -> bool:
        """Acquire ownership-tracking mutex; returns False and blocks current thread on contention."""
        if self._cur_thread is None:
            return True
        tid = self._cur_thread['tid']
        owner = self._mutex_owners.get(key)
        if owner is None:
            self._mutex_owners[key] = tid
            return True
        if owner == tid:
            if allow_recursive:
                return True
            raise DeadlockError(
                f'{self.target} seed={self.seed}: recursive lock deadlock on {key} by thread '
                f'#{tid} ({self._cur_thread["name"]})'
            )
        # Check for 2+ hop wait-for cycle (A -> mutex -> B -> mutex2 -> A)
        cur_check = owner
        visited = {tid}
        while cur_check is not None:
            if cur_check in visited:
                raise DeadlockError(
                    f'{self.target} seed={self.seed}: lock-order inversion deadlock cycle '
                    f'involving {key} between tid={tid} and tid={owner}'
                )
            visited.add(cur_check)
            t_obj = self._thread_by_tid(cur_check)
            w_key = t_obj['waiting_mutex'] if t_obj is not None else None
            cur_check = self._mutex_owners.get(w_key) if w_key is not None else None

        self.mutex_contentions += 1
        self._cur_thread['waiting_mutex'] = key
        waiters = self._mutex_waiters.setdefault(key, [])
        if tid not in waiters:
            waiters.append(tid)
        self._block_current_at_trap = True
        return False

    def _release_blocking_mutex(self, key: tuple[str, int]) -> None:
        if self._cur_thread is None:
            self._mutex_owners.pop(key, None)
            return
        tid = self._cur_thread['tid']
        owner = self._mutex_owners.get(key)
        if owner == tid or owner is None:
            self._mutex_owners.pop(key, None)
            waiters = self._mutex_waiters.pop(key, [])
            for w_tid in waiters:
                wt = self._thread_by_tid(w_tid)
                if wt is not None and wt['waiting_mutex'] == key:
                    wt['waiting_mutex'] = None

    def _thread_by_tid(self, tid: int) -> dict | None:
        for t in self.threads:
            if t['tid'] == tid:
                return t
        return None

    def _upgrade_traps_for_preemption(self) -> None:
        """Upgrade cooperative traps to preemptive 4-core SMP spinlocks, blocking mutexes & events."""
        a64 = self._a64
        pt = self.port
        fns = self.prof['functions']
        ncpu = self.info['nor_cpu']
        route_sites = {r['site'] for r in self.info['routes']}

        orig_alloc = self._traps[pt['HEAP_ALLOCATE']][1]
        orig_free = self._traps[pt['HEAP_RELEASE']][1]
        orig_open = self._traps[pt['CARD_OPEN']][1]
        orig_read = self._traps[pt['CARD_READ']][1]
        orig_write = self._traps[pt['CARD_WRITE']][1]

        def trap_alloc_chaos(u) -> int:
            sz = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            pool = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
            if self.chaos_faults_armed and self.oom_prob > 0.0:
                if (self.injected_oom_count == 0 and (self.seed % 2) == 1) or self.rng.random() < self.oom_prob:
                    self.injected_oom_count += 1
                    return 0
            ptr = orig_alloc(u)
            if ptr and pool == 1:
                self.pool1_live_allocs[ptr] = sz
            return ptr

        def trap_free_chaos(u) -> int:
            ptr = u.reg_read(a64.UC_ARM64_REG_X0)
            self.pool1_live_allocs.pop(ptr, None)
            return orig_free(u)

        def _maybe_inject_card_io_err(path: str = '') -> bool:
            if not self.chaos_faults_armed or self.card_io_err_prob <= 0.0:
                return False
            # Protect BOOT.BIN / Port binary reads; fault NVM / journal / scratch card I/O
            if 'BOOT.BIN' in path or '\\PORTS\\' in path:
                return False
            if self.injected_card_io_errors == 0 or self.rng.random() < self.card_io_err_prob:
                self.injected_card_io_errors += 1
                return True
            return False

        def trap_card_open_chaos(u) -> int:
            path = self._norm_card_path(self._read_cstr(u.reg_read(a64.UC_ARM64_REG_X0)))
            if _maybe_inject_card_io_err(path):
                return 0x80000005
            return orig_open(u)

        def trap_card_read_chaos(u) -> int:
            fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            path = self._fds.get(fd, ('', 0, False))[0]
            if _maybe_inject_card_io_err(path):
                got_p = u.reg_read(a64.UC_ARM64_REG_X3)
                if got_p:
                    self._w32(got_p, 0)
                return 1
            return orig_read(u)

        def trap_card_write_chaos(u) -> int:
            fd = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            path = self._fds.get(fd, ('', 0, False))[0]
            if _maybe_inject_card_io_err(path):
                done_p = u.reg_read(a64.UC_ARM64_REG_X3)
                if done_p:
                    self._w32(done_p, 0)
                return 1
            return orig_write(u)

        def trap_task_create_preempt(u) -> int:
            tp = u.reg_read(a64.UC_ARM64_REG_X0)
            ctx = self._r64(tp + 8)
            entry = self._r64(tp + 16)
            sbytes = self._r64(tp + 32)
            stack = self._r64(tp + 40)
            t = self.spawn_thread(
                name=f'rtos_bg_{len(self.threads) + 1}',
                entry=entry,
                arg0=ctx,
                sp=(stack + sbytes) & ~0xF,
                is_bg=True,
            )
            self._force_reschedule = True
            return t['tid']

        def trap_task_delay_preempt(u) -> int:
            ticks = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            ms = max(1, min(ticks, 200))
            delta = ms * (CNTFRQ_HZ // 1000)
            if self._cur_thread is not None:
                self._cur_thread['sleep_until_ticks'] = self.virtual_ticks + delta
                self._force_reschedule = True
                return 0
            self.virtual_ticks += delta
            return 0

        # 4-core SMP recursive spinlock (`owner` byte[0] = core_id 0..3, 0xFF = unlocked)
        def trap_spin_try_smp(u) -> int:
            p = u.reg_read(a64.UC_ARM64_REG_X0)
            if not p:
                return -1009
            cur_tid = self._cur_thread['tid'] if self._cur_thread else 1
            my_core = self._cur_thread['core_id'] if self._cur_thread else 0
            owner = self._r32(p) & 0xFF
            depth = self._r32(p + 4)
            holder_tid = self._spin_owners.get(p)
            if owner == 0xFF:
                self._w32(p, my_core)
                self._w32(p + 4, 1)
                self._spin_owners[p] = cur_tid
                return 0
            if owner == my_core and holder_tid == cur_tid:
                self._w32(p + 4, depth + 1)
                return 0
            self.spinlock_contentions += 1
            self._force_reschedule = True
            return -1009

        def trap_spin_unlock_smp(u) -> int:
            p = u.reg_read(a64.UC_ARM64_REG_X0)
            if p:
                depth = self._r32(p + 4)
                if depth <= 1:
                    self._w32(p, 0xFF)
                    self._w32(p + 4, 0)
                    self._spin_owners.pop(p, None)
                else:
                    self._w32(p + 4, depth - 1)
            return 0

        # Non-recursive GUI_MUTEX, FONT_LOCK, GFX_LOCK, and RTOS mutexes
        def trap_gui_lock(u) -> int:
            mtx_va = u.reg_read(a64.UC_ARM64_REG_X0) or pt['GUI_MUTEX']
            self._acquire_blocking_mutex(('gui', mtx_va), allow_recursive=False)
            return 0

        def trap_gui_unlock(u) -> int:
            mtx_va = u.reg_read(a64.UC_ARM64_REG_X0) or pt['GUI_MUTEX']
            self._release_blocking_mutex(('gui', mtx_va))
            return 0

        def trap_font_lock(u) -> int:
            mtx_va = u.reg_read(a64.UC_ARM64_REG_X0) or pt['FONT_ENGINE_PTR']
            self._acquire_blocking_mutex(('font', mtx_va), allow_recursive=False)
            return 0

        def trap_font_unlock(u) -> int:
            mtx_va = u.reg_read(a64.UC_ARM64_REG_X0) or pt['FONT_ENGINE_PTR']
            self._release_blocking_mutex(('font', mtx_va))
            return 0

        def trap_gfx_lock(u) -> int:
            self._acquire_blocking_mutex(('gfx', 1), allow_recursive=False)
            return 0

        def trap_gfx_unlock(u) -> int:
            self._release_blocking_mutex(('gfx', 1))
            return 0

        def trap_rtos_mutex_create(u) -> int:
            mid = self._next_rtos_mutex_id
            self._next_rtos_mutex_id += 1
            return mid

        def trap_rtos_mutex_lock(u) -> int:
            mid = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self._acquire_blocking_mutex(('rtos_mtx', mid), allow_recursive=False)
            return 0

        def trap_rtos_mutex_trylock(u) -> int:
            mid = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            key = ('rtos_mtx', mid)
            tid = self._cur_thread['tid'] if self._cur_thread else 1
            owner = self._mutex_owners.get(key)
            if owner is None:
                self._mutex_owners[key] = tid
                return 0
            self.mutex_contentions += 1
            return (-50) & 0xFFFFFFFFFFFFFFFF

        def trap_rtos_mutex_unlock(u) -> int:
            mid = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            self._release_blocking_mutex(('rtos_mtx', mid))
            return 0

        # Real 32-bit RTOS event flags (preserving ev_id == 1 NOR stop-the-world callback thunk)
        def trap_event_set_preempt(u) -> int:
            ev_id = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            bits = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
            if ev_id == 1 and (bits & 0x4000):
                cb = self._r64(ncpu['callback'])
                if cb:
                    u.reg_write(a64.UC_ARM64_REG_X16, cb)
                    return -777777
            cur_bits = self._event_bits.get(ev_id, 0) | bits
            self._event_bits[ev_id] = cur_bits
            for t in self.threads:
                wev = t['waiting_event']
                if wev is not None and wev[0] == ev_id:
                    _, mask, mode, out_p, resume_lr = wev
                    matched = cur_bits & mask
                    if matched:
                        if out_p:
                            self._w32(out_p, matched)
                        if mode & 0x20:
                            cur_bits &= ~mask
                            self._event_bits[ev_id] = cur_bits
                        t['waiting_event'] = None
                        t['sleep_until_ticks'] = 0
                        t['regs'][a64.UC_ARM64_REG_X0] = 0
                        t['regs'][a64.UC_ARM64_REG_PC] = resume_lr
                        t['regs_dirty'] = True
            return 0

        def trap_event_clear_keep_preempt(u) -> int:
            ev_id = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            arg_mask = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
            if ev_id == 1:
                self._event_bits[1] = self._event_bits.get(1, 0) & ~arg_mask
            else:
                self._event_bits[ev_id] = self._event_bits.get(ev_id, 0) & arg_mask
            return 0

        def trap_event_wait_preempt(u) -> int:
            ev_id = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            mask = u.reg_read(a64.UC_ARM64_REG_X1) & 0xFFFFFFFF
            mode = u.reg_read(a64.UC_ARM64_REG_X2) & 0xFFFFFFFF
            out_p = u.reg_read(a64.UC_ARM64_REG_X3)
            ticks = u.reg_read(a64.UC_ARM64_REG_X4) & 0xFFFFFFFF
            if ev_id == 1:
                if out_p:
                    self._w32(out_p, mask)
                return 0
            cur_bits = self._event_bits.get(ev_id, 0)
            matched = cur_bits & mask
            if matched:
                if out_p:
                    self._w32(out_p, matched)
                if mode & 0x20:
                    self._event_bits[ev_id] = cur_bits & ~mask
                return 0
            if ticks == 0 or self._cur_thread is None:
                if out_p:
                    self._w32(out_p, 0)
                return (-50) & 0xFFFFFFFFFFFFFFFF
            lr = u.reg_read(a64.UC_ARM64_REG_LR)
            deadline = INF_TICKS if ticks == 0xFFFFFFFF else (
                self.virtual_ticks + max(1, min(ticks, 500)) * (CNTFRQ_HZ // 1000)
            )
            self._cur_thread['waiting_event'] = (ev_id, mask, mode, out_p, lr)
            self._cur_thread['sleep_until_ticks'] = deadline
            self._force_reschedule = True
            return 0

        # Scene & OpenVG display helpers so fxi_native_display_draw executes real AArch64 draw_body
        orig_find_row = self._traps.get(pt['GUI_FIND_ROW'], ('', lambda u: 0))[1]

        def trap_find_row_scene(u) -> int:
            wid = u.reg_read(a64.UC_ARM64_REG_X0) & 0xFFFFFFFF
            if 0x7FE0 <= wid <= 0x7FE7 and self.current_gui_page != getattr(self, '_reader_page_va', -1):
                return 0
            return orig_find_row(u)

        def trap_obj_insert_scene(u) -> int:
            surf = u.reg_read(a64.UC_ARM64_REG_X0)
            obj = u.reg_read(a64.UC_ARM64_REG_X1)
            if obj and DDR_MIN <= obj < DDR_MAX:
                self.attached_scene_objects.add(obj)
                if surf:
                    lst = self._surface_children.setdefault(surf, [])
                    if obj not in lst:
                        lst.append(obj)
            return 1

        def trap_obj_remove_scene(u) -> int:
            surf = u.reg_read(a64.UC_ARM64_REG_X0)
            obj = u.reg_read(a64.UC_ARM64_REG_X1)
            self.attached_scene_objects.discard(obj)
            if surf and surf in self._surface_children:
                lst = self._surface_children[surf]
                if obj in lst:
                    lst.remove(obj)
            return 1

        def trap_ext_draw_body(u) -> int:
            surf = u.reg_read(a64.UC_ARM64_REG_X0)
            children = self._surface_children.get(surf, [])
            if children:
                obj = children[-1]
                draw_fn = self._r64(obj + 0x48)
                if draw_fn >= DDR_MIN:
                    u.reg_write(a64.UC_ARM64_REG_X16, draw_fn)
                    u.reg_write(a64.UC_ARM64_REG_X17, obj)
                    return -666666
            return 1

        def trap_global_surface(u) -> int:
            return self.global_scene_surface_va

        def trap_global_target(u) -> int:
            return 7

        def trap_current_device(u) -> int:
            return 1

        def trap_backing_rect(u) -> int:
            out_p = u.reg_read(a64.UC_ARM64_REG_X3)
            if out_p:
                u.mem_write(out_p, struct.pack('<4H', 0, 0, 720, 480))
            return 1

        def trap_view_id(u) -> int:
            return self._disp_prof.get('shooting_view_id', 1)

        def trap_view_state(u) -> int:
            return 1

        overrides = [
            (pt['HEAP_ALLOCATE'], 'HEAP_ALLOCATE', trap_alloc_chaos),
            (pt['HEAP_RELEASE'], 'HEAP_RELEASE', trap_free_chaos),
            (pt['CARD_OPEN'], 'CARD_OPEN', trap_card_open_chaos),
            (pt['CARD_READ'], 'CARD_READ', trap_card_read_chaos),
            (pt['CARD_WRITE'], 'CARD_WRITE', trap_card_write_chaos),
            (pt['TASK_CREATE'], 'TASK_CREATE', trap_task_create_preempt),
            (pt['TASK_DELAY'], 'TASK_DELAY', trap_task_delay_preempt),
            (ncpu['spin_try'], 'SPIN_TRY', trap_spin_try_smp),
            (ncpu['spin_unlock'], 'SPIN_UNLOCK', trap_spin_unlock_smp),
            (pt['GUI_LOCK_FN'], 'GUI_LOCK_FN', trap_gui_lock),
            (pt['GUI_UNLOCK_FN'], 'GUI_UNLOCK_FN', trap_gui_unlock),
            (pt['FONT_LOCK_FN'], 'FONT_LOCK_FN', trap_font_lock),
            (pt['FONT_UNLOCK_FN'], 'FONT_UNLOCK_FN', trap_font_unlock),
            (pt['GUI_FIND_ROW'], 'GUI_FIND_ROW', trap_find_row_scene),
            (fns.get('rtos.mutex.create', 0), 'rtos.mutex.create', trap_rtos_mutex_create),
            (fns.get('rtos.mutex.lock', 0), 'rtos.mutex.lock', trap_rtos_mutex_lock),
            (fns.get('rtos.mutex.lock-timeout', 0), 'rtos.mutex.lock-timeout', trap_rtos_mutex_lock),
            (fns.get('rtos.mutex.try-lock', 0), 'rtos.mutex.try-lock', trap_rtos_mutex_trylock),
            (fns.get('rtos.mutex.unlock', 0), 'rtos.mutex.unlock', trap_rtos_mutex_unlock),
            (ncpu['mutex_lock'], 'NCPU_MUTEX_LOCK', trap_rtos_mutex_lock),
            (ncpu['mutex_unlock'], 'NCPU_MUTEX_UNLOCK', trap_rtos_mutex_unlock),
            (fns.get('rtos.event.set', 0), 'rtos.event.set', trap_event_set_preempt),
            (fns.get('rtos.event.set-irq', 0), 'rtos.event.set-irq', trap_event_set_preempt),
            (ncpu['post'], 'NCPU_EVENT_POST', trap_event_set_preempt),
            (fns.get('rtos.event.clear-keep', 0), 'rtos.event.clear-keep', trap_event_clear_keep_preempt),
            (ncpu['clear'], 'NCPU_EVENT_CLEAR', trap_event_clear_keep_preempt),
            (fns.get('rtos.event.wait', 0), 'rtos.event.wait', trap_event_wait_preempt),
            (ncpu['event_wait'], 'NCPU_EVENT_WAIT', trap_event_wait_preempt),
        ]
        dp = self._disp_prof
        disp_candidates = [
            (dp.get('native_mutex_acquire', 0), 'DISP_GUI_LOCK', trap_gui_lock),
            (dp.get('native_mutex_release', 0), 'DISP_GUI_UNLOCK', trap_gui_unlock),
            (dp.get('native_graphics_acquire', 0), 'DISP_GFX_LOCK', trap_gfx_lock),
            (dp.get('native_graphics_release', 0), 'DISP_GFX_UNLOCK', trap_gfx_unlock),
            (dp.get('gui_extended_draw_body', 0), 'DISP_EXT_DRAW', trap_ext_draw_body),
            (dp.get('gui_object_insert', 0), 'DISP_OBJ_INSERT', trap_obj_insert_scene),
            (dp.get('gui_object_remove', 0), 'DISP_OBJ_REMOVE', trap_obj_remove_scene),
            (dp.get('native_menu_find_row_by_id', 0), 'DISP_FIND_ROW', trap_find_row_scene),
            (dp.get('native_global_surface', 0), 'DISP_GLOBAL_SURF', trap_global_surface),
            (dp.get('native_global_target', 0), 'DISP_GLOBAL_TGT', trap_global_target),
            (dp.get('native_graphics_current_device', 0), 'DISP_CUR_DEV', trap_current_device),
            (dp.get('native_graphics_backing_rectangle', 0), 'DISP_BACK_RECT', trap_backing_rect),
            (dp.get('native_graphics_target_enabled', 0), 'DISP_TGT_EN_Q', lambda u: 1),
            (dp.get('native_graphics_target_enable', 0), 'DISP_TGT_EN', lambda u: 1),
            (dp.get('gui_get_visible', 0), 'DISP_GET_VIS', lambda u: 1),
            (dp.get('gui_target_dimensions', 0), 'DISP_TGT_DIMS', lambda u: (480 << 16) | 720),
            (dp.get('native_view_id', 0), 'DISP_VIEW_ID', trap_view_id),
            (dp.get('native_view_state', 0), 'DISP_VIEW_STATE', trap_view_state),
            (dp.get('vgCreatePath', 0), 'VG_CREATE_PATH', lambda u: 1),
            (dp.get('vgCreatePaint', 0), 'VG_CREATE_PAINT', lambda u: 1),
            (dp.get('vgCreateImage', 0), 'VG_CREATE_IMAGE', lambda u: 1),
            (dp.get('vgGetError', 0), 'VG_GET_ERROR', lambda u: 0),
        ]
        # Only trap stock ROM helper VAs (0x40160000..0x48000000); skip pre-relocation PIE offsets (e.g. z63 enable_target)
        for va, nm, fn in disp_candidates:
            if 0x40160000 <= va < 0x48000000 and (va & 3) == 0:
                overrides.append((va, nm, fn))
        for va, nm in self._nor_access_traps:
            if nm == 'NOR_TRY_LOCK':
                overrides.append((va, nm, trap_rtos_mutex_trylock))
            elif nm == 'NOR_UNLOCK':
                overrides.append((va, nm, trap_rtos_mutex_unlock))

        for va, nm, fn in overrides:
            if va and va not in route_sites:
                if va in self._traps:
                    self._traps[va] = (nm, fn)
                else:
                    self._add_trap(va, nm, fn)

    def _on_intr(self, u, intno: int, user_data) -> None:
        a64 = self._a64
        pc = u.reg_read(a64.UC_ARM64_REG_PC)
        if pc == HALT_ADDR:
            u.emu_stop()
            return
        if pc in self._eret_pcs:
            self._saved_sp_el1 = u.reg_read(a64.UC_ARM64_REG_SP)
            elr = u.reg_read(a64.UC_ARM64_REG_ELR_EL1)
            sp_el0 = u.reg_read(a64.UC_ARM64_REG_SP_EL0)
            ttbr0 = u.reg_read(a64.UC_ARM64_REG_TTBR0_EL1)
            api_va = u.reg_read(a64.UC_ARM64_REG_X0)
            # On continuation resume (user_call.S:71), X0 holds restored EL0 X0 rather than api_va;
            # only audit X0 as api_va on fresh invocations when continuation.pending == 0!
            tpidrro = u.reg_read(a64.UC_ARM64_REG_TPIDRRO_EL0)
            cont_pending = self._r64(tpidrro + 544) if (DDR_MIN <= tpidrro < DDR_MAX) else 0
            check_api = elr if cont_pending else api_va
            self._verify_el0_user_page_table(ttbr0, elr, sp_el0, check_api)
            self.el0_entries_verified += 1
            self._in_el0 = True
            spsr = self._virt_sysregs.get('spsr', 0x340)
            u.reg_write(a64.UC_ARM64_REG_PSTATE, (spsr & 0xF00003C0) | 0x5)
            u.reg_write(a64.UC_ARM64_REG_SP, sp_el0)
            self._next_pc_override = elr
            u.emu_stop()
            return
        if intno == 2 and self._in_el0:
            insn = self._r32(pc - 4)
            if (insn & 0xFFE0001F) == 0xD4000001:  # SVC #imm16 from EL0
                imm16 = (insn >> 5) & 0xFFFF
                esr = (0x15 << 26) | (1 << 25) | imm16
                vbar = u.reg_read(a64.UC_ARM64_REG_VBAR_EL1)
                sp_el0_now = u.reg_read(a64.UC_ARM64_REG_SP)
                pstate_now = u.reg_read(a64.UC_ARM64_REG_PSTATE)
                self._in_el0 = False
                self._virt_sysregs['spsr'] = (pstate_now & 0xF00003C0) | 0x0  # EL0t
                u.reg_write(a64.UC_ARM64_REG_PSTATE, 0x3C5)  # EL1h, DAIF masked
                u.reg_write(a64.UC_ARM64_REG_SP_EL0, sp_el0_now)
                u.reg_write(a64.UC_ARM64_REG_SP, self._saved_sp_el1)
                u.reg_write(a64.UC_ARM64_REG_ESR_EL1, esr)
                u.reg_write(a64.UC_ARM64_REG_ELR_EL1, pc)
                self._next_pc_override = vbar + 0x400
                u.emu_stop()
                return

        trap = self._traps.get(pc)
        if trap is None:
            lr = u.reg_read(a64.UC_ARM64_REG_LR)
            tname = self._cur_thread['name'] if self._cur_thread else 'fg'
            raise RuntimeError(
                f'{self.target} seed={self.seed} thread={tname}: unexpected interrupt {intno} '
                f'at PC={pc:#x} LR={lr:#x} el0={self._in_el0}'
            )
        self._block_current_at_trap = False
        name, fn = trap
        ret = fn(u)
        if self._block_current_at_trap:
            # Keep PC at `pc` so thread re-executes lock acquisition when woken!
            self._next_pc_override = pc
            u.emu_stop()
            return
        lr = u.reg_read(a64.UC_ARM64_REG_LR)
        if ret == -666666:
            u.reg_write(a64.UC_ARM64_REG_PC, EXT_DRAW_TRAMP_ADDR)
            return
        if ret == -777777:
            u.reg_write(a64.UC_ARM64_REG_PC, self._nor_cb_tramp)
            return
        if ret == -888888:
            u.reg_write(a64.UC_ARM64_REG_X0, 0)
            self._next_pc_override = lr
            u.emu_stop()
            return
        u.reg_write(a64.UC_ARM64_REG_X0, ret & 0xFFFFFFFFFFFFFFFF)
        if self._force_reschedule:
            self._next_pc_override = lr
            u.emu_stop()
            return
        u.reg_write(a64.UC_ARM64_REG_PC, lr)

    def _default_thread_regs(self, entry: int, sp: int, *args: int) -> dict[int, int]:
        a64 = self._a64
        regs = {rid: 0 for rid in self._full_reg_ids}
        for i, val in enumerate(args[:8]):
            regs[getattr(a64, f'UC_ARM64_REG_X{i}')] = val & 0xFFFFFFFFFFFFFFFF
        regs[a64.UC_ARM64_REG_SP] = sp
        regs[a64.UC_ARM64_REG_LR] = HALT_ADDR
        regs[a64.UC_ARM64_REG_PC] = entry
        regs[a64.UC_ARM64_REG_PSTATE] = 0x005  # EL1h with DAIF=0 (IRQs unmasked!)
        regs[a64.UC_ARM64_REG_CPACR_EL1] = 3 << 20
        regs[a64.UC_ARM64_REG_MAIR_EL1] = 0xFF
        regs[a64.UC_ARM64_REG_TTBR0_EL1] = e2e.HW_L1_ROOT_VA
        regs[a64.UC_ARM64_REG_VBAR_EL1] = WORK_RAM_BASE + 0x001F0000
        return regs

    def spawn_thread(self, *, name: str, entry: int, arg0: int = 0, arg1: int = 0, arg2: int = 0,
                     arg3: int = 0, arg4: int = 0, arg5: int = 0, sp: int | None = None,
                     is_bg: bool = False, on_halt=None) -> dict:
        tid = len(self.threads) + 1
        if sp is None:
            sp = CHAOS_STACKS_BASE + tid * CHAOS_STACK_STRIDE - 16
        t = {
            'tid': tid,
            'name': name,
            'core_id': (tid - 1) % 4,
            'stack_top': sp,
            'is_bg': is_bg,
            'regs': self._default_thread_regs(entry, sp, arg0, arg1, arg2, arg3, arg4, arg5),
            'regs_dirty': True,
            'virt_sysregs': {'tcr': 0x200803519, 'mmfr0': 2, 'mair': 0xFF, 'sctlr': 0x30C5183D, 'spsr': 0},
            'in_el0': False,
            'saved_sp_el1': 0,
            'sleep_until_ticks': 0,
            'waiting_event': None,
            'waiting_mutex': None,
            'done': entry == 0,
            'on_halt': on_halt,
            'quanta': 0,
            'el0_irqs': 0,
        }
        self.threads.append(t)
        return t

    def reset_thread_call(self, t: dict, entry: int, *args: int) -> None:
        a64 = self._a64
        for i in range(8):
            t['regs'][getattr(a64, f'UC_ARM64_REG_X{i}')] = (args[i] & 0xFFFFFFFFFFFFFFFF) if i < len(args) else 0
        t['regs'][a64.UC_ARM64_REG_SP] = t['stack_top']
        t['regs'][a64.UC_ARM64_REG_LR] = HALT_ADDR
        t['regs'][a64.UC_ARM64_REG_PC] = entry
        t['regs'][a64.UC_ARM64_REG_PSTATE] = 0x005
        t['in_el0'] = False
        t['done'] = False
        t['regs_dirty'] = True

    def _execute_clrex(self) -> None:
        """Execute a real AArch64 CLREX (0xD5033F5F) instruction to clear Unicorn's exclusive monitor."""
        self.uc.reg_write(self._a64.UC_ARM64_REG_PSTATE, 0x3C5)
        self.uc.emu_start(CLREX_TRAMP_ADDR, CLREX_TRAMP_ADDR + 4, count=1)
        self.total_clrex_executed += 1

    def _save_current_thread(self, t: dict, pc_override: int | None = None) -> None:
        a64 = self._a64
        vals = self.uc.reg_read_batch(self._full_reg_ids)
        regs = dict(zip(self._full_reg_ids, vals))
        if pc_override is not None:
            regs[a64.UC_ARM64_REG_PC] = pc_override
        t['regs'] = regs
        t['virt_sysregs'] = dict(self._virt_sysregs)
        t['in_el0'] = self._in_el0
        t['saved_sp_el1'] = self._saved_sp_el1
        t['regs_dirty'] = False

    def _load_thread(self, t: dict) -> None:
        self.uc.reg_write_batch(list(t['regs'].items()))
        self._virt_sysregs = dict(t['virt_sysregs'])
        self._in_el0 = t['in_el0']
        self._saved_sp_el1 = t['saved_sp_el1']
        t['regs_dirty'] = False

    def _wake_expired_timers(self) -> None:
        a64 = self._a64
        now = self.virtual_ticks
        for t in self.threads:
            if t['done'] or t['waiting_mutex'] is not None:
                continue
            due = t['sleep_until_ticks']
            if 0 < due <= now:
                t['sleep_until_ticks'] = 0
                wev = t['waiting_event']
                if wev is not None:
                    _, _, _, out_p, resume_lr = wev
                    if out_p:
                        self._w32(out_p, 0)
                    t['waiting_event'] = None
                    t['regs'][a64.UC_ARM64_REG_X0] = (-50) & 0xFFFFFFFFFFFFFFFF
                    t['regs'][a64.UC_ARM64_REG_PC] = resume_lr
                    t['regs_dirty'] = True

    def _core_irq_masked_holder(self) -> dict[int, int]:
        """Return {core_id: tid} for any non-EL0 thread currently mid-critical-section with DAIF.I==1."""
        a64 = self._a64
        pinned: dict[int, int] = {}
        for t in self.threads:
            if t['done'] or t['in_el0']:
                continue
            if t['waiting_mutex'] is not None or t['sleep_until_ticks'] > self.virtual_ticks:
                continue
            if t['regs'][a64.UC_ARM64_REG_PSTATE] & 0x80:
                pinned[t['core_id']] = t['tid']
        return pinned

    def run_preemptive_scheduler(self, *, stop_predicate, max_quanta: int = 120_000,
                                 el0_irq_prob: float = 0.35) -> None:
        """Drive runnable threads in randomized 17..257-instruction slices with CLREX on switch."""
        a64 = self._a64
        last_tid = -1
        for q_idx in range(max_quanta):
            if stop_predicate():
                return
            self.virtual_ticks += 625  # +10 us base tick per scheduler decision
            self._wake_expired_timers()
            pinned_cores = self._core_irq_masked_holder()

            runnable = [
                t for t in self.threads
                if not t['done']
                and t['waiting_mutex'] is None
                and t['sleep_until_ticks'] <= self.virtual_ticks
                and pinned_cores.get(t['core_id'], t['tid']) == t['tid']
            ]
            if not runnable:
                # Advance virtual clock to next finite timer deadline if any thread is sleeping
                finite_dues = [
                    t['sleep_until_ticks'] for t in self.threads
                    if not t['done'] and t['waiting_mutex'] is None and 0 < t['sleep_until_ticks'] < INF_TICKS
                ]
                if finite_dues:
                    self.virtual_ticks = max(self.virtual_ticks + 625, min(finite_dues))
                    self._wake_expired_timers()
                    continue
                blocked = [
                    (t['name'], t['waiting_mutex'], hex(t['regs'][a64.UC_ARM64_REG_PC]))
                    for t in self.threads if not t['done']
                ]
                raise DeadlockError(
                    f'{self.target} seed={self.seed}: no runnable threads & no finite timers! '
                    f'blocked={blocked} mutex_owners={self._mutex_owners}'
                )

            # Adversarial thread selection: prefer switching away from last_tid when alternatives exist
            if len(runnable) > 1 and self.rng.random() < 0.85:
                others = [t for t in runnable if t['tid'] != last_tid]
                chosen = self.rng.choice(others) if others else runnable[0]
            else:
                chosen = self.rng.choice(runnable)

            switched = chosen['tid'] != last_tid
            if switched:
                self._execute_clrex()
                if last_tid != -1:
                    self.total_context_switches += 1
                last_tid = chosen['tid']
            if switched or chosen.get('regs_dirty', False):
                self._load_thread(chosen)

            self._cur_thread = chosen
            # Use full 17..257 quantum whenever >=2 threads compete or once Boot-2 reaches phase 4;
            # while single-runnable Frozen Loader hashes 75-90 MiB stock ROM (phase != 4, len(runnable)==1),
            # use 250k quantum (still preempting immediately on TASK_CREATE / wakeups).
            ctrl_mapped = (CONTROL_ADDR & ~0xFFF) in self._uc_mapped
            early_single_boot = (
                len(runnable) == 1
                and not chosen['in_el0']
                and (not ctrl_mapped or self._r32(CONTROL_ADDR) != 4)
            )
            quantum = (
                250_000 if (len(self.threads) == 1 or early_single_boot)
                else self.rng.randint(self.quanta_min, self.quanta_max)
            )
            start_pc = chosen['regs'][a64.UC_ARM64_REG_PC]
            self._next_pc_override = None
            self._pending_host_op = None
            self._force_reschedule = False
            self._block_current_at_trap = False

            if start_pc == HALT_ADDR:
                next_pc = HALT_ADDR
            else:
                self.uc.emu_start(start_pc, HALT_ADDR, count=quantum)
                if self._pending_host_op is not None:
                    op = self._pending_host_op
                    self._pending_host_op = None
                    op()
                next_pc = self._next_pc_override if self._next_pc_override is not None else self.uc.reg_read(a64.UC_ARM64_REG_PC)

            chosen['quanta'] += 1
            self.total_quanta_executed += 1
            self.total_instructions_approx += quantum

            # Real lower-EL AArch64 asynchronous timer IRQ preemption into VBAR_EL1 + 0x480!
            if (self._in_el0 and next_pc != HALT_ADDR and self._next_pc_override is None
                    and el0_irq_prob > 0.0 and self.rng.random() < el0_irq_prob):
                vbar = self.uc.reg_read(a64.UC_ARM64_REG_VBAR_EL1)
                sp_el0_now = self.uc.reg_read(a64.UC_ARM64_REG_SP)
                pstate_now = self.uc.reg_read(a64.UC_ARM64_REG_PSTATE)
                self._in_el0 = False
                self._virt_sysregs['spsr'] = (pstate_now & 0xF00003C0) | 0x0
                self.uc.reg_write(a64.UC_ARM64_REG_PSTATE, 0x3C5)
                self.uc.reg_write(a64.UC_ARM64_REG_SP_EL0, sp_el0_now)
                self.uc.reg_write(a64.UC_ARM64_REG_SP, self._saved_sp_el1)
                self.uc.reg_write(a64.UC_ARM64_REG_ELR_EL1, next_pc)
                next_pc = vbar + 0x480  # fx_port_private_irq
                chosen['el0_irqs'] += 1
                self.total_el0_irq_preemptions += 1

            self._save_current_thread(chosen, pc_override=next_pc)
            self._cur_thread = None

            if (next_pc == HALT_ADDR
                    and chosen['waiting_event'] is None
                    and chosen['waiting_mutex'] is None
                    and chosen['sleep_until_ticks'] <= self.virtual_ticks):
                ret_x0 = chosen['regs'][a64.UC_ARM64_REG_X0]
                if chosen['on_halt'] is not None:
                    chosen['on_halt'](chosen, ret_x0)
                    last_tid = -1  # force register reload after reset_thread_call
                else:
                    chosen['done'] = True
                    last_tid = -1
        raise RuntimeError(
            f'{self.target} seed={self.seed}: scheduler exceeded {max_quanta} quanta without convergence'
        )


PLANTED_RACE_C_SOURCE = r'''
#include <stdint.h>

typedef struct {
    volatile uint64_t non_atomic_counter;
    volatile uint64_t atomic_counter;
    volatile uint64_t stlxr_retries;
    volatile uint64_t torn_word_a;
    volatile uint64_t torn_word_b;
    volatile uint64_t torn_errors;
    uint64_t lock_fn;
    uint64_t unlock_fn;
    uint64_t event_wait_fn;
    volatile uint64_t event_timeout_rc;
    volatile uint32_t event_out_bits;
} PlantedRaceState;

void planted_nonatomic_worker(PlantedRaceState *s, uint32_t iters) {
    for (uint32_t i = 0u; i < iters; ++i) {
        uint64_t v = s->non_atomic_counter;
        for (uint32_t w = 0u; w < 24u; ++w)
            __asm__ volatile("nop" ::: "memory");
        s->non_atomic_counter = v + 1u;
    }
}

void planted_ldaxr_stlxr_worker(PlantedRaceState *s, uint32_t iters) {
    for (uint32_t i = 0u; i < iters; ++i) {
        uint32_t status = 0u;
        uint64_t cur = 0u, next = 0u;
        for (;;) {
            __asm__ volatile("ldaxr %0, [%1]" : "=&r"(cur) : "r"(&s->atomic_counter) : "memory");
            for (uint32_t w = 0u; w < 8u; ++w)
                __asm__ volatile("nop" ::: "memory");
            next = cur + 1u;
            __asm__ volatile("stlxr %w0, %1, [%2]"
                             : "=&r"(status) : "r"(next), "r"(&s->atomic_counter) : "memory");
            if (status == 0u)
                break;
            /* Record that CLREX on preemptive thread switch invalidated our exclusive reservation! */
            uint32_t rs = 0u;
            uint64_t rc = 0u;
            do {
                __asm__ volatile("ldaxr %0, [%2]\n\tadd %0, %0, #1\n\tstlxr %w1, %0, [%2]"
                                 : "=&r"(rc), "=&r"(rs) : "r"(&s->stlxr_retries) : "memory");
            } while (rs != 0u);
        }
    }
}

void planted_multiword_writer(PlantedRaceState *s, uint32_t iters, uint32_t use_lock) {
    void (*lock_f)(uint64_t) = (void (*)(uint64_t))(uintptr_t)s->lock_fn;
    void (*unlock_f)(uint64_t) = (void (*)(uint64_t))(uintptr_t)s->unlock_fn;
    for (uint32_t i = 1u; i <= iters; ++i) {
        if (use_lock) lock_f(77u);
        uint64_t val = (uint64_t)i * UINT64_C(0x10001);
        s->torn_word_a = val;
        for (uint32_t w = 0u; w < 24u; ++w)
            __asm__ volatile("nop" ::: "memory");
        s->torn_word_b = val ^ UINT64_C(0x55AA55AA55AA55AA);
        if (use_lock) unlock_f(77u);
    }
}

void planted_multiword_reader(PlantedRaceState *s, uint32_t iters, uint32_t use_lock) {
    void (*lock_f)(uint64_t) = (void (*)(uint64_t))(uintptr_t)s->lock_fn;
    void (*unlock_f)(uint64_t) = (void (*)(uint64_t))(uintptr_t)s->unlock_fn;
    for (uint32_t i = 0u; i < iters; ++i) {
        if (use_lock) lock_f(77u);
        uint64_t a = s->torn_word_a;
        for (uint32_t w = 0u; w < 12u; ++w)
            __asm__ volatile("nop" ::: "memory");
        uint64_t b = s->torn_word_b;
        if (a != (b ^ UINT64_C(0x55AA55AA55AA55AA)))
            ++s->torn_errors;
        if (use_lock) unlock_f(77u);
    }
}

void planted_event_timeout_worker(PlantedRaceState *s) {
    int64_t (*wait_f)(uint32_t, uint32_t, uint32_t, volatile uint32_t *, uint32_t) =
        (int64_t (*)(uint32_t, uint32_t, uint32_t, volatile uint32_t *, uint32_t))(uintptr_t)s->event_wait_fn;
    s->event_out_bits = 0xDEADBEEFu;
    int64_t rc = wait_f(2u, 1u, 0u, &s->event_out_bits, 5u);
    s->event_timeout_rc = (uint64_t)rc;
}
'''


def run_planted_race_self_test(
    work_dir: Path | None = None,
    *,
    core_dir: Path | None = None,
    artifacts: dict | None = None,
) -> dict:
    """Negative/positive control proving mid-function preemption + CLREX catches planted races."""
    cc = shutil.which('clang')
    ld = shutil.which('ld.lld')
    if not cc or not ld:
        raise RuntimeError('clang and ld.lld are required for planted-race self-test')

    def _run_in(td: Path) -> dict:
        if artifacts is not None:
            arts = artifacts
        else:
            cdir = core_dir if core_dir is not None else (td / 'core')
            if core_dir is None:
                e2e.bcf.build_core(cdir, overwrite=True)
            arts = e2e.build_synthetic_artifacts('zr-c110', cdir, td / 'synth_zr')

        c_path = td / 'planted_race.c'
        o_path = td / 'planted_race.o'
        elf_path = td / 'planted_race.elf'
        ld_path = td / 'planted_race.ld'
        c_path.write_text(PLANTED_RACE_C_SOURCE, encoding='ascii')
        code_base = CHAOS_SCRATCH_VA + 0x8000
        ld_path.write_text(
            f'SECTIONS {{ . = {code_base:#x}; .text : {{ *(.text*) *(.rodata*) }} }}\n',
            encoding='ascii',
        )
        subprocess.run([
            cc, '--target=aarch64-none-elf', '-std=c11', '-O1', '-ffreestanding', '-fno-builtin',
            '-mgeneral-regs-only', '-fno-stack-protector', '-c', str(c_path), '-o', str(o_path),
        ], check=True, timeout=60)
        subprocess.run([
            ld, '-m', 'aarch64elf', '-e', 'planted_nonatomic_worker',
            '-T', str(ld_path), str(o_path), '-o', str(elf_path),
        ], check=True, timeout=60)
        syms = e2e.bcf.symbols(elf_path)
        bin_path = td / 'planted_race.bin'
        objcopy = shutil.which('llvm-objcopy')
        if objcopy:
            subprocess.run([objcopy, '-O', 'binary', str(elf_path), str(bin_path)], check=True, timeout=60)
            code_raw = bin_path.read_bytes()
        else:
            # Extract PT_LOAD directly from ELF64 LE
            raw_elf = elf_path.read_bytes()
            e_phoff = struct.unpack_from('<Q', raw_elf, 32)[0]
            e_phentsize, e_phnum = struct.unpack_from('<HH', raw_elf, 54)
            code_raw = b''
            for i in range(e_phnum):
                p_type, p_flags, p_off, p_vaddr, _, p_filesz, _ = struct.unpack_from(
                    '<IIQQQQQ', raw_elf, e_phoff + i * e_phentsize
                )[:7]
                if p_type == 1 and p_filesz:
                    code_raw = raw_elf[p_off:p_off + p_filesz]
                    break

        vm = PreemptiveChaosUnicornVM(arts, seed=20261226, quanta_range=(17, 53))
        vm.uc.mem_write(code_base, code_raw)
        state_va = CHAOS_SCRATCH_VA + 0xC000
        mtx_lock_va = vm.prof['functions']['rtos.mutex.lock']
        mtx_unlock_va = vm.prof['functions']['rtos.mutex.unlock']
        iters = 96

        # 1. Planted non-atomic RMW counter race (2 threads x 96 increments -> MUST lose updates!)
        vm.uc.mem_write(state_va, b'\x00' * 96)
        t1 = vm.spawn_thread(name='rmw_a', entry=syms['planted_nonatomic_worker'][0], arg0=state_va, arg1=iters)
        t2 = vm.spawn_thread(name='rmw_b', entry=syms['planted_nonatomic_worker'][0], arg0=state_va, arg1=iters)
        vm.run_preemptive_scheduler(stop_predicate=lambda: t1['done'] and t2['done'], el0_irq_prob=0.0)
        nonatomic_got = vm._r64(state_va + 0)
        expected_total = iters * 2
        lost_updates = expected_total - nonatomic_got

        # 2. Atomic LDAXR/STLXR counter under identical 17..53-insn preemption + CLREX
        vm.threads.clear()
        t3 = vm.spawn_thread(name='cas_a', entry=syms['planted_ldaxr_stlxr_worker'][0], arg0=state_va, arg1=iters)
        t4 = vm.spawn_thread(name='cas_b', entry=syms['planted_ldaxr_stlxr_worker'][0], arg0=state_va, arg1=iters)
        vm.run_preemptive_scheduler(stop_predicate=lambda: t3['done'] and t4['done'], el0_irq_prob=0.0)
        atomic_got = vm._r64(state_va + 8)
        stlxr_retries = vm._r64(state_va + 16)

        # 3A. Planted broken-lock multi-word writer/reader race (use_lock = 0 -> MUST tear!)
        vm.threads.clear()
        vm._w64(state_va + 24, 0)
        vm._w64(state_va + 32, 0x55AA55AA55AA55AA)
        vm._w64(state_va + 40, 0)
        vm._w64(state_va + 48, mtx_lock_va)
        vm._w64(state_va + 56, mtx_unlock_va)
        tw0 = vm.spawn_thread(name='torn_wr', entry=syms['planted_multiword_writer'][0],
                              arg0=state_va, arg1=iters, arg2=0)
        tr0 = vm.spawn_thread(name='torn_rd', entry=syms['planted_multiword_reader'][0],
                              arg0=state_va, arg1=iters, arg2=0)
        vm.run_preemptive_scheduler(stop_predicate=lambda: tw0['done'] and tr0['done'], el0_irq_prob=0.0)
        broken_lock_torn_reads = vm._r64(state_va + 40)

        # 3B. Proper blocking RTOS mutex multi-word writer/reader (use_lock = 1 -> 0 torn reads!)
        vm.threads.clear()
        vm.mutex_contentions = 0
        vm._w64(state_va + 24, 0)
        vm._w64(state_va + 32, 0x55AA55AA55AA55AA)
        vm._w64(state_va + 40, 0)
        tw1 = vm.spawn_thread(name='safe_wr', entry=syms['planted_multiword_writer'][0],
                              arg0=state_va, arg1=iters, arg2=1)
        tr1 = vm.spawn_thread(name='safe_rd', entry=syms['planted_multiword_reader'][0],
                              arg0=state_va, arg1=iters, arg2=1)
        vm.run_preemptive_scheduler(stop_predicate=lambda: tw1['done'] and tr1['done'], el0_irq_prob=0.0)
        safe_lock_torn_reads = vm._r64(state_va + 40)
        safe_lock_contentions = vm.mutex_contentions

        # 4. Single-thread rtos.event.wait(..., ticks=5) timeout without context switch (switched == False)
        # MUST reload out-of-band X0 = (-50) & 0xFFFFFFFFFFFFFFFF into live guest registers!
        vm.threads.clear()
        ev_wait_va = vm.prof['functions']['rtos.event.wait']
        vm._w64(state_va + 64, ev_wait_va)
        vm._w64(state_va + 72, 0x1111111111111111)
        tev = vm.spawn_thread(name='ev_to', entry=syms['planted_event_timeout_worker'][0], arg0=state_va)
        vm.run_preemptive_scheduler(stop_predicate=lambda: tev['done'], el0_irq_prob=0.0)
        event_timeout_rc = vm._r64(state_va + 72)
        event_timeout_out = vm._r32(state_va + 80)

        # Also verify direct AArch64 thunk call to rtos.event.wait(2, 1, 0, 0, 5)
        vm.threads.clear()
        tev_direct = vm.spawn_thread(
            name='ev_to_direct', entry=ev_wait_va, arg0=2, arg1=1, arg2=0, arg3=0, arg4=5,
        )
        vm.run_preemptive_scheduler(stop_predicate=lambda: tev_direct['done'], el0_irq_prob=0.0)
        direct_timeout_x0 = tev_direct['regs'][vm._a64.UC_ARM64_REG_X0]

        clrex_total = vm.total_clrex_executed
        del vm
        gc.collect()

        expected_timeout_u64 = (-50) & 0xFFFFFFFFFFFFFFFF
        if (event_timeout_rc != expected_timeout_u64
                or direct_timeout_x0 != expected_timeout_u64
                or event_timeout_out != 0):
            raise AssertionError(
                f'rtos.event.wait timeout X0 reload failed: guest_rc={event_timeout_rc:#x} '
                f'direct_x0={direct_timeout_x0:#x} out_bits={event_timeout_out:#x}'
            )

        if lost_updates <= 0:
            raise AssertionError(
                f'Planted non-atomic RMW race was NOT caught (got {nonatomic_got}/{expected_total})!'
            )
        if atomic_got != expected_total or stlxr_retries <= 0:
            raise AssertionError(
                f'LDAXR/STLXR + CLREX check failed: atomic_got={atomic_got}/{expected_total}, '
                f'stlxr_retries={stlxr_retries} (must be >0 proving mid-CAS CLREX preemption!)'
            )
        if broken_lock_torn_reads <= 0:
            raise AssertionError('Planted broken-lock multi-word torn-read race was NOT caught!')
        if safe_lock_torn_reads != 0 or safe_lock_contentions <= 0:
            raise AssertionError(
                f'Protected multi-word mutex check failed: torn={safe_lock_torn_reads}, '
                f'contentions={safe_lock_contentions}'
            )
        return {
            'passed': True,
            'expected_increments': expected_total,
            'planted_nonatomic_counter': nonatomic_got,
            'planted_nonatomic_lost_updates': lost_updates,
            'atomic_ldaxr_stlxr_counter': atomic_got,
            'clrex_induced_stlxr_retries': stlxr_retries,
            'planted_broken_lock_torn_reads': broken_lock_torn_reads,
            'mutex_protected_torn_reads': safe_lock_torn_reads,
            'mutex_contentions_observed': safe_lock_contentions,
            'event_wait_timeout_rc': event_timeout_rc,
            'total_clrex_executed': clrex_total,
        }

    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        return _run_in(work_dir)
    with tempfile.TemporaryDirectory(prefix='fx_chaos_selftest_', dir=e2e._default_tmp_root()) as td:
        return _run_in(Path(td))


def prepare_target_chaos_bundle(artifacts: dict, work_dir: Path) -> dict:
    """Run Boot 1 once to produce persisted S_<TAG6>.0 startup journal and compiled chaos .wlm/.nor."""
    target = artifacts['target']
    prof = pp.PROFILES[target]
    tag = pp.firmware_tag(prof['sha256'])
    port_tag = pp.port_target_tag(target, prof['sha256'])

    vm1 = e2e.FullBinaryUnicornVM(artifacts)
    wlms = build_chaos_wlm_packages(target, work_dir, vm1.nor_res1_chip_off, vm1.nor_res1_orig_bytes)
    vm1.seed_card_file('A:\\FENESTRA\\BOOT.BIN', artifacts['boot_bin'])
    vm1.seed_card_file(f'A:\\FENESTRA\\PORTS\\{port_tag}.BIN', artifacts['port_bin'])
    vm1.seed_card_file(
        'A:\\FENESTRA\\LOADORD.TXT',
        b'chaos_res.wlm\nnor_mod.wlm\nchaos_el0.wlm\nel0_bad.wlm\n',
    )
    for fname in ('chaos_res.wlm', 'nor_mod.wlm', 'chaos_el0.wlm', 'el0_bad.wlm', 'PATCH.NOR'):
        vm1.seed_card_file(f'A:\\FENESTRA\\{fname}', wlms[fname])

    vm1.dispatch_system_event(vm1.port['EVT_CREATE_2ND'], step_bg=True)
    vm1._w64(vm1.port['PAGE_ROOTS'] + 2 * 8, PAGE_ARRAY_BASE)
    vm1.dispatch_system_event(vm1.port['EVT_APP_READY'], step_bg=True)

    p_fenestra = vm1.call_va(vm1.prof['functions']['camera.menu.page.get'], 2, 0x7000)
    desc_va = vm1._r64(p_fenestra + 80)
    rows_va = vm1._r64(desc_va + 16)
    evts_va = vm1._r64(desc_va + 24)
    cnt = vm1._r16(desc_va + 32)
    enable_cb = 0
    for r_i in range(cnt):
        if vm1._r32(rows_va + r_i * 44 + 24) == 0x7FF5:
            h_va = vm1._r64(evts_va + r_i * 8)
            for h_i in range(24):
                ev = vm1._r32(h_va + h_i * 32)
                cb = vm1._r64(h_va + h_i * 32 + 8)
                if ev in (0x3FD, 0x3FE, 0x3CA, 0x3F2):
                    break
                if cb >= DDR_MIN:
                    enable_cb = cb
                    break
    if not enable_cb:
        raise AssertionError(f'{target}: failed to locate Enable row 0x7ff5 callback on Boot 1')
    vm1.call_va(enable_cb, 0)
    vm1.step_all_bg_tasks(rounds=4)
    vm1.dispatch_system_event(vm1.port['EVT_SHUTDOWN'], step_bg=True)

    # Pre-seed Virtual NVM A/B slots (.0 valid gen 1, .1 corrupt CRC gen 2) on compact replay block
    bid0, bid0_ram, bid0_sz = min(vm1.info['nvm_guard']['replay_blocks'], key=lambda r: r[2])
    app_sha_raw = bytes.fromhex(prof['sha256'])
    replay_payload = (b'CHAOS_GEN01_OK!!' * ((bid0_sz // 16) + 1))[:bid0_sz]

    def _pack_fnvm(block_id: int, gen: int, payload: bytes, *, corrupt: bool = False) -> bytes:
        hdr_p = struct.pack('<4s3I32sQ2I', b'FNVM', 1, 72, 0, app_sha_raw, gen, block_id, len(payload))
        crc = zlib.crc32(payload, zlib.crc32(hdr_p)) & 0xFFFFFFFF
        if corrupt:
            crc ^= 0x55AA55AA
        return hdr_p + struct.pack('<2I', crc, 0) + payload

    nvm_dir = f'A:\\FENESTRA\\NVM\\{tag}'
    nvm_b0_base = f'{nvm_dir}\\B_{bid0:02X}' if bid0 <= 0xFF else f'{nvm_dir}\\B_{bid0:03X}'
    card_files = dict(vm1.card_files)
    del vm1
    gc.collect()

    card_files[f'{nvm_b0_base}.0'] = _pack_fnvm(bid0, 1, replay_payload, corrupt=False)
    card_files[f'{nvm_b0_base}.1'] = _pack_fnvm(bid0, 2, b'\xEE' * bid0_sz, corrupt=True)
    return {
        'card_files': card_files,
        'wlms': wlms,
        'bid0': bid0,
        'bid0_ram': bid0_ram,
        'bid0_sz': bid0_sz,
        'nvm_b0_base': nvm_b0_base,
        'replay_payload': replay_payload,
    }


def _find_row_cb(vm: PreemptiveChaosUnicornVM, page_va: int, row_id: int) -> int:
    if not page_va or page_va < DDR_MIN:
        return 0
    desc_va = vm._r64(page_va + 80)
    if not desc_va:
        return 0
    rows_va = vm._r64(desc_va + 16)
    evts_va = vm._r64(desc_va + 24)
    cnt = vm._r16(desc_va + 32)
    for r_i in range(min(cnt, 64)):
        if vm._r32(rows_va + r_i * 44 + 24) == row_id:
            handlers_va = vm._r64(evts_va + r_i * 8)
            for h_i in range(24):
                ev = vm._r32(handlers_va + h_i * 32 + 0)
                cb = vm._r64(handlers_va + h_i * 32 + 8)
                if ev in (0x3FD, 0x3FE, 0x3CA, 0x3F2):
                    break
                if cb >= DDR_MIN:
                    return cb
    return 0


def run_chaos_seed(artifacts: dict, bundle: dict, seed: int) -> dict:
    """Execute one full-binary preemptive multi-thread chaos & SHUTDOWN_CANCEL thrash seed."""
    t0 = time.monotonic()
    target = artifacts['target']
    prof = pp.PROFILES[target]
    tag = pp.firmware_tag(prof['sha256'])
    vm = PreemptiveChaosUnicornVM(artifacts, seed=seed, quanta_range=(17, 257))
    for cpath, cbytes in bundle['card_files'].items():
        vm.seed_card_file(cpath, cbytes)

    # Boot 2 cold boot under preemptive scheduling!
    msg_boot_va = CHAOS_SCRATCH_VA + 0x0000
    msg_cancel_va = CHAOS_SCRATCH_VA + 0x0100

    def _prep_msg(va: int, event_id: int) -> int:
        vm.uc.mem_write(va, b'\x00' * 64)
        vm._w32(va + 32, event_id)
        return va

    sysc_t = vm.spawn_thread(
        name='sysc',
        entry=vm.boot_site,
        arg0=_prep_msg(msg_boot_va, vm.port['EVT_CREATE_2ND']),
        arg1=0,
    )
    vm.run_preemptive_scheduler(stop_predicate=lambda: sysc_t['done'], max_quanta=200_000, el0_irq_prob=0.25)

    boot_phase = vm._r32(CONTROL_ADDR + 0)
    boot_gate = vm._r32(CONTROL_ADDR + 4)
    port_state_va = vm._r64(CONTROL_ADDR + 8)
    boot_stage = vm._r32(CONTROL_ADDR + 20)
    boot_result = vm._r32(CONTROL_ADDR + 24)
    if (boot_phase != 4 or boot_stage != e2e.FX_BOOT_STAGE_COMPLETE
            or boot_result != e2e.FX_OK or not (boot_gate & e2e.FX_BOOT_GATE_COMMITTED)):
        raise AssertionError(
            f'{target} seed={seed}: preemptive cold boot failed: phase={boot_phase} '
            f'stage={boot_stage} res={boot_result} gate={boot_gate:#x}'
        )

    # Stock GUI publishes PAGE_ROOTS[2] -> EVT_APP_READY under preemption
    vm._w64(vm.port['PAGE_ROOTS'] + 2 * 8, PAGE_ARRAY_BASE)
    vm.reset_thread_call(sysc_t, vm.boot_site, _prep_msg(msg_boot_va, vm.port['EVT_APP_READY']), 0)
    # Step until EVT_APP_READY completes AND chaos_res.wlm publishes CHAOS_SHM_VA ready == 1
    vm.run_preemptive_scheduler(
        stop_predicate=lambda: sysc_t['done'] and vm._r32(CHAOS_SHM_VA + 4) == 1,
        max_quanta=80_000,
        el0_irq_prob=0.35,
    )
    if vm._r32(CHAOS_SHM_VA + 0) != CHAOS_SHM_MAGIC:
        raise AssertionError(f'{target} seed={seed}: chaos_res.wlm failed to publish mailbox!')

    # Locate relocated Port & Core exports and route sites (v4 Thin Port places shared runtime in BOOT.BIN)
    gate0_target = vm._r64(ARENA_ADDRESS + 16)
    port_table = artifacts['port_table']
    core_table = artifacts['core_table']
    relocated_port_base = gate0_target - port_table['fx_card_port_gate_0'][0]
    port_hdr = e2e.bcf.HEADER.unpack_from(artifacts['port_bin'])
    hashes_off, iat_off = port_hdr[12], port_hdr[13]
    first_hash = struct.unpack_from('<Q', artifacts['port_bin'], hashes_off)[0]
    first_sym = next(nm for nm, hx in artifacts['core_report']['exports'].items() if int(hx, 16) == first_hash)
    relocated_core_base = vm._r64(relocated_port_base + iat_off) - core_table[first_sym][0]

    def _resolve_fn(sym: str) -> int:
        if sym in core_table:
            return relocated_core_base + core_table[sym][0]
        return relocated_port_base + port_table[sym][0]

    fn_flush_owner = _resolve_fn('fx_native_ui_flush_owner')
    fn_page_opened = _resolve_fn('fx_port_page_opened')

    menu_page_site = vm.prof['functions']['camera.menu.page.get']
    menu_text_site = vm.prof['functions']['camera.menu.text.get']
    nor_ptr_site = vm.info['resource']['site']
    nvm_write_site = vm.info['nvm_guard']['write_block_site']
    nvm_read_site = vm.info['nvm_guard']['read_block_site']
    nvm_erase_site = vm.info['nvm_guard']['erase_block_site']
    ptp_routes = {r['symbol']: r['site'] for r in vm.info['routes']}
    ptp_lookup_site = next(s for sym, s in ptp_routes.items() if sym.endswith('ptp_lookup'))

    # Spawn the 3 concurrent ABI-2 Native Resident worker threads (Producer + 2 Consumers)
    prod_fn = vm._r64(CHAOS_SHM_VA + 16)
    cons0_fn = vm._r64(CHAOS_SHM_VA + 24)
    cons1_fn = vm._r64(CHAOS_SHM_VA + 32)
    res_prod_t = vm.spawn_thread(name='res_prod', entry=prod_fn, arg0=CHAOS_SHM_VA, is_bg=True)
    res_c0_t = vm.spawn_thread(name='res_cons0', entry=cons0_fn, arg0=CHAOS_SHM_VA, is_bg=True)
    res_c1_t = vm.spawn_thread(name='res_cons1', entry=cons1_fn, arg0=CHAOS_SHM_VA, is_bg=True)

    # Coroutine-driven concurrent stock RTOS threads: GUI, PTP, NVM/NOR
    chaos_stop_drivers = [False]
    warmup_done = [False]
    post_warmup_alloc_baseline = [0]
    gui_ops_done = [0]
    ptp_ops_done = [0]
    nvm_nor_ops_done = [0]
    scene_draws_done = [0]

    # Pre-populate GUI / PTP / NVM scratch slots in CHAOS_SCRATCH_VA
    out_txt_ptr = CHAOS_SCRATCH_VA + 0x0200
    out_txt_len = CHAOS_SCRATCH_VA + 0x0208
    ptp_req_q_va = CHAOS_SCRATCH_VA + 0x0400
    bid0 = bundle['bid0']
    bid0_sz = bundle['bid0_sz']
    wbuf_va = NVM_SCRATCH_BASE
    rbuf_va = NVM_SCRATCH_BASE + 0x00200000

    def _make_coroutine_driver(name: str, gen_factory):
        gen_holder: list = []

        def _advance(t: dict, ret_x0: int) -> None:
            try:
                nxt = gen_holder[0].send(ret_x0)
            except StopIteration:
                t['done'] = True
                return
            fn_va, args, sleep_ms = nxt
            if sleep_ms > 0:
                t['sleep_until_ticks'] = vm.virtual_ticks + sleep_ms * (CNTFRQ_HZ // 1000)
            vm.reset_thread_call(t, fn_va, *args)

        gen = gen_factory()
        first_fn, first_args, _ = next(gen)
        gen_holder.append(gen)
        return vm.spawn_thread(
            name=name, entry=first_fn,
            arg0=first_args[0] if len(first_args) > 0 else 0,
            arg1=first_args[1] if len(first_args) > 1 else 0,
            arg2=first_args[2] if len(first_args) > 2 else 0,
            arg3=first_args[3] if len(first_args) > 3 else 0,
            on_halt=_advance,
        )

    def _gui_generator():
        p_fenestra = yield (menu_page_site, (2, 0x7000), 0)
        p_wonder = yield (menu_page_site, (2, 0x7001), 0)
        if p_wonder:
            yield (fn_page_opened, (p_wonder,), 0)
        p_v2_mod = yield (menu_page_site, (2, 0x7100), 0)
        if p_v2_mod:
            # Attach per-page scene surface at page + 32 so per-page FX_SCENE_SUBMIT attaches!
            vm._w64(p_v2_mod + 32, vm.page_scene_surface_va)
            vm.current_gui_page = p_v2_mod
            yield (fn_page_opened, (p_v2_mod,), 0)

        mgr_cb = _find_row_cb(vm, p_fenestra, 0x7FF4)
        if mgr_cb:
            yield (mgr_cb, (0,), 0)
        p_mgr = yield (menu_page_site, (2, 0x704A), 0)
        if not p_mgr:
            raise AssertionError(f'{target} seed={seed}: Module Manager 0x704a failed to open!')

        about_cb = _find_row_cb(vm, p_fenestra, 0x7FFC)
        if about_cb:
            yield (about_cb, (0,), 0)
        p_about = yield (menu_page_site, (2, 0x7002), 0)
        p_reader = yield (menu_page_site, (2, 0x7003), 0)
        vm._reader_page_va = p_reader
        if p_about and p_reader:
            vm._w64(p_reader + 24, vm.modal_surface_va)
            lic_cb = _find_row_cb(vm, p_about, 0x7FE2)
            if lic_cb:
                yield (lic_cb, (0,), 0)
            about_scan = bytes(vm.uc.mem_read(p_about, 0x38000))
            doc_off = about_scan.find(b'PolyForm Noncommercial')
            if doc_off >= 8200:
                vm._about_work_va = p_about + doc_off - 8200

        cycle = 0
        while not chaos_stop_drivers[0]:
            cycle += 1
            if p_v2_mod:
                vm.current_gui_page = p_v2_mod
                yield (fn_page_opened, (p_v2_mod,), 1)
                owner0_ptr = vm._r64(p_v2_mod + 80)  # exercise flush_owner if ui bound
                if owner0_ptr:
                    # Also read module text via menu_text veneer
                    yield (menu_text_site, (0, 0x7900, out_txt_ptr, out_txt_len), 0)
                # Drive real fxi_native_display_draw on any attached scene object!
                for obj_va in list(vm.attached_scene_objects):
                    draw_fn = vm._r64(obj_va + 0x48)
                    if draw_fn >= DDR_MIN:
                        yield (draw_fn, (obj_va, 0), 0)
                        scene_draws_done[0] += 1

            if p_reader:
                vm.current_gui_page = p_reader
                rdr_cbs = vm._r64(p_reader + 40)
                open_cb = vm._r64(rdr_cbs + 0)
                close_cb = vm._r64(rdr_cbs + 8)
                next_cb = _find_row_cb(vm, p_reader, 0x7FE7)
                prev_cb = _find_row_cb(vm, p_reader, 0x7FE6)
                if cycle == 1 and (seed % 3) == 0:
                    vm.fail_next_text_measure = True
                if open_cb:
                    yield (open_cb, (p_reader,), 0)
                if next_cb:
                    yield (next_cb, (0,), 0)
                if prev_cb:
                    yield (prev_cb, (0,), 0)
                rdr_desc = vm._r64(p_reader + 80)
                rdr_hdr = vm._r64(rdr_desc + 8) if rdr_desc else 0
                rdr_tid = vm._r32(rdr_hdr + 0x44) if rdr_hdr else 0
                if rdr_tid:
                    yield (menu_text_site, (0, rdr_tid, out_txt_ptr, out_txt_len), 0)
                if close_cb:
                    yield (close_cb, (p_reader,), 1)

            vm.current_gui_page = p_fenestra
            yield (fn_page_opened, (p_fenestra,), 1)
            gui_ops_done[0] += 1
            if cycle == 1 and not warmup_done[0]:
                warmup_done[0] = True
                post_warmup_alloc_baseline[0] = len(vm.live_allocs)
        vm.current_gui_page = 0

    def _ptp_generator():
        p_fenestra = yield (menu_page_site, (2, 0x7000), 0)
        usb_cb = _find_row_cb(vm, p_fenestra, 0x7FF7)
        if usb_cb:
            yield (usb_cb, (0,), 0)
        desc_hello = yield (ptp_lookup_site, (e2e.FX_PTP_HELLO,), 0)
        desc_submit = yield (ptp_lookup_site, (e2e.FX_PTP_SUBMIT,), 0)
        desc_fetch = yield (ptp_lookup_site, (e2e.FX_PTP_FETCH,), 0)
        desc_ctrl = yield (ptp_lookup_site, (e2e.FX_PTP_CONTROL,), 0)
        exec_hello = vm._r64(desc_hello + 48)
        exec_submit = vm._r64(desc_submit + 48)
        exec_fetch = vm._r64(desc_fetch + 48)
        exec_ctrl = vm._r64(desc_ctrl + 48)

        session_id = 0
        req_id = 0
        consec_hello_busy = 0
        while not chaos_stop_drivers[0]:
            if session_id == 0:
                vm.ptp_tx_payloads.clear()
                vm.uc.mem_write(ptp_req_q_va, struct.pack('<IHHI', 12, 1, e2e.FX_PTP_HELLO, 1))
                yield (exec_hello, (desc_hello, ptp_req_q_va), 1)
                if vm.ptp_last_resp_code == 0x2001 and vm.ptp_tx_payloads and len(vm.ptp_tx_payloads[-1]) == 64:
                    session_id = struct.unpack_from('<Q', vm.ptp_tx_payloads[-1], 8)[0]
                    consec_hello_busy = 0
                elif usb_cb:
                    consec_hello_busy += 1
                    # Retry transient p->locked contention before toggling usb_cb (which turns OFF if already ON!)
                    if consec_hello_busy >= 6:
                        consec_hello_busy = 0
                        yield (usb_cb, (0,), 2)
                    continue
                else:
                    continue

            req_id += 1
            op = (e2e.FX_PTP_STATUS, e2e.FX_PTP_ECHO, e2e.FX_PTP_IDENTITY)[req_id % 3]
            payload = b'CHAOS_PTP_PING!' if op == e2e.FX_PTP_ECHO else b''
            frame = bytearray(32 + len(payload))
            struct.pack_into('<4sHHQIIII', frame, 0, b'FXP2', 2, op, session_id, req_id, len(payload), 0, 0)
            frame[32:] = payload
            struct.pack_into('<I', frame, 28, zlib.crc32(frame) & 0xFFFFFFFF)
            vm.uc.mem_write(vm.ptp_payload_addr, bytes(frame))
            tx_id = 500 + req_id
            vm.uc.mem_write(ptp_req_q_va, struct.pack('<IHHI', 12, 1, e2e.FX_PTP_SUBMIT, tx_id))
            vm.uc.mem_write(vm.ptp_incoming_addr, struct.pack('<IHHI', 12 + len(frame), 2, e2e.FX_PTP_SUBMIT, tx_id))
            yield (exec_submit, (desc_submit, ptp_req_q_va), 2)
            if vm.ptp_last_resp_code != 0x2001:
                session_id = 0
                continue

            # Poll CONTROL (JOB_STATUS = 1) concurrently
            ctrl_q = struct.pack('<IHHIQIII', 32, 1, e2e.FX_PTP_CONTROL, tx_id + 1, session_id, 1, req_id, 0)
            vm.uc.mem_write(ptp_req_q_va, ctrl_q)
            yield (exec_ctrl, (desc_ctrl, ptp_req_q_va), 2)

            vm.ptp_tx_payloads.clear()
            fetch_q = struct.pack('<IHHIQIII', 32, 1, e2e.FX_PTP_FETCH, tx_id + 2, session_id, req_id, 0, 1056)
            vm.uc.mem_write(ptp_req_q_va, fetch_q)
            yield (exec_fetch, (desc_fetch, ptp_req_q_va), 2)
            if vm.ptp_last_resp_code == 0x2001 and vm.ptp_tx_payloads:
                resp = vm.ptp_tx_payloads[-1]
                st_w = struct.unpack_from('<I', resp, 24)[0]
                r_len = struct.unpack_from('<I', resp, 20)[0]
                if st_w == (0x80000000 | e2e.FX_PTP_OK):
                    if op == e2e.FX_PTP_ECHO and resp[32:32 + r_len] != payload:
                        raise AssertionError(f'{target} seed={seed}: PTP ECHO payload torn/corrupted!')
                    ptp_ops_done[0] += 1
            else:
                session_id = 0

    def _nvm_nor_generator():
        step = 0
        while not chaos_stop_drivers[0]:
            step += 1
            # 1. Verify live .nor resource 1 pointer never returns torn bytes
            ptr = yield (nor_ptr_site, (1,), 1)
            if not ptr:
                raise AssertionError(f'{target} seed={seed}: nor_ptr_site(1) returned NULL!')
            got_nor = bytes(vm.uc.mem_read(ptr, 16))
            if got_nor not in (bundle['wlms']['nor_replacement'], vm.nor_res1_orig_bytes):
                raise AssertionError(f'{target} seed={seed}: torn .nor bytes {got_nor!r}!')

            # 2. Exercise live Virtual NVM write -> read -> periodic erase/re-write
            pat = (f'CHAOS_S{seed:03d}_{step:04d}!'.encode('ascii') * ((bid0_sz // 16) + 1))[:bid0_sz]
            vm.uc.mem_write(wbuf_va, pat)
            w_rc = (yield (nvm_write_site, (bid0, wbuf_va, bid0_sz), 1)) & 0xFFFFFFFF
            r_rc = (yield (nvm_read_site, (bid0, rbuf_va, bid0_sz), 1)) & 0xFFFFFFFF
            if w_rc != 1 or r_rc != 1:
                raise AssertionError(f'{target} seed={seed}: Virtual NVM write/read failed ({w_rc}, {r_rc})!')
            if bytes(vm.uc.mem_read(rbuf_va, bid0_sz)) != pat:
                raise AssertionError(f'{target} seed={seed}: Virtual NVM readback torn under preemption!')
            if (step % 4) == 0:
                e_rc = (yield (nvm_erase_site, (bid0,), 0)) & 0xFFFFFFFF
                if e_rc != 1:
                    raise AssertionError(f'{target} seed={seed}: Virtual NVM erase failed ({e_rc})!')
                yield (nvm_write_site, (bid0, wbuf_va, bid0_sz), 1)
            if vm.chaos_faults_armed and (step % 2) == 0:
                # Advance virtual timer past 300ms Virtual NVM debounce so loader flushes to SD card mid-chaos!
                vm.virtual_ticks += (CNTFRQ_HZ // 2)
            nvm_nor_ops_done[0] += 1

    gui_t = _make_coroutine_driver('gui', _gui_generator)
    ptp_t = _make_coroutine_driver('ptp', _ptp_generator)
    nvm_t = _make_coroutine_driver('nvm_nor', _nvm_nor_generator)
    _ = fn_flush_owner

    # Phase A: Warmup + Active Concurrent Chaos Window (with deterministic OOM & Card I/O spikes)
    # ChaosResMailbox layout: <4I 4Q 12I> -> published_frames is at byte offset +48!
    vm.run_preemptive_scheduler(
        stop_predicate=lambda: warmup_done[0] and vm._r32(CHAOS_SHM_VA + 48) >= 2 and ptp_ops_done[0] >= 1,
        max_quanta=90_000,
        el0_irq_prob=0.35,
    )

    # Enable deterministic transient OOM & Card I/O fault spikes on fault-injection seeds!
    inject_card_io_this_seed = (seed % 4) == 3
    vm.chaos_faults_armed = True
    vm.oom_prob = 0.04 if (seed % 2 == 1) else 0.015
    vm.card_io_err_prob = 0.06 if inject_card_io_this_seed else 0.0

    target_gui_ops = gui_ops_done[0] + vm.rng.randint(2, 4)
    target_nvm_ops = nvm_nor_ops_done[0] + vm.rng.randint(3, 6)
    vm.run_preemptive_scheduler(
        stop_predicate=lambda: gui_ops_done[0] >= target_gui_ops and nvm_nor_ops_done[0] >= target_nvm_ops,
        max_quanta=90_000,
        el0_irq_prob=0.35,
    )

    # Phase B: Rapid SHUTDOWN -> mid-stop concurrent SHUTDOWN_CANCEL -> Resume & Active Window!
    # Start EVT_SHUTDOWN on sysc_t, run a short randomized number of quanta (30..240) so sysc_t
    # and/or loader are genuinely mid-shutdown, then concurrently dispatch EVT_SHUTDOWN_CANCEL!
    vm.reset_thread_call(sysc_t, vm.boot_site, _prep_msg(msg_boot_va, vm.port['EVT_SHUTDOWN']), 0)
    mid_stop_quanta = vm.rng.randint(25, 220)
    q_before = vm.total_quanta_executed
    vm.run_preemptive_scheduler(
        stop_predicate=lambda: sysc_t['done'] or (vm.total_quanta_executed - q_before) >= mid_stop_quanta,
        max_quanta=mid_stop_quanta + 16,
        el0_irq_prob=0.35,
    )
    cancel_t = vm.spawn_thread(
        name='sysc_cancel',
        entry=vm.boot_site,
        arg0=_prep_msg(msg_cancel_va, vm.port['EVT_SHUTDOWN_CANCEL']),
        arg1=0,
    )
    vm.run_preemptive_scheduler(
        stop_predicate=lambda: sysc_t['done'] and cancel_t['done'],
        max_quanta=60_000,
        el0_irq_prob=0.35,
    )

    # Post-cancel active window: run GUI, PTP, NVM/NOR, and any still-active modules concurrently
    post_cancel_gui_goal = gui_ops_done[0] + 1
    post_cancel_nvm_goal = nvm_nor_ops_done[0] + 2
    vm.run_preemptive_scheduler(
        stop_predicate=lambda: gui_ops_done[0] >= post_cancel_gui_goal and nvm_nor_ops_done[0] >= post_cancel_nvm_goal,
        max_quanta=60_000,
        el0_irq_prob=0.35,
    )

    # Optional second SHUTDOWN -> SHUTDOWN_CANCEL double-thrash on every 3rd seed!
    if (seed % 3) == 2:
        vm.reset_thread_call(sysc_t, vm.boot_site, _prep_msg(msg_boot_va, vm.port['EVT_SHUTDOWN']), 0)
        q_b2 = vm.total_quanta_executed
        thrash_q = vm.rng.randint(15, 110)
        vm.run_preemptive_scheduler(
            stop_predicate=lambda: sysc_t['done'] or (vm.total_quanta_executed - q_b2) >= thrash_q,
            max_quanta=thrash_q + 16,
            el0_irq_prob=0.35,
        )
        vm.reset_thread_call(cancel_t, vm.boot_site, _prep_msg(msg_cancel_va, vm.port['EVT_SHUTDOWN_CANCEL']), 0)
        vm.run_preemptive_scheduler(
            stop_predicate=lambda: sysc_t['done'] and cancel_t['done'],
            max_quanta=60_000,
            el0_irq_prob=0.35,
        )

    # Quiesce external driver generators cleanly before final deterministic SHUTDOWN verification
    vm.chaos_faults_armed = False
    vm.oom_prob = 0.0
    vm.card_io_err_prob = 0.0
    chaos_stop_drivers[0] = True
    vm.run_preemptive_scheduler(
        stop_predicate=lambda: gui_t['done'] and ptp_t['done'] and nvm_t['done'],
        max_quanta=60_000,
        el0_irq_prob=0.25,
    )

    # Verify Module Manager page (0x704a) resumed cleanly after SHUTDOWN_CANCEL!
    chk_t = vm.spawn_thread(name='verify_mgr', entry=menu_page_site, arg0=2, arg1=0x704A)
    vm.run_preemptive_scheduler(stop_predicate=lambda: chk_t['done'], max_quanta=10_000, el0_irq_prob=0.0)
    p_mgr_resumed = chk_t['regs'][vm._a64.UC_ARM64_REG_X0]
    if not p_mgr_resumed:
        raise AssertionError(f'{target} seed={seed}: Module Manager 0x704a zombie/unresumed after SHUTDOWN_CANCEL!')

    # Verify SHUTDOWN_CANCEL did not poison startup->journal.error with FX_TIMEOUT (7)
    if 'fx_port_core_startup' in core_table or 'fx_port_core_startup' in port_table:
        fn_core_startup = _resolve_fn('fx_port_core_startup')
        vm.reset_thread_call(chk_t, fn_core_startup, port_state_va)
        vm.run_preemptive_scheduler(stop_predicate=lambda: chk_t['done'], max_quanta=5_000, el0_irq_prob=0.0)
        startup_va = chk_t['regs'][vm._a64.UC_ARM64_REG_X0]
        if startup_va >= DDR_MIN and vm._r32(startup_va + 32) == 7:
            raise AssertionError(
                f'{target} seed={seed}: startup->journal.error poisoned with FX_TIMEOUT (7) after SHUTDOWN_CANCEL!'
            )

    # Stamp a final deterministic Virtual NVM block payload right before final SHUTDOWN
    final_nvm_payload = (f'FINAL_SD_S{seed:05d}!'.encode('ascii') * ((bid0_sz // 16) + 1))[:bid0_sz]
    vm.uc.mem_write(wbuf_va, final_nvm_payload)
    vm.reset_thread_call(chk_t, nvm_write_site, bid0, wbuf_va, bid0_sz)
    vm.run_preemptive_scheduler(stop_predicate=lambda: chk_t['done'], max_quanta=10_000, el0_irq_prob=0.0)

    # Phase C: Final Full SHUTDOWN -> Resident/Worker quiescence, Virtual NVM flush, .nor revoke!
    vm.reset_thread_call(sysc_t, vm.boot_site, _prep_msg(msg_boot_va, vm.port['EVT_SHUTDOWN']), 0)
    vm.run_preemptive_scheduler(
        stop_predicate=lambda: (
            sysc_t['done'] and res_prod_t['done'] and res_c0_t['done'] and res_c1_t['done']
        ),
        max_quanta=100_000,
        el0_irq_prob=0.25,
    )

    # Give loader 1 extra wakeup pass if needed to finalize post-worker cleanup
    q_tail = vm.total_quanta_executed
    vm.run_preemptive_scheduler(
        stop_predicate=lambda: (vm.total_quanta_executed - q_tail) >= 80,
        max_quanta=120,
        el0_irq_prob=0.0,
    )

    # --- Post-Seed Strict Invariant Audit ---
    # 1. Zero internal NOR NVM writes
    if vm.internal_nor_nvm_writes != 0:
        raise AssertionError(f'{target} seed={seed}: leaked {vm.internal_nor_nvm_writes} writes to internal NOR!')

    # 2. Zero ABI-2 Resident / FxFrameBroker corruption, duplicate-release, or ordering errors
    mb_fields = struct.unpack_from('<4I4Q12I', bytes(vm.uc.mem_read(CHAOS_SHM_VA, 96)))
    (
        pub_frames, acq_latest, acq_ordered, churn_cycles,
        ui_updates, doc_commits, scene_submits,
        corrupt_errs, stale_rel_errs, order_errs,
        quiesce_ok, notify_calls,
    ) = mb_fields[8:]
    if (corrupt_errs != 0 or stale_rel_errs != 0 or order_errs != 0
            or quiesce_ok != 1 or notify_calls < 2 or doc_commits < 1 or scene_submits < 1):
        raise AssertionError(
            f'{target} seed={seed}: FxFrameBroker/Resident invariant violation: '
            f'corrupt={corrupt_errs} stale_rel={stale_rel_errs} order={order_errs} '
            f'quiesce_ok={quiesce_ok} notify_calls={notify_calls} '
            f'doc_commits={doc_commits} scene_submits={scene_submits}'
        )

    # 3. .nor pointer override MUST be cleanly revoked on final SHUTDOWN
    vm.reset_thread_call(chk_t, nor_ptr_site, 1)
    vm.run_preemptive_scheduler(stop_predicate=lambda: chk_t['done'], max_quanta=5_000, el0_irq_prob=0.0)
    post_sd_nor_ptr = chk_t['regs'][vm._a64.UC_ARM64_REG_X0]
    if post_sd_nor_ptr != vm.nor_res1_cache_va:
        raise AssertionError(
            f'{target} seed={seed}: .nor override not revoked after final SHUTDOWN '
            f'({post_sd_nor_ptr:#x} != {vm.nor_res1_cache_va:#x})'
        )

    # 4 & 5. Query live fx_card_port_nvm_status(0): either clean Virtual NVM flush (VIRTUAL=2)
    # or fail-closed VOLATILE=1 when an injected Card I/O fault hit Virtual NVM / startup journal!
    fn_nvm_status = _resolve_fn('fx_card_port_nvm_status')
    vm.reset_thread_call(chk_t, fn_nvm_status, 0)
    vm.run_preemptive_scheduler(stop_predicate=lambda: chk_t['done'], max_quanta=5_000, el0_irq_prob=0.0)
    nvm_status = chk_t['regs'][vm._a64.UC_ARM64_REG_X0] & 0xFFFFFFFF

    flg_present = f'A:\\FENESTRA\\B_{tag}.FLG' in vm.card_files
    nvm_b0_base = bundle['nvm_b0_base']
    s0 = vm.card_files.get(f'{nvm_b0_base}.0', b'')
    s1 = vm.card_files.get(f'{nvm_b0_base}.1', b'')
    nvm_flushed = final_nvm_payload in (s0[72:], s1[72:])
    if vm.injected_card_io_errors == 0:
        if flg_present:
            raise AssertionError(f'{target} seed={seed}: B_{tag}.FLG not unlinked on clean SHUTDOWN!')
        if not nvm_flushed or nvm_status != 2:
            raise AssertionError(
                f'{target} seed={seed}: clean Virtual NVM flush/status failed: '
                f'flushed={nvm_flushed} status={nvm_status}'
            )
    else:
        # Under injected Card I/O error, Virtual NVM must either recover & flush (VIRTUAL=2)
        # or fail closed to VOLATILE=1 (with 0 internal NOR writes!)
        if not nvm_flushed and nvm_status != 1:
            raise AssertionError(
                f'{target} seed={seed}: unrecovered Virtual NVM flush did not fail closed to VOLATILE (1): '
                f'status={nvm_status}'
            )

    # 6. Setup menu descriptor integrity (not corrupted or dangling)
    setup_desc_now = vm._r64(vm.setup_page_va + 80)
    if setup_desc_now != port_state_va:
        raise AssertionError(
            f'{target} seed={seed}: Setup page descriptor corrupted ({setup_desc_now:#x} != {port_state_va:#x})!'
        )

    # 7. Zero leaked temporary pool-1 load buffers, zero leaked open PrFILE2 FDs/dir-FDs, zero held locks!
    if vm.pool1_live_allocs:
        raise AssertionError(f'{target} seed={seed}: leaked pool-1 load buffers: {vm.pool1_live_allocs}')
    if vm._fds or vm._dir_fds:
        raise AssertionError(f'{target} seed={seed}: leaked open PrFILE2 handles: fds={vm._fds} dirs={vm._dir_fds}')
    if vm._mutex_owners or vm._spin_owners:
        raise AssertionError(
            f'{target} seed={seed}: leaked held locks after teardown: '
            f'mutex={vm._mutex_owners} spin={vm._spin_owners}'
        )

    # 8. Confirm EL0 gate executed real ERET/TTBR0 walks ANDchaos_el0 did not fault with -77 canary error!
    fn_mod_loaded = _resolve_fn('fx_native_module_loaded')
    str_va = CHAOS_SCRATCH_VA + 0x0700
    vm.uc.mem_write(str_va, b'el0_bad\x00')
    vm.reset_thread_call(chk_t, fn_mod_loaded, str_va)
    vm.run_preemptive_scheduler(stop_predicate=lambda: chk_t['done'], max_quanta=5_000, el0_irq_prob=0.0)
    bad_loaded = chk_t['regs'][vm._a64.UC_ARM64_REG_X0] & 0xFFFFFFFF
    if bad_loaded != 0 or vm.el0_entries_verified < 2:
        raise AssertionError(
            f'{target} seed={seed}: EL0 fault isolation/entry check failed: '
            f'bad_loaded={bad_loaded} el0_entries={vm.el0_entries_verified}'
        )

    res = {
        'seed': seed,
        'passed': True,
        'quanta_executed': vm.total_quanta_executed,
        'context_switches': vm.total_context_switches,
        'clrex_executed': vm.total_clrex_executed,
        'el0_eret_entries': vm.el0_entries_verified,
        'el0_irq_preemptions': vm.total_el0_irq_preemptions,
        'mutex_contentions': vm.mutex_contentions,
        'spinlock_contentions': vm.spinlock_contentions,
        'injected_oom': vm.injected_oom_count,
        'injected_card_io_errors': vm.injected_card_io_errors,
        'broker_published': pub_frames,
        'broker_acquired_latest': acq_latest,
        'broker_acquired_ordered': acq_ordered,
        'broker_sub_unsub_churn': churn_cycles,
        'v2_ui_updates': ui_updates,
        'v2_doc_commits': doc_commits,
        'scene_submits': scene_submits,
        'scene_draws': scene_draws_done[0],
        'gui_cycles': gui_ops_done[0],
        'ptp_roundtrips': ptp_ops_done[0],
        'nvm_nor_cycles': nvm_nor_ops_done[0],
        'nvm_flushed_clean': nvm_flushed,
        'nvm_final_status': nvm_status,
        'post_warmup_alloc_delta': len(vm.live_allocs) - post_warmup_alloc_baseline[0],
        'elapsed_seconds': round(time.monotonic() - t0, 3),
    }
    del vm
    gc.collect()
    return res


def _install_parallel_pie_compiler() -> None:
    """Parallelize bcf.compile_pie_sources across CPU cores without modifying frozen build scripts."""
    if getattr(e2e.bcf, '_chaos_parallel_patched', False):
        return

    def _parallel_compile_pie_sources(out, name, sources, *, defines=(), timeout=180):
        src_list = list(sources)
        if len(src_list) <= 2:
            return _orig_compile(out, name, src_list, defines=defines, timeout=timeout)

        def _compile_one(idx_src: tuple[int, object]) -> Path:
            i, source = idx_src
            obj = out / f'{name}-{i}.o'
            path = source if isinstance(source, Path) else (ROOT / source)
            rel = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else path.name
            opt_flags = ['-O2', '-fno-unroll-loops'] if rel in e2e.bcf.HOT_CORE_SOURCES else ['-Oz']
            if path.suffix == '.c':
                args = [
                    '-std=c11', *opt_flags, '-fpie', '-fvisibility=hidden',
                    '-Wall', '-Wextra', '-Werror', '-Wconversion', '-Wshadow',
                    '-DFX_FREESTANDING=1', '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only',
                    '-mstrict-align', '-fno-stack-protector', '-fno-unwind-tables',
                    '-fno-asynchronous-unwind-tables', '-ffunction-sections', '-fdata-sections',
                ]
            else:
                args = []
            e2e.bcf.run(
                'clang', '--target=aarch64-none-elf', *args, *['-D' + value for value in defines],
                '-I', ROOT / 'include', '-I', ROOT / 'src', '-I', ROOT / 'src/platform/common',
                '-I', out, '-c', path, '-o', obj, timeout=timeout,
            )
            return obj

        workers = min(16, len(src_list), os.cpu_count() or 4)
        with ThreadPoolExecutor(max_workers=workers) as ex:
            return list(ex.map(_compile_one, enumerate(src_list)))

    _orig_compile = e2e.bcf.compile_pie_sources
    e2e.bcf.compile_pie_sources = _parallel_compile_pie_sources
    e2e.bcf._chaos_parallel_patched = True


def _worker_prepare_target(args_tuple: tuple) -> tuple[str, str, float]:
    _install_parallel_pie_compiler()
    target, fw_path_str, synthetic, core_dir_str, base_tmp_str = args_tuple
    t0 = time.monotonic()
    core_dir = Path(core_dir_str)
    t_dir = Path(base_tmp_str) / f'chaos_{target}'
    if synthetic:
        arts = e2e.build_synthetic_artifacts(target, core_dir, t_dir)
    else:
        arts = e2e.build_real_rom_artifacts(target, Path(fw_path_str), core_dir, t_dir)
    bundle = prepare_target_chaos_bundle(arts, t_dir)
    arts_lite = dict(arts)
    arts_lite['rom_bytes'] = None
    pkl_path = t_dir / 'prepared_chaos_state.pkl'
    pkl_path.write_bytes(pickle.dumps({'arts_lite': arts_lite, 'bundle': bundle}))
    return target, str(pkl_path), round(time.monotonic() - t0, 3)


def _worker_run_seed_chunk(args_tuple: tuple) -> tuple[str, list[dict], float]:
    target, pkl_path_str, fw_path_str, synthetic, seed_chunk = args_tuple
    t0 = time.monotonic()
    payload = pickle.loads(Path(pkl_path_str).read_bytes())
    arts = payload['arts_lite']
    if not synthetic:
        _, rom_bytes = pp.load(target, Path(fw_path_str))
        arts['rom_bytes'] = rom_bytes
    bundle = payload['bundle']
    out = [run_chaos_seed(arts, bundle, s) for s in seed_chunk]
    return target, out, round(time.monotonic() - t0, 3)


def _assemble_target_report(target: str, pkl_path_str: str, synthetic: bool,
                            seed_results: list[dict], elapsed_s: float) -> dict:
    payload = pickle.loads(Path(pkl_path_str).read_bytes())
    arts = payload['arts_lite']
    seed_results = sorted(seed_results, key=lambda r: r['seed'])
    prof = pp.PROFILES[target]
    return {
        'target': target,
        'model': prof['model'],
        'version': prof['version'],
        'firmware_tag': pp.firmware_tag(prof['sha256']),
        'mode': 'synthetic-zero-firmware' if synthetic else 'stock-rom-binary',
        'port_bytes': len(arts['port_bin']),
        'routes_patched': len(arts['info']['routes']),
        'seeds_executed': len(seed_results),
        'seeds_passed': sum(1 for r in seed_results if r['passed']),
        'totals': {
            'quanta_executed': sum(r['quanta_executed'] for r in seed_results),
            'context_switches': sum(r['context_switches'] for r in seed_results),
            'clrex_executed': sum(r['clrex_executed'] for r in seed_results),
            'el0_eret_entries': sum(r['el0_eret_entries'] for r in seed_results),
            'el0_irq_preemptions': sum(r['el0_irq_preemptions'] for r in seed_results),
            'mutex_contentions': sum(r['mutex_contentions'] for r in seed_results),
            'spinlock_contentions': sum(r['spinlock_contentions'] for r in seed_results),
            'injected_oom': sum(r['injected_oom'] for r in seed_results),
            'injected_card_io_errors': sum(r['injected_card_io_errors'] for r in seed_results),
            'broker_published': sum(r['broker_published'] for r in seed_results),
            'broker_acquired': sum(r['broker_acquired_latest'] + r['broker_acquired_ordered'] for r in seed_results),
            'v2_ui_updates': sum(r['v2_ui_updates'] for r in seed_results),
            'v2_doc_commits': sum(r['v2_doc_commits'] for r in seed_results),
            'scene_submits': sum(r['scene_submits'] for r in seed_results),
            'scene_draws': sum(r['scene_draws'] for r in seed_results),
            'ptp_roundtrips': sum(r['ptp_roundtrips'] for r in seed_results),
            'nvm_nor_cycles': sum(r['nvm_nor_cycles'] for r in seed_results),
        },
        'max_post_warmup_alloc_delta': max((r['post_warmup_alloc_delta'] for r in seed_results), default=0),
        'elapsed_seconds': round(elapsed_s, 3),
        'seed_receipts': seed_results,
    }


def parse_seed_spec(spec: str, num_targets: int = 1) -> list[int]:
    """Parse --seeds spec: integer count '25' -> [0..24], or range '0..19' / '5-9' / '1,4,7'."""
    s = spec.strip()
    if '..' in s:
        lo, hi = s.split('..', 1)
        return list(range(int(lo), int(hi) + 1))
    if '-' in s and not s.startswith('-'):
        lo, hi = s.split('-', 1)
        return list(range(int(lo), int(hi) + 1))
    if ',' in s:
        return [int(x.strip()) for x in s.split(',') if x.strip()]
    cnt = int(s)
    if cnt <= 0:
        raise ValueError(f'seed count must be >= 1, got {cnt}')
    _ = num_targets
    return list(range(cnt))


def render_chaos_markdown(report: dict) -> str:
    st = report['planted_race_self_test']
    lines = [
        '# Fenestra v3 Preemptive Unicorn ARM64 Chaos & Race Convergence Report',
        '',
        f"- **Schema**: `{report['schema']}`",
        f"- **Execution Mode**: `{report['mode']}`",
        f"- **Physical Hardware Qualified**: `{report['physical_qualified']}` (offline ARM64 binary emulation only)",
        f"- **Targets Verified**: `{len(report['targets'])}` (`{', '.join(report['targets'])}`)",
        f"- **Total Target-Seed Runs**: `{report['summary']['total_target_seed_runs']}` (`{report['summary']['total_passed']}` PASS, `{report['summary']['total_failed']}` FAIL)",
        f"- **Instruction Quantum**: `{report['quantum_instructions'][0]}..{report['quantum_instructions'][1]}` instructions/slice + hardware `CLREX` (`0xD5033F5F`) on every context switch",
        f"- **Shared Core (`BOOT.BIN`)**: `{report['core']['boot_bytes']}` B (`core_abi_sha256={report['core']['core_abi_sha256']}`)",
        '',
        '## Planted-Race Negative & Positive Control (`--self-test`)',
        '',
        f"- **Planted Non-Atomic RMW Counter**: `{st['planted_nonatomic_counter']}/{st['expected_increments']}` (**CAUGHT** `{st['planted_nonatomic_lost_updates']}` lost updates)",
        f"- **Atomic `LDAXR`/`STLXR` Counter under `CLREX` Preemption**: `{st['atomic_ldaxr_stlxr_counter']}/{st['expected_increments']}` (`0` lost updates across `{st['clrex_induced_stlxr_retries']}` `CLREX`-induced `STLXR` retries)",
        f"- **Planted Broken-Lock Multi-Word Reader**: **CAUGHT** `{st['planted_broken_lock_torn_reads']}` torn reads vs `{st['mutex_protected_torn_reads']}` torn reads under blocking RTOS mutex (`{st['mutex_contentions_observed']}` contentions)",
        f"- **Single-Thread `rtos.event.wait(..., ticks=5)` Timeout Reload (`regs_dirty`)**: `{st['event_wait_timeout_rc']:#x}` (`-50` u64, `0` stale-`X0` leaks)",
        '',
        '## Per-Target Preemptive Chaos Matrix',
        '',
        '| Target | Tag | Seeds | Quanta / Switches | `CLREX` | EL0 `ERET` / `IRQ` (`+0x480`) | Lock/Spin Contentions | OOM / Card Faults | Broker Pub/Acq | V2 UI / Doc / Scene | PTP / NVM+NOR | Time |',
        '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|',
    ]
    for t, r in report['targets'].items():
        tot = r['totals']
        lines.append(
            f"| `{t}` | `{r['firmware_tag']}` | `{r['seeds_passed']}/{r['seeds_executed']}` | "
            f"`{tot['quanta_executed']}` / `{tot['context_switches']}` | `{tot['clrex_executed']}` | "
            f"`{tot['el0_eret_entries']}` / `{tot['el0_irq_preemptions']}` | "
            f"`{tot['mutex_contentions']}` / `{tot['spinlock_contentions']}` | "
            f"`{tot['injected_oom']}` / `{tot['injected_card_io_errors']}` | "
            f"`{tot['broker_published']}` / `{tot['broker_acquired']}` | "
            f"`{tot['v2_ui_updates']}` / `{tot['v2_doc_commits']}` / `{tot['scene_submits']}` | "
            f"`{tot['ptp_roundtrips']}` / `{tot['nvm_nor_cycles']}` | `{r['elapsed_seconds']:.2f}s` |"
        )
    lines.append('')
    return '\n'.join(lines)


def run_chaos_campaign(
    *,
    targets: list[str] | None = None,
    firmware_map: dict[str, Path] | None = None,
    synthetic: bool = False,
    seeds_per_target: list[int] | None = None,
    require_all_targets: bool = False,
    jobs: int = 1,
    work_dir: Path | None = None,
) -> dict:
    t0 = time.monotonic()
    selected = list(targets) if targets else sorted(pp.PROFILES, key=lambda k: pp.PROFILES[k].get('order', 999))
    for t in selected:
        if t not in pp.PROFILES:
            raise ValueError(f'unknown target {t!r}')
    if not synthetic:
        fw_map = firmware_map or {}
        if require_all_targets and any(t not in fw_map for t in selected):
            missing = [t for t in selected if t not in fw_map]
            raise ValueError(f'missing stock firmware images for required targets: {missing}')
        selected = [t for t in selected if t in fw_map]
        if not selected:
            raise ValueError('no firmware images supplied (pass --firmware/--firmware-dir or --synthetic)')

    base_seeds = list(seeds_per_target) if seeds_per_target is not None else list(range(20))

    def _execute_in(base_tmp: Path) -> dict:
        _install_parallel_pie_compiler()
        core_dir = base_tmp / 'core'
        core_summary = e2e.bcf.build_core(core_dir, overwrite=True)
        self_test = run_planted_race_self_test(base_tmp / 'selftest', core_dir=core_dir)

        prep_tasks = []
        target_seed_map: dict[str, list[int]] = {}
        for idx, t in enumerate(selected):
            # Offset default 0..N-1 seeds per target by idx*1000 so every (target, seed) explores distinct schedules
            t_seeds = [idx * 1000 + s for s in base_seeds] if base_seeds == list(range(len(base_seeds))) else base_seeds
            target_seed_map[t] = t_seeds
            fw_str = '' if synthetic else str((firmware_map or {})[t])
            prep_tasks.append((t, fw_str, synthetic, str(core_dir), str(base_tmp)))

        prepared_pkl: dict[str, str] = {}
        target_elapsed: dict[str, float] = {}
        prep_workers = max(1, min(jobs, len(prep_tasks), 5))
        if prep_workers == 1:
            for item in prep_tasks:
                t, pkl_s, el_s = _worker_prepare_target(item)
                prepared_pkl[t] = pkl_s
                target_elapsed[t] = el_s
        else:
            with ProcessPoolExecutor(max_workers=prep_workers) as ex:
                for t, pkl_s, el_s in ex.map(_worker_prepare_target, prep_tasks):
                    prepared_pkl[t] = pkl_s
                    target_elapsed[t] = el_s

        # Shard (target, seed_chunk) across `jobs` parallel workers
        chunk_tasks = []
        chunks_per_target = max(1, (max(1, jobs) + len(selected) - 1) // len(selected))
        for t in selected:
            t_seeds = target_seed_map[t]
            chunk_sz = max(1, (len(t_seeds) + chunks_per_target - 1) // chunks_per_target)
            fw_str = '' if synthetic else str((firmware_map or {})[t])
            for c_start in range(0, len(t_seeds), chunk_sz):
                sub = t_seeds[c_start:c_start + chunk_sz]
                chunk_tasks.append((t, prepared_pkl[t], fw_str, synthetic, sub))

        collected_seeds: dict[str, list[dict]] = {t: [] for t in selected}
        eff_jobs = max(1, min(jobs, len(chunk_tasks)))
        if eff_jobs == 1:
            for c_item in chunk_tasks:
                t, res_list, el_s = _worker_run_seed_chunk(c_item)
                collected_seeds[t].extend(res_list)
                target_elapsed[t] += el_s
        else:
            with ProcessPoolExecutor(max_workers=eff_jobs) as ex:
                futs = [ex.submit(_worker_run_seed_chunk, c_item) for c_item in chunk_tasks]
                for fut in as_completed(futs):
                    t, res_list, el_s = fut.result()
                    collected_seeds[t].extend(res_list)
                    target_elapsed[t] = round(target_elapsed[t] + el_s, 3)

        ordered_reports = {
            t: _assemble_target_report(t, prepared_pkl[t], synthetic, collected_seeds[t], target_elapsed[t])
            for t in selected
        }
        total_runs = sum(r['seeds_executed'] for r in ordered_reports.values())
        total_passed = sum(r['seeds_passed'] for r in ordered_reports.values())
        return {
            'schema': 'fenestra.preemptive-chaos-report/v1',
            'mode': 'synthetic-zero-firmware' if synthetic else 'stock-rom-binary',
            'physical_qualified': False,
            'quantum_instructions': [17, 257],
            'planted_race_self_test': self_test,
            'core': core_summary,
            'summary': {
                'targets_verified': len(ordered_reports),
                'seeds_per_target': len(base_seeds),
                'total_target_seed_runs': total_runs,
                'total_passed': total_passed,
                'total_failed': total_runs - total_passed,
                'total_quanta_executed': sum(r['totals']['quanta_executed'] for r in ordered_reports.values()),
                'total_context_switches': sum(r['totals']['context_switches'] for r in ordered_reports.values()),
                'total_clrex_executed': sum(r['totals']['clrex_executed'] for r in ordered_reports.values()),
                'total_el0_irq_preemptions': sum(r['totals']['el0_irq_preemptions'] for r in ordered_reports.values()),
                'elapsed_seconds': round(time.monotonic() - t0, 3),
            },
            'targets': ordered_reports,
        }

    if work_dir is not None:
        work_dir.mkdir(parents=True, exist_ok=True)
        return _execute_in(work_dir)
    with tempfile.TemporaryDirectory(prefix='fx_chaos_', dir=e2e._default_tmp_root()) as td:
        return _execute_in(Path(td))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description='Run Fenestra v3 instruction-quantum preemptive Unicorn ARM64 chaos & race verifier.'
    )
    ap.add_argument('--target', action='append', default=[], help='Specific target(s) to run (default: all 5).')
    ap.add_argument('--firmware', action='append', default=[], metavar='TARGET=PATH',
                    help='Stock firmware path (TARGET=PATH or auto-detected PATH; repeatable).')
    ap.add_argument('--firmware-dir', help='Directory to scan for stock firmware images by SHA-256.')
    ap.add_argument('--synthetic', action='store_true',
                    help='Run portable zero-firmware synthetic-ROM full-binary PIE build & preemptive chaos.')
    ap.add_argument('--seeds', default='20',
                    help='Seeds per target (count e.g. "25" -> 125 runs across 5 targets, or range "0..19").')
    ap.add_argument('--jobs', type=int, default=min(16, os.cpu_count() or 1),
                    help='Parallel worker processes across targets and seed chunks (default: up to 16).')
    ap.add_argument('--require-all-targets', action='store_true',
                    help='Fail closed unless all selected targets are verified.')
    ap.add_argument('--self-test', action='store_true',
                    help='Run only the planted-race negative/positive control self-test and exit.')
    ap.add_argument('--json-out', help='Write machine-readable JSON chaos report to this path.')
    ap.add_argument('--markdown-out', help='Write Markdown chaos summary report to this path.')
    args = ap.parse_args(argv)

    if args.self_test:
        res = run_planted_race_self_test()
        print(
            f"[PASS] planted-race self-test: lost_rmw={res['planted_nonatomic_lost_updates']} "
            f"stlxr_retries={res['clrex_induced_stlxr_retries']} "
            f"torn_unlocked={res['planted_broken_lock_torn_reads']} "
            f"torn_locked={res['mutex_protected_torn_reads']} "
            f"ev_timeout={res['event_wait_timeout_rc']:#x}"
        )
        return 0

    seed_list = parse_seed_spec(args.seeds)
    fw_map = {} if args.synthetic else rom_audit.resolve_firmware_inputs(args.firmware, args.firmware_dir)
    report = run_chaos_campaign(
        targets=args.target or None,
        firmware_map=fw_map,
        synthetic=args.synthetic,
        seeds_per_target=seed_list,
        require_all_targets=args.require_all_targets,
        jobs=args.jobs,
    )
    if args.json_out:
        jp = Path(args.json_out)
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8', newline='\n')
    if args.markdown_out:
        mp = Path(args.markdown_out)
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(render_chaos_markdown(report), encoding='utf-8', newline='\n')
    s = report['summary']
    print(
        f"[PASS] {report['mode']}: {s['total_passed']}/{s['total_target_seed_runs']} runs across "
        f"{s['targets_verified']} target(s), switches={s['total_context_switches']}, "
        f"clrex={s['total_clrex_executed']}, el0_irqs={s['total_el0_irq_preemptions']} "
        f"in {s['elapsed_seconds']:.2f}s"
    )
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
