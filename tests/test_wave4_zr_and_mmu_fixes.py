"""Wave-4 regressions for Core MMU PA!=VA private roots, text_regions, and ZR C1.10 port fixes.

Covers:
  1. src/native_mmu_engine.c: resolve_table_va() resolving non-identity (PA != VA)
     secondary private TTBR0_EL1 roots (mmu->roots[0..2]) on bare-metal 4-core
     AArch64 QEMU (-M virt -cpu cortex-a53 -smp 4) when live TTBR0_EL1 PA is
     unmapped as a VA and outside mmu->pool.
  2. src/text_regions.c + src/platform/zr_c110/zr_features.c:
     - fx_native_text_regions_add() retries FX_BUSY on non-freestanding host builds.
     - FxTextRegion text_region lives inside FxC110CaptureMenu (not FxZrFeatureState),
       eliminating dangling Patricia-trie UAF when zr_on_state_free() frees
       s->feature_state while shared FxCoreRuntime stays alive, and freeing
       quiesced sensor_trace / event_trace / unregistered capture without leaks.
     - Concurrent fx_c110_capture_create(), fx_c110_menu_sensor_trace_create(), and
       fx_c110_menu_event_trace_create() across 4 threads never return spurious NULL.
  3. src/platform/zr_c110/frame_debug.c + event_trace.c:
     - ARM rejects phase != FX_OBS_IDLE with FX_PTP_BUSY and resets _Atomic fields
       atomically (zero non-atomic memset over live _Atomic fields under TSan).
     - READ and RELEASE reject phase < FX_OBS_COMPLETE with FX_PTP_BUSY.
     - event_trace.c generation wraparound UINT32_MAX -> 1u keeps accepting != 0.
  4. src/platform/zr_c110/capture_hooks.c + capture_quick.c + capture_menu.c:
     - Host x86_64 compilation under -Wall -Wextra -Werror + ASan/UBSan.
     - Post-fault split-brain guard in selected() across all 13 wrappers.
     - Hardware-accurate ZR C1.10 return conventions (void hooks returning even q
       pointer, active=16u, nrmt=5u, boolean 0/1 only on picture_copy & movie_metadata).
     - NULL out and NULL binding() safety (zero NULL - modes pointer-subtraction UB).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from _native_runner import (
    asan_exec_prefix,
    default_tmp_root,
    ensure_tsan_ready,
    run_cmd,
    to_runner_path,
    tool_available,
    tsan_exec_prefix,
)

ROOT = Path(os.environ.get('FENESTRA_TEST_ROOT') or Path(__file__).resolve().parents[1]).resolve()
TMP_ROOT = default_tmp_root()


def _find_host_tool(*names: str) -> str | None:
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def _write_zr_headers(folder: Path) -> None:
    host_dir = str(ROOT / 'host')
    if host_dir not in sys.path:
        sys.path.insert(0, host_dir)
    import platform_profiles as pp

    p = pp.PROFILES['zr-c110']
    tag = pp.firmware_tag(p['sha256'])
    mod_bytes = bytes.fromhex(p['module_identity'])
    port_dict = dict(p['port'])
    lines = [
        '#ifndef FX_PLATFORM_PORT_PROFILE_H',
        '#define FX_PLATFORM_PORT_PROFILE_H',
        f'#define FX_TARGET_TAG {json.dumps(tag)}',
        f'#define FX_TARGET_MODEL {json.dumps(p["model"])}',
        f'#define FX_TARGET_VERSION {json.dumps(p["version"])}',
        '#define FX_PORT_TARGET_IDENTITY {' + ','.join(map(str, mod_bytes)) + '}',
        "#define FX_TARGET_BOOT_DRIVE 'A'",
        '#define FX_TARGET_RECORD_IDENTITY UINT32_C(0x606d6116)',
        '#define FX_PORT_DDR_MIN UINT64_C(0x1000)',
        '#define FX_PORT_DDR_MAX UINT64_C(0x7fffffffffff)',
        f'#define FX_TARGET_BOOT_FILE "FENESTRA/{pp.boot_filename(p["sha256"])}"',
        f'#define FX_TARGET_PORT_FILE "FENESTRA/PORTS/{pp.port_target_tag("zr-c110", p["sha256"])}.BIN"',
        f'#define FX_TARGET_BOOT_FLAG_PATH "A:\\\\FENESTRA\\\\B_{tag}.FLG"',
        f'#define FX_TARGET_STARTUP_SLOT0_PATH "A:\\\\FENESTRA\\\\S_{tag}.0"',
        f'#define FX_TARGET_STARTUP_SLOT1_PATH "A:\\\\FENESTRA\\\\S_{tag}.1"',
        f'#define FX_PORT_CARD_RENAME UINT64_C({p["functions"]["camera.card.rename"]:#x})',
    ]
    for k, v in sorted(port_dict.items()):
        if v >= 0x40000000:
            lines.append(f'#define FX_PORT_{k} UINT64_C({v:#x})')
        else:
            lines.append(f'#define FX_PORT_{k} {v}u')
    lines.append('#endif')
    (folder / 'platform_port_profile.h').write_text('\n'.join(lines) + '\n', encoding='ascii', newline='\n')
    (folder / 'c110_debug_identity.h').write_text(
        '#ifndef FX_C110_DEBUG_IDENTITY_H\n'
        '#define FX_C110_DEBUG_IDENTITY_H\n'
        '#include <stdint.h>\n'
        'static const uint8_t fx_c110_debug_identity[32] = {1,2,3,4};\n'
        'static const uint8_t fx_c110_debug_base[32] = {5,6,7,8};\n'
        'static const uint8_t fx_c110_debug_package[32] = {9,10,11,12};\n'
        '#endif\n',
        encoding='ascii',
        newline='\n',
    )


ZR_FEATURES_AND_FRAME_C = r"""
#define _POSIX_C_SOURCE 200809L
#include "port_state.h"
#include "fenestra_c110_observation.h"
#include "fenestra_c110_capture_menu.h"
#include "sensor_trace_native.h"
#include "event_trace_native.h"
#include "frame_sample_native.h"
#include "fenestra_ptp.h"
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern const FxPortFeatureHooks fx_zr_feature_hooks;

static FxPortState g_port_state;
static FxTextRegions g_text_regions;
static FxSharedAccounts g_accounts;
static FxStartupService g_startup;
static FxPtp g_ptp;
static _Atomic uint32_t g_live_allocs;

FxPortState *fx_port_state(void) { return &g_port_state; }
void *fx_port_allocate(uint32_t bytes) {
    void *p = calloc(1u, bytes ? bytes : 1u);
    if (p) atomic_fetch_add_explicit(&g_live_allocs, 1u, memory_order_relaxed);
    return p;
}
void fx_port_release(void *memory) {
    if (memory) {
        atomic_fetch_sub_explicit(&g_live_allocs, 1u, memory_order_relaxed);
        free(memory);
    }
}
int fx_port_menu_ui_ready(void) { return 1; }
FxNativePage *fx_port_stock_page(uint32_t group, uint32_t id) { (void)group; (void)id; return 0; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { (void)s; return &g_text_regions; }
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { (void)s; return &g_accounts; }
FxStartupService *fx_port_core_startup(FxPortState *s) { (void)s; return &g_startup; }
uint64_t fx_port_startup_token(void *s) { (void)s; return 77u; }

FxPtp *fx_c110_menu_ptp(void) { return &g_ptp; }
int fx_c110_menu_ptp_active(void) { return 1; }
int fx_c110_rtos_read_native(uint64_t a, uint32_t n, uint8_t *out, uint64_t *par) {
    (void)a;
    if (par) *par = 0u;
    memset(out, 0x5Au, n);
    return 1;
}

void fx_c110_observation_init(FxC110Observation *s) { memset(s, 0, sizeof(*s)); s->boot = 11u; }
void fx_c110_observation_cancel(uint32_t r) { (void)r; }
void fx_c110_observation_disconnect(void) {}
int fx_c110_observation_quiesced(void) { return 1; }
uint32_t fx_c110_observation_request(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *n) {
    (void)i; (void)b; (void)o; *n = 0u; return FX_PTP_OK;
}
void fx_c110_capture_menu_attach(void *p) { (void)p; }
void fx_c110_capture_stop(void) {}
int fx_c110_capture_stopped(void) { return 1; }
uint32_t fx_c110_capture_poll(void) { return 0u; }

typedef struct {
    _Atomic uint32_t *go;
    _Atomic uint32_t *ready;
    FxC110CaptureMenu *cap;
    FxSensorTrace *st;
    FxEventTrace *et;
    FxTextRegion extra_reg;
    uint64_t extra_word;
    FxResult reg_res;
} CreateWorkerArg;

static void *create_worker(void * vp) {
    CreateWorkerArg *a = (CreateWorkerArg *)vp;
    atomic_fetch_add_explicit(a->ready, 1u, memory_order_release);
    while (!atomic_load_explicit(a->go, memory_order_acquire)) sched_yield();
    a->cap = fx_c110_capture_create();
    a->st = fx_c110_menu_sensor_trace_create();
    a->et = fx_c110_menu_event_trace_create();
    a->reg_res = fx_native_text_regions_add(&g_text_regions, &a->extra_reg, &a->extra_word, sizeof(a->extra_word));
    return 0;
}

static uint64_t fake_clock(void *ctx) {
    uint64_t *t = (uint64_t *)ctx;
    return *t;
}
static int fake_read(void *ctx, uint64_t a, uint32_t n, uint8_t *out, uint64_t *par) {
    (void)ctx; (void)a;
    if (par) *par = 0u;
    memset(out, 0xA5u, n);
    return 1;
}

static _Atomic uint32_t g_frame_stop_workers;

static void *frame_observer_thread(void *vp) {
    (void)vp;
    FxSensorTraceFrame f;
    memset(&f, 0, sizeof(f));
    while (!atomic_load_explicit(&g_frame_stop_workers, memory_order_acquire)) {
        fx_c110_frame_observe(&f, UINT64_C(0x40f73370));
        (void)fx_c110_frame_quiesced();
    }
    return 0;
}

static void *frame_cancel_thread(void *vp) {
    (void)vp;
    while (!atomic_load_explicit(&g_frame_stop_workers, memory_order_acquire)) {
        fx_c110_frame_cancel(FX_OBS_HOST_STOP);
        sched_yield();
    }
    return 0;
}

int main(void) {
    memset(&g_port_state, 0, sizeof(g_port_state));
    memset(&g_text_regions, 0, sizeof(g_text_regions));
    memset(&g_accounts, 0, sizeof(g_accounts));
    memset(&g_startup, 0, sizeof(g_startup));
    fx_ptp_init(&g_ptp);
    atomic_store_explicit(&g_port_state.phase, 2u, memory_order_release);

    if (!fx_zr_feature_hooks.on_state_init(&g_port_state)) return 10;

    /* 1. 4-thread concurrent create + fx_native_text_regions_add FX_BUSY retry */
    _Atomic uint32_t go = 0u, ready = 0u;
    pthread_t th[4];
    CreateWorkerArg args[4];
    memset(args, 0, sizeof(args));
    for (int i = 0; i < 4; ++i) {
        args[i].go = &go;
        args[i].ready = &ready;
        args[i].extra_word = (uint64_t)(0x100 + i);
        if (pthread_create(&th[i], 0, create_worker, &args[i]) != 0) return 11;
    }
    while (atomic_load_explicit(&ready, memory_order_acquire) < 4u) sched_yield();
    atomic_store_explicit(&go, 1u, memory_order_release);
    for (int i = 0; i < 4; ++i) pthread_join(th[i], 0);

    FxC110CaptureMenu *cap0 = args[0].cap;
    FxSensorTrace *st0 = args[0].st;
    FxEventTrace *et0 = args[0].et;
    if (!cap0 || !st0 || !et0) return 12;
    for (int i = 0; i < 4; ++i) {
        if (args[i].cap != cap0 || args[i].st != st0 || args[i].et != et0) return 13;
        if (args[i].reg_res != FX_OK) return 14;
    }
    if (!fx_text_regions_contains(&g_text_regions, (uintptr_t)cap0, sizeof(*cap0), 0)) return 15;

    /* 2. event_trace generation wraparound UINT32_MAX -> 1u */
    uint64_t now_ticks = 1000u;
    FxObservationIO io = {
        .context = &now_ticks,
        .clock = fake_clock,
        .read = fake_read,
        .frequency = 1000000u,
        .boot = 11u,
        .activation = 77u,
        .connection = 1u,
        .max_read_bytes = 512u,
    };
    et0->generation = UINT32_MAX;
    uint8_t et_arm[44];
    memset(et_arm, 0, sizeof(et_arm));
    fx_ptp_put32(et_arm + 0, 1u);   /* ARM */
    et_arm[4] = 0x42u;              /* non-zero nonce */
    fx_ptp_put32(et_arm + 20, 100u);/* duration_ms */
    fx_ptp_put32(et_arm + 24, 8u);  /* maximum */
    fx_ptp_put32(et_arm + 28, 0u);  /* flags */
    fx_ptp_put64(et_arm + 36, UINT64_C(1) << 15);
    uint8_t resp[256];
    uint32_t resp_n = sizeof(resp);
    if (fx_event_trace_request(et0, &io, UINT64_C(0xffffffff), et_arm, sizeof(et_arm), resp, &resp_n) != FX_PTP_OK)
        return 20;
    if (et0->generation != 1u || atomic_load_explicit(&et0->accepting, memory_order_acquire) != 1u)
        return 21;
    if (!fx_event_trace_begin(et0, 15u))
        return 22;
    atomic_fetch_sub_explicit(&et0->callbacks, 1u, memory_order_release);
    fx_event_trace_cancel(et0, FX_OBS_HOST_STOP);
    fx_event_trace_step(et0, &io, 1);
    uint8_t et_rel[28];
    memset(et_rel, 0, sizeof(et_rel));
    fx_ptp_put32(et_rel + 0, 5u);
    fx_ptp_put64(et_rel + 4, et0->id);
    fx_ptp_put64(et_rel + 12, et0->boot);
    fx_ptp_put64(et_rel + 20, et0->activation);
    resp_n = sizeof(resp);
    if (fx_event_trace_request(et0, &io, UINT64_C(0xffffffff), et_rel, sizeof(et_rel), resp, &resp_n) != FX_PTP_OK)
        return 23;

    /* 3. frame_debug state guards (ARM/READ/RELEASE) + TSan concurrent stress */
    uint8_t fr_arm[64];
    memset(fr_arm, 0, sizeof(fr_arm));
    fx_ptp_put32(fr_arm + 0, 1u);    /* ARM */
    fr_arm[4] = 0x99u;
    fx_ptp_put32(fr_arm + 20, 50u);  /* duration_ms */
    fx_ptp_put32(fr_arm + 28, 1u);   /* FX_FS_PACKET */
    fx_ptp_put32(fr_arm + 52, 64u);  /* count */
    fx_ptp_put32(fr_arm + 56, 14u);  /* bpp */
    resp_n = sizeof(resp);
    if (fx_c110_frame_request(fr_arm, sizeof(fr_arm), resp, &resp_n) != FX_PTP_OK)
        return 30;
    /* Re-ARM while ARMED must return FX_PTP_BUSY */
    resp_n = sizeof(resp);
    if (fx_c110_frame_request(fr_arm, sizeof(fr_arm), resp, &resp_n) != FX_PTP_BUSY)
        return 31;
    /* READ while ARMED (< FX_OBS_COMPLETE) must return FX_PTP_BUSY */
    uint8_t fr_read[36];
    memset(fr_read, 0, sizeof(fr_read));
    fx_ptp_put32(fr_read + 0, 3u);
    fx_ptp_put32(fr_read + 28, 0u);
    fx_ptp_put32(fr_read + 32, 16u);
    resp_n = sizeof(resp);
    if (fx_c110_frame_request(fr_read, sizeof(fr_read), resp, &resp_n) != FX_PTP_BUSY)
        return 32;
    /* RELEASE while ARMED (< FX_OBS_COMPLETE) must return FX_PTP_BUSY */
    uint8_t fr_rel[4];
    fx_ptp_put32(fr_rel, 5u);
    resp_n = sizeof(resp);
    if (fx_c110_frame_request(fr_rel, sizeof(fr_rel), resp, &resp_n) != FX_PTP_BUSY)
        return 33;
    /* Cancel + step -> COMPLETE -> RELEASE succeeds */
    fx_c110_frame_cancel(FX_OBS_HOST_STOP);
    fx_c110_frame_step(&io, 1);
    resp_n = sizeof(resp);
    if (fx_c110_frame_request(fr_rel, sizeof(fr_rel), resp, &resp_n) != FX_PTP_OK)
        return 34;

    /* TSan stress: concurrent ARM/step/RELEASE vs observe/quiesced/cancel */
    atomic_store_explicit(&g_frame_stop_workers, 0u, memory_order_release);
    pthread_t obs_th, can_th;
    if (pthread_create(&obs_th, 0, frame_observer_thread, 0) != 0) return 35;
    if (pthread_create(&can_th, 0, frame_cancel_thread, 0) != 0) return 36;
    for (int iter = 0; iter < 80; ++iter) {
        fr_arm[5] = (uint8_t)iter;
        resp_n = sizeof(resp);
        uint32_t rc = fx_c110_frame_request(fr_arm, sizeof(fr_arm), resp, &resp_n);
        if (rc != FX_PTP_OK && rc != FX_PTP_BUSY) {
            atomic_store_explicit(&g_frame_stop_workers, 1u, memory_order_release);
            pthread_join(obs_th, 0);
            pthread_join(can_th, 0);
            return 37;
        }
        fx_c110_frame_cancel(FX_OBS_HOST_STOP);
        for (int s_i = 0; s_i < 8; ++s_i) {
            now_ticks += 100000u;
            fx_c110_frame_step(&io, 1);
        }
        resp_n = sizeof(resp);
        (void)fx_c110_frame_request(fr_rel, sizeof(fr_rel), resp, &resp_n);
    }
    atomic_store_explicit(&g_frame_stop_workers, 1u, memory_order_release);
    pthread_join(obs_th, 0);
    pthread_join(can_th, 0);
    /* Drain final state to IDLE so on_state_free can release cleanly */
    fx_c110_frame_cancel(FX_OBS_HOST_STOP);
    fx_c110_frame_step(&io, 1);
    resp_n = sizeof(resp);
    (void)fx_c110_frame_request(fr_rel, sizeof(fr_rel), resp, &resp_n);

    /* 4. Freeing feature_state via on_state_free must NOT corrupt FxTextRegions (0 ASan UAF!)
     *    and must free feature_state + quiesced sensor_trace + quiesced event_trace, leaving
     *    only the pinned FxC110CaptureMenu (1 live allocation). */
    fx_zr_feature_hooks.on_state_free(&g_port_state);
    if (g_port_state.feature_state != 0) return 40;
    if (!fx_text_regions_contains(&g_text_regions, (uintptr_t)cap0, sizeof(*cap0), 0)) return 41;
    if (atomic_load_explicit(&g_live_allocs, memory_order_acquire) != 1u) return 42;

    /* Clean up pinned cap0 at process exit so LSan is 100% happy too */
    fx_port_release(cap0);
    return 0;
}
"""


CAPTURE_HOOKS_HOST_C = r"""
#include "fenestra_c110_capture_menu.h"
#include "fenestra_capture_service.h"
#include "fenestra_memory.h"
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>

static FxC110CaptureMenu g_menu;
static uint8_t g_cfg_storage[sizeof(FxVideoConfigurationData) + 2u * sizeof(FxVideoConfigurationMode)];
static uint8_t g_stock_large[2][376];
static uint8_t g_stock_small[2][56];
static uint16_t g_stock_pic[2] = { 1920u, 1080u };
static uint64_t g_pic_copy_ret = 1u;
static uint64_t g_movie_meta_ret = 1u;

FxC110CaptureMenu *fx_c110_capture_menu(void) { return &g_menu; }
FxC110CaptureMenu *fx_c110_capture_create(void) { return &g_menu; }
int fx_c110_menu_modules_active(void) { return 1; }

/* Hardware-accurate ZR C1.10 stock return conventions (#218):
 * - source, geometry, cpc, raw_source, raw_stored, file are void in stock ROM,
 *   leaving aligned even pointer (uintptr_t)q in x0 ((result & 1u) == 0!).
 * - active returns byte length 16u (even!).
 * - nrmt returns byte length 5u.
 * - picture_copy and movie_metadata return boolean 0/1. */
uint64_t fx_c110_original_capture_source(uint64_t k, const uint32_t *q, void *out) {
    (void)k;
    if (out) memset(out, 0x11, 48u);
    return (uint64_t)(uintptr_t)q & ~UINT64_C(15);
}
uint64_t fx_c110_original_capture_geometry(const uint32_t *q, void *out) {
    if (out) memset(out, 0x22, 108u);
    return (uint64_t)(uintptr_t)q & ~UINT64_C(15);
}
uint64_t fx_c110_original_capture_cpc(const uint32_t *q, void *out) {
    if (out) memset(out, 0x33, 4u);
    return (uint64_t)(uintptr_t)q & ~UINT64_C(15);
}
uint64_t fx_c110_original_capture_raw_source(const uint32_t *q, void *out) {
    if (out) memset(out, 0x44, 4u);
    return (uint64_t)(uintptr_t)q & ~UINT64_C(15);
}
uint64_t fx_c110_original_capture_raw_stored(const uint32_t *q, void *out) {
    if (out) memset(out, 0x55, 4u);
    return (uint64_t)(uintptr_t)q & ~UINT64_C(15);
}
uint64_t fx_c110_original_capture_active(const uint32_t *q, void *out) {
    (void)q;
    if (out) memset(out, 0x66, 16u);
    return 16u;
}
uint64_t fx_c110_original_capture_nrmt(const uint32_t *q, void *out) {
    (void)q;
    if (out) memset(out, 0x77, 5u);
    return 5u;
}
uint64_t fx_c110_original_capture_file(const uint32_t *q, void *out) {
    if (out) memset(out, 0x88, 24u);
    return (uint64_t)(uintptr_t)q & ~UINT64_C(15);
}
uint64_t fx_c110_original_capture_movie_metadata(const uint32_t *q, void *out) {
    (void)q;
    if (out && (g_movie_meta_ret & 1u)) memset(out, 0, 256u);
    return g_movie_meta_ret;
}
const void *fx_c110_original_capture_large(const uint32_t *q) {
    return (q && q[0] == 12u) ? g_stock_large[1] : g_stock_large[0];
}
const void *fx_c110_original_capture_small(const uint32_t *q) {
    return (q && q[0] == 12u) ? g_stock_small[1] : g_stock_small[0];
}
const void *fx_c110_original_capture_picture(uint32_t g, uint32_t i) {
    (void)g; (void)i; return g_stock_pic;
}
uint64_t fx_c110_original_capture_picture_copy(uint32_t g, uint32_t a, void *out) {
    (void)g; (void)a;
    if (out && (g_pic_copy_ret & 1u)) memcpy(out, g_stock_pic, 4u);
    return g_pic_copy_ret;
}
uint64_t fx_c110_original_capture_sensor(const uint32_t *q) { (void)q; return 999u; }
uint64_t fx_c110_original_capture_pool(const uint32_t *q, uint32_t c) { (void)q; (void)c; return 777u; }

uint64_t fx_c110_original_capture_resolution(void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_lookup(const void *t, uint32_t a, uint32_t b, uint32_t c, uint32_t d) {
    (void)t; (void)a; (void)b; (void)c; (void)d; return 0u;
}
uint64_t fx_c110_original_capture_initialize(const void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_restart(const void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_build(const void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_job(const void *p) { (void)p; return 0u; }
uint64_t fx_c110_original_capture_properties(const uint32_t *a, const uint32_t *b, uint32_t c) {
    (void)a; (void)b; (void)c; return 0u;
}
uint64_t fx_c110_original_capture_property(uint32_t a, uint32_t b) { (void)a; (void)b; return 0u; }
uint64_t fx_c110_original_capture_quick_template(uint32_t a, uint32_t b) { (void)a; (void)b; return 0u; }
uint64_t fx_c110_original_capture_quick_control(uint32_t a) { (void)a; return 0u; }
uint64_t fx_c110_original_capture_quick_initialize(uint32_t id) { (void)id; return 0u; }
uint64_t fx_c110_original_capture_quick_current(void) { return 0u; }
uint64_t fx_c110_original_capture_quick_commit(void) { return 0u; }
uint64_t fx_c110_original_capture_deferred(const uint32_t *a, const uint32_t *b, uint32_t c) {
    (void)a; (void)b; (void)c; return 0u;
}

int main(void) {
    memset(&g_menu, 0, sizeof(g_menu));
    memset(g_cfg_storage, 0, sizeof(g_cfg_storage));
    static const uint32_t rec_sizes[FX_VIDEO_RECORDS] = {48,108,4,4,4,16,5,24,376,56,4,2};

    FxVideoConfigurationData *cfg = (FxVideoConfigurationData *)(void *)g_cfg_storage;
    cfg->abi = FX_VIDEO_CONFIGURATION_ABI;
    cfg->bytes = fx_video_configuration_bytes(1u);
    cfg->count = 1u;
    FxVideoConfigurationMode *m = &cfg->modes[0];
    m->profile.abi = FX_CAPTURE_ABI;
    m->profile.bytes = sizeof(FxCaptureProfile);
    m->profile.mode_id = 0x201u;
    m->profile.codec = FX_CAPTURE_CODEC_R3D;
    m->profile.sensor_mode = 42u;
    m->profile.source = (FxCaptureSize){ 6048u, 4032u };
    m->profile.stored = (FxCaptureSize){ 6048u, 4032u };
    m->profile.active_source = (FxCaptureRect){ 0u, 0u, 6048u, 4032u };
    m->profile.active_stored = (FxCaptureRect){ 0u, 0u, 6048u, 4032u };
    m->profile.preview_source = (FxCaptureRect){ 0u, 0u, 6048u, 4032u };
    m->profile.preview = (FxCaptureSize){ 1920u, 1280u };
    m->profile.fps_num = 24000u;
    m->profile.fps_den = 1001u;
    m->profile.cpc_pitch = 12096u;
    m->profile.cpc_frame_bytes = 12096u * 4032u;
    m->profile.raw_unit_bytes = 5242880u;
    m->profile.raw_count = 100u;
    m->profile.raw_total_bytes = 524288000u;
    m->profile.raw_region_capacity = 1086873600u;
    m->profile.file_bytes_per_second = 100000000u;
    m->native_codec = 7u;
    m->native_family = 3u;
    m->native_rate = 5u;
    m->native_layout = (2u << 16) | 4u;
    m->file_rate = 9u;
    m->row_template = 0u;
    m->quick_template = 0u;
    m->stock_row = 1u;
    memcpy(m->label, "6K OG", 6u);
    for (uint32_t i = 0; i < FX_VIDEO_RECORDS; ++i) {
        m->records[i].abi = 1u;
        m->records[i].bytes = rec_sizes[i];
        m->records[i].count = 1u;
        m->records[i].edit[0] = (FxRecordEdit){ 0u, 1u, 0u, 0xABu };
    }
    /* Match baseline bytes populated by our stock original stubs (1-based enum - 1) */
    m->records[FX_C110_SOURCE - 1u].edit[0].before = 0x11u;
    m->records[FX_C110_GEOMETRY - 1u].edit[0].before = 0x22u;
    m->records[FX_C110_CPC_SIZE - 1u].edit[0].before = 0x33u;
    m->records[FX_C110_RAW_SOURCE_SIZE - 1u].edit[0].before = 0x44u;
    m->records[FX_C110_RAW_STORED_SIZE - 1u].edit[0].before = 0x55u;
    m->records[FX_C110_ACTIVE_AREA - 1u].edit[0].before = 0x66u;
    m->records[FX_C110_NRMT_HEIGHT - 1u].edit[0].before = 0x77u;
    m->records[FX_C110_R3D_RECORD - 1u].edit[0].before = 0x88u;
    m->records[FX_C110_PICTURE_SIZE - 1u].edit[0].before = (uint8_t)(1920u & 0xffu);
    m->records[FX_C110_NCTG_HEIGHT - 1u].edit[0].before = 0u;

    g_menu.hooks.configuration = cfg;
    if (fx_c110_capture_hooks_prepare(&g_menu.hooks, cfg, cfg->bytes) != FX_OK)
        return 10;
    atomic_store_explicit(&g_menu.hooks.prepared, 1u, memory_order_release);
    atomic_store_explicit(&g_menu.hooks.mode, 0x201u, memory_order_release);

    /* Re-prepare while prepared == 1 must fail with FX_STATE */
    if (fx_c110_capture_hooks_prepare(&g_menu.hooks, cfg, cfg->bytes) != FX_STATE)
        return 11;

    /* 1. Even-pointer/even-length returns from stock void/len functions MUST still project! */
    _Alignas(16) uint32_t img_q[4] = { 10u, 4u, 5u, 7u };
    _Alignas(16) uint32_t sz_q[12] = { 0u, 3u, 0u, 4u, 0u, 0u, 0u, 0u, 7u, 4u, 0u, 0u };
    _Alignas(16) uint32_t frm_q[256];
    memset(frm_q, 0, sizeof(frm_q));
    frm_q[0] = 1u; frm_q[2] = 3u; frm_q[0x388u / 4u] = 4u; frm_q[0x39cu / 4u] = 7u;
    _Alignas(16) uint32_t file_q[4] = { 3u, 0u, 9u, 0u };
    _Alignas(16) uint32_t meta_q[128];
    memset(meta_q, 0, sizeof(meta_q));
    meta_q[3] = 3u;
    _Alignas(16) uint32_t sens_q[8] = { 5u, 3u, 0u, 0u, 0u, 3u, 0u, 0u };

    uint8_t buf[256];
    (void)fx_c110_capture_source(0u, img_q, buf);
    if (buf[0] != 0xABu) return 20;
    (void)fx_c110_capture_geometry(img_q, buf);
    if (buf[0] != 0xABu) return 21;
    (void)fx_c110_capture_cpc(sz_q, buf);
    if (buf[0] != 0xABu) return 22;
    (void)fx_c110_capture_raw_source(sz_q, buf);
    if (buf[0] != 0xABu) return 23;
    (void)fx_c110_capture_raw_stored(sz_q, buf);
    if (buf[0] != 0xABu) return 24;
    (void)fx_c110_capture_active(frm_q, buf);
    if (buf[0] != 0xABu) return 25;
    (void)fx_c110_capture_nrmt(frm_q, buf);
    if (buf[0] != 0xABu) return 26;
    (void)fx_c110_capture_file(file_q, buf);
    if (buf[0] != 0xABu) return 27;
    (void)fx_c110_capture_movie_metadata(meta_q, buf);
    if (buf[0xa6u] != 0xABu) return 28;
    (void)fx_c110_capture_picture_copy(4u, 2u, buf);
    if (buf[0] != 0xABu) return 29;
    if (fx_c110_capture_sensor(sens_q) != 42u) return 30;
    if (atomic_load(&g_menu.hooks.fault) != 0u) return 31;

    /* 2. NULL out and picture_copy / movie_metadata stock refusal (result == 0)
     *    must NOT call project() and must NOT latch fault! */
    uint32_t proj_before = atomic_load(&g_menu.hooks.projected);
    (void)fx_c110_capture_source(0u, img_q, 0);
    (void)fx_c110_capture_geometry(img_q, 0);
    (void)fx_c110_capture_cpc(sz_q, 0);
    (void)fx_c110_capture_active(frm_q, 0);
    (void)fx_c110_capture_file(file_q, 0);
    (void)fx_c110_capture_picture_copy(4u, 2u, 0);
    g_pic_copy_ret = 0u;
    (void)fx_c110_capture_picture_copy(4u, 2u, buf);
    g_pic_copy_ret = 1u;
    g_movie_meta_ret = 0u;
    (void)fx_c110_capture_movie_metadata(meta_q, buf);
    g_movie_meta_ret = 1u;
    if (atomic_load(&g_menu.hooks.projected) != proj_before) return 40;
    if (atomic_load(&g_menu.hooks.fault) != 0u) return 41;

    /* 3. Unmatched profile mode_id (binding == NULL) must NOT trigger NULL - modes UB */
    cfg->modes[0].profile.mode_id = 0x999u;
    (void)fx_c110_capture_source(0u, img_q, buf);
    (void)fx_c110_capture_file(file_q, buf);
    (void)fx_c110_capture_movie_metadata(meta_q, buf);
    (void)fx_c110_capture_picture(4u, 0u);
    (void)fx_c110_capture_picture_copy(4u, 2u, buf);
    (void)fx_c110_capture_sensor(sens_q);
    cfg->modes[0].profile.mode_id = 0x201u;
    if (atomic_load(&g_menu.hooks.fault) != 0u) return 50;

    /* 4. Post-fault split-brain guard (#217/#218): once fault != 0, ALL 13 selected()
     *    wrappers must immediately fall back to stock without projecting or pooling! */
    atomic_store_explicit(&g_menu.hooks.fault, FX_INTEGRITY, memory_order_release);
    proj_before = atomic_load(&g_menu.hooks.projected);
    (void)fx_c110_capture_source(0u, img_q, buf);
    if (buf[0] != 0x11u) return 60;
    (void)fx_c110_capture_geometry(img_q, buf);
    if (buf[0] != 0x22u) return 61;
    (void)fx_c110_capture_cpc(sz_q, buf);
    if (buf[0] != 0x33u) return 62;
    (void)fx_c110_capture_raw_source(sz_q, buf);
    if (buf[0] != 0x44u) return 63;
    (void)fx_c110_capture_raw_stored(sz_q, buf);
    if (buf[0] != 0x55u) return 64;
    (void)fx_c110_capture_active(frm_q, buf);
    if (buf[0] != 0x66u) return 65;
    (void)fx_c110_capture_nrmt(frm_q, buf);
    if (buf[0] != 0x77u) return 66;
    (void)fx_c110_capture_file(file_q, buf);
    if (buf[0] != 0x88u) return 67;
    if (fx_c110_capture_large(img_q) != g_stock_large[0]) return 68;
    if (fx_c110_capture_small(img_q) != g_stock_small[0]) return 69;
    if (fx_c110_capture_sensor(sens_q) != 999u) return 70;
    if (fx_c110_capture_pool(frm_q, 120u) != 777u) return 71;
    if (atomic_load(&g_menu.hooks.projected) != proj_before) return 72;
    return 0;
}
"""


QEMU_PA_NE_VA_START_S = r"""
.section .text.boot, "ax"
.global _start
.global secondary_entry
.global psci_cpu_on
.global el1_vectors
.global target_code_page
.global target_fn

_start:
    mrs x0, mpidr_el1
    and x0, x0, #0xff
    cbnz x0, 2f
    ldr x1, =el1_vectors
    msr vbar_el1, x1
    isb
    ldr x1, =__bss_start
    ldr x2, =__bss_end
1:  cmp x1, x2
    b.hs 3f
    str xzr, [x1], #8
    b 1b
3:  ldr x1, =stack0_top
    mov sp, x1
    bl kernel_main
2:  wfi
    b 2b

secondary_entry:
    mov x19, x0
    ldr x1, =el1_vectors
    msr vbar_el1, x1
    isb
    ldr x1, =sec_stack_top
    mov sp, x1
    mov x0, x19
    bl secondary_main
4:  wfi
    b 4b

psci_cpu_on:
    hvc #0
    ret

.balign 2048
el1_vectors:
.rept 16
.balign 128
    mov x0, #99
    b unhandled_vec
.endr

unhandled_vec:
    ldr x1, =0x09000000
    mov w2, #'!'
    str w2, [x1]
5:  wfi
    b 5b

.section .custom_target_page, "ax"
.balign 4096
target_code_page:
target_fn:
    mov w0, #17
    ret
.balign 4096
"""

QEMU_PA_NE_VA_C = r"""
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"
#include <stdatomic.h>
#include <stdint.h>

extern void secondary_entry(uint64_t core_id);
extern int64_t psci_cpu_on(uint64_t fn, uint64_t cpu, uint64_t entry, uint64_t ctx);
extern uint8_t target_code_page[];
extern uint32_t target_fn(void);

uint8_t stack0[16384] __attribute__((aligned(16)));
uint8_t *const stack0_top = stack0 + sizeof(stack0);
uint8_t sec_stack[16384] __attribute__((aligned(16)));
uint8_t *const sec_stack_top = sec_stack + sizeof(sec_stack);

/* Place g_l1_a, g_l1_b, and L2 tables at physical PA 0x48000000..0x48004000,
 * mapped ONLY at non-identity VA 0x68000000..0x68004000 (PA != VA!), with
 * VA 0x48000000..0x48200000 COMPLETELY UNMAPPED after MMU enable! */
#define PT_PHYS_BASE  UINT64_C(0x48000000)
#define PT_VIRT_BASE  UINT64_C(0x68000000)

static uint8_t g_pool_mem[32 * 4096] __attribute__((aligned(4096)));
static uint32_t g_pool_bump = 0u;
static FxNativeL3Pool g_pool;
static FxNativeMmuContext g_mmu;
static volatile uint64_t g_tcr_val;
static _Atomic uint32_t g_sec_status;

static void uart_puts(const char *s) {
    volatile uint32_t *u = (volatile uint32_t *)(uintptr_t)0x09000000u;
    while (*s) *u = (uint32_t)(uint8_t)*s++;
}
static void semi_exit(uint64_t code) {
    uint64_t args[2] = { 0x20026u, code };
    register uint64_t x0 __asm__("x0") = 0x20u;
    register uint64_t x1 __asm__("x1") = (uint64_t)(uintptr_t)args;
    __asm__ volatile("hlt #0xf000" :: "r"(x0), "r"(x1) : "memory");
    for (;;) __asm__ volatile("wfi");
}
static void *bump_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    uint32_t al = (g_pool_bump + 4095u) & ~4095u;
    uint32_t need = (bytes + 4095u) & ~4095u;
    if (al + need > sizeof(g_pool_mem)) return 0;
    g_pool_bump = al + need;
    return &g_pool_mem[al];
}
static void bump_free(void *p) { (void)p; }
static FxResult id_pa(void *ctx, uintptr_t va, uint64_t *pa) { (void)ctx; *pa = (uint64_t)va; return FX_OK; }

uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *a, FxNativeMmuContext *b) {
    (void)s; (void)a; (void)b; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*s)(void *), FxNativeMmuContext *a, const FxNativeMmuContext *b) {
    (void)t; (void)s; (void)a; (void)b; return 0;
}

static void enable_mmu(uint64_t ttbr_pa, uint64_t tcr) {
    uint64_t mair = UINT64_C(0x00000000000004ff);
    __asm__ volatile(
        "msr mair_el1, %0\n"
        "msr tcr_el1, %1\n"
        "msr ttbr0_el1, %2\n"
        "isb\n"
        "tlbi vmalle1is\n"
        "dsb sy\n"
        "isb\n"
        "mrs x9, sctlr_el1\n"
        "orr x9, x9, #(1 << 0)\n"
        "orr x9, x9, #(1 << 2)\n"
        "orr x9, x9, #(1 << 12)\n"
        "msr sctlr_el1, x9\n"
        "isb\n"
        :: "r"(mair), "r"(tcr), "r"(ttbr_pa) : "x9", "memory");
}

void secondary_main(uint64_t core_id) {
    (void)core_id;
    /* Core 1 runs on g_l1_b (PA = PT_PHYS_BASE + 0x1000, VA = PT_VIRT_BASE + 0x1000, PA != VA!) */
    enable_mmu(PT_PHYS_BASE + UINT64_C(0x1000), g_tcr_val);
    FxNativeMmuGeometry geo;
    if (fx_native_mmu_geometry(&geo) != FX_OK) {
        atomic_store_explicit(&g_sec_status, 2u, memory_order_release);
        return;
    }
    const uint32_t patched[2] = { UINT32_C(0x52800ba0), UINT32_C(0xd65f03c0) }; /* mov w0, #93; ret */
    uint64_t code_va = (uint64_t)(uintptr_t)target_code_page;
    /* Pass pa_to_va == NULL (matching src/native_nor_cpu.c:290!).
     * resolve_table_va() MUST resolve live TTBR0_EL1 PA (0x48001000) -> mmu->roots[0] (0x68001000)! */
    FxResult r = fx_native_mmu_patch_ddr_in_place(&g_mmu, &g_pool, &geo, code_va, code_va,
                                                  patched, sizeof(patched), 0, 0, 0);
    if (r != FX_OK || target_fn() != 93u) {
        atomic_store_explicit(&g_sec_status, 3u, memory_order_release);
        return;
    }
    atomic_store_explicit(&g_sec_status, 1u, memory_order_release);
}

void kernel_main(void) {
    /* Build page tables at PT_PHYS_BASE while MMU is still off */
    uint64_t *l1_a = (uint64_t *)(uintptr_t)(PT_PHYS_BASE + 0x0000u);
    uint64_t *l1_b = (uint64_t *)(uintptr_t)(PT_PHYS_BASE + 0x1000u);
    uint64_t *l2_sh = (uint64_t *)(uintptr_t)(PT_PHYS_BASE + 0x2000u);
    uint64_t *l3_pt = (uint64_t *)(uintptr_t)(PT_PHYS_BASE + 0x3000u);
    memset(l1_a, 0, 4 * 4096u);

    uint64_t dev_attr = (UINT64_C(1) << 2u) | (UINT64_C(1) << 10u) | (UINT64_C(3) << 53u);
    uint64_t norm_attr = (UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u);
    l1_a[0] = dev_attr | UINT64_C(1);
    l1_b[0] = dev_attr | UINT64_C(1);
    l1_a[1] = ((uint64_t)(uintptr_t)l2_sh) | UINT64_C(3);
    l1_b[1] = ((uint64_t)(uintptr_t)l2_sh) | UINT64_C(3);

    for (uint32_t i = 0u; i < 512u; ++i) {
        uint64_t va = UINT64_C(0x40000000) + ((uint64_t)i << 21u);
        /* Leave 0x48000000 (PT_PHYS_BASE!) and 0x70000000 (scratch VA!) UNMAPPED! */
        if (va == PT_PHYS_BASE || va == UINT64_C(0x70000000)) {
            l2_sh[i] = 0u;
            continue;
        }
        /* Map VA 0x68000000..0x68004000 -> PA 0x48000000..0x48004000 via L3 (strict PA != VA!) */
        if (va == PT_VIRT_BASE) {
            for (uint32_t p = 0u; p < 4u; ++p)
                l3_pt[p] = norm_attr | (PT_PHYS_BASE + p * 4096u) | UINT64_C(3);
            l2_sh[i] = ((uint64_t)(uintptr_t)l3_pt) | UINT64_C(3);
            continue;
        }
        l2_sh[i] = norm_attr | va | UINT64_C(1);
    }

    uint64_t tcr = UINT64_C(25) | (UINT64_C(1) << 8u) | (UINT64_C(1) << 10u) |
                   (UINT64_C(3) << 12u) | (UINT64_C(1) << 23u) | (UINT64_C(2) << 32u);
    g_tcr_val = tcr;
    __asm__ volatile("dsb sy" ::: "memory");
    enable_mmu(PT_PHYS_BASE, tcr);

    FxNativeMmuGeometry geo;
    if (fx_native_mmu_geometry(&geo) != FX_OK) semi_exit(10u);
    fx_native_l3_pool_init(&g_pool, 32u);
    if (fx_native_l3_pool_ensure(&g_pool, 8u, bump_alloc, bump_free, id_pa, 0) != FX_OK) semi_exit(11u);

    /* Configure FxNativeMmuContext with non-identity VAs for root, roots[0], and pool!
     * Note roots[0] (VA 0x68001000, PA 0x48001000) is OUTSIDE pool (VA 0x68002000..)! */
    g_mmu.root = (uintptr_t)PT_VIRT_BASE;
    g_mmu.physical_root = PT_PHYS_BASE;
    g_mmu.pool = (uintptr_t)(PT_VIRT_BASE + 0x2000u);
    g_mmu.physical_pool = PT_PHYS_BASE + 0x2000u;
    g_mmu.pages = 2u;
    g_mmu.private_roots = 1u;
    g_mmu.roots[0] = (uintptr_t)(PT_VIRT_BASE + 0x1000u);

    /* Split target_code_page and mark RO+X so Core 1 MUST take Fallback path 2 (scratch VA)! */
    uint64_t code_va = (uint64_t)(uintptr_t)target_code_page;
    uint64_t *code_pte = 0;
    if (fx_native_mmu_ensure_l3_locked(&g_mmu, &g_pool, &geo, PT_VIRT_BASE, code_va,
                                       0, 0, 0, 0, &code_pte) != FX_OK || !code_pte)
        semi_exit(12u);
    fx_native_mmu_write_pte_locked(code_pte, (*code_pte & ~UINT64_C(0xc0)) | (UINT64_C(2) << 6u));
    __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory");
    if (target_fn() != 17u) semi_exit(13u);

    if (psci_cpu_on(UINT64_C(0xc4000003), 1u, (uint64_t)(uintptr_t)secondary_entry, 1u) != 0)
        semi_exit(14u);
    for (uint32_t w = 0u; w < 5000000u && !atomic_load_explicit(&g_sec_status, memory_order_acquire); ++w)
        __asm__ volatile("yield");
    if (atomic_load(&g_sec_status) != 1u || target_fn() != 93u)
        semi_exit(20u + atomic_load(&g_sec_status));

    uart_puts("PA_NE_VA_PRIVATE_ROOT_OK\n");
    semi_exit(0u);
}
"""


class Wave4ZrAndMmuFixesTests(unittest.TestCase):
    def test_zr_features_frame_debug_and_event_trace_under_sanitizers(self) -> None:
        if not tool_available('gcc'):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1':
                self.fail('gcc required in native/WSL runner')
            self.skipTest('gcc unavailable in native/WSL runner')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fx-w4-zr-', dir=TMP_ROOT) as td:
            folder = Path(td)
            _write_zr_headers(folder)
            drv = folder / 'driver.c'
            drv.write_text(ZR_FEATURES_AND_FRAME_C, encoding='utf-8', newline='\n')
            srcs = [
                drv,
                ROOT / 'src/text_regions.c',
                ROOT / 'src/sha256.c',
                ROOT / 'src/memory.c',
                ROOT / 'src/ptp.c',
                ROOT / 'src/accounting.c',
                ROOT / 'src/platform/zr_c110/zr_features.c',
                ROOT / 'src/platform/zr_c110/sensor_trace.c',
                ROOT / 'src/platform/zr_c110/event_trace.c',
                ROOT / 'src/platform/zr_c110/frame_debug.c',
            ]
            inc_args = [
                '-I', to_runner_path(folder),
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                '-I', to_runner_path(ROOT / 'src/platform/zr_c110'),
            ]
            defs = [
                '-DFX_C110_CAPTURE_EXPERIMENT=1',
                '-DFX_C110_SENSOR_TRACE=1',
                '-DFX_C110_EVENT_TRACE=1',
            ]
            for label, san_flag in (
                ('asan_ubsan', '-fsanitize=address,undefined'),
                ('tsan', '-fsanitize=thread'),
            ):
                exe = folder / f'test_{label}'
                cmd = [
                    'gcc', '-std=c11', '-O1', '-g', '-pthread',
                    '-Wall', '-Wextra', '-Werror', san_flag,
                    *defs, *inc_args,
                    *(to_runner_path(s) for s in srcs),
                    '-o', to_runner_path(exe),
                ]
                comp = run_cmd(cmd, capture_output=True, text=True, timeout=90)
                self.assertEqual(comp.returncode, 0, f'{label} compile failed:\n{comp.stderr}')
                if label == 'tsan':
                    ensure_tsan_ready(self)
                    run_argv = [*tsan_exec_prefix(), to_runner_path(exe)]
                else:
                    run_argv = [*asan_exec_prefix(), to_runner_path(exe)]
                run = run_cmd(run_argv, capture_output=True, text=True, timeout=90)
                self.assertEqual(run.returncode, 0, f'{label} run failed (rc={run.returncode}):\n{run.stdout}\n{run.stderr}')

    def test_capture_hooks_quick_and_menu_host_asan_ubsan(self) -> None:
        if not tool_available('gcc'):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1':
                self.fail('gcc required in native/WSL runner')
            self.skipTest('gcc unavailable in native/WSL runner')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fx-w4-cap-', dir=TMP_ROOT) as td:
            folder = Path(td)
            drv = folder / 'cap_driver.c'
            drv.write_text(CAPTURE_HOOKS_HOST_C, encoding='utf-8', newline='\n')
            srcs = [
                drv,
                ROOT / 'src/platform/zr_c110/capture_hooks.c',
                ROOT / 'src/platform/zr_c110/capture_projection.c',
                ROOT / 'src/platform/zr_c110/capture_quick.c',
                ROOT / 'src/platform/zr_c110/capture_menu.c',
                ROOT / 'src/video_configuration.c',
                ROOT / 'src/records.c',
                ROOT / 'src/capture_profile.c',
                ROOT / 'src/memory.c',
                ROOT / 'src/accounting.c',
            ]
            exe = folder / 'test_cap'
            cmd = [
                'gcc', '-std=c11', '-O1', '-g',
                '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/zr_c110'),
                *(to_runner_path(s) for s in srcs),
                '-o', to_runner_path(exe),
            ]
            comp = run_cmd(cmd, capture_output=True, text=True, timeout=90)
            self.assertEqual(comp.returncode, 0, f'capture compile failed:\n{comp.stderr}')
            run = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, f'capture run failed (rc={run.returncode}):\n{run.stdout}\n{run.stderr}')

    def test_qemu_pa_ne_va_private_root_patch_ddr(self) -> None:
        clang = _find_host_tool('clang')
        lld = _find_host_tool('ld.lld')
        if not (clang and lld and tool_available('qemu-system-aarch64')):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1' or os.environ.get('FENESTRA_REQUIRE_QEMU') == '1':
                self.fail('clang, ld.lld, and qemu-system-aarch64 required')
            self.skipTest('AArch64 clang/ld.lld or qemu-system-aarch64 unavailable')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fx-w4-mmu-', dir=TMP_ROOT) as td:
            folder = Path(td)
            start_s = folder / 'start.S'
            kern_c = folder / 'kern.c'
            ld_f = folder / 'link.ld'
            start_s.write_text(QEMU_PA_NE_VA_START_S, encoding='ascii', newline='\n')
            kern_c.write_text(QEMU_PA_NE_VA_C, encoding='ascii', newline='\n')
            ld_f.write_text(
                'ENTRY(_start)\n'
                'SECTIONS {\n'
                '  . = 0x40080000;\n'
                '  .text : { *(.text.boot) *(.text*) }\n'
                '  .rodata : { *(.rodata*) }\n'
                '  .data : { *(.data*) }\n'
                '  .bss (NOLOAD) : { . = ALIGN(16); __bss_start = .; *(.bss*) *(COMMON) . = ALIGN(16); __bss_end = .; }\n'
                '  . = 0x40400000;\n'
                '  .target_page : { *(.custom_target_page) }\n'
                '}\n',
                encoding='ascii',
                newline='\n',
            )
            objs = []
            for idx, src in enumerate((
                start_s,
                kern_c,
                ROOT / 'src/native_mmu_engine.c',
                ROOT / 'src/mmu_geometry.c',
                ROOT / 'src/memory.c',
            )):
                obj = folder / f'o{idx}.o'
                flags = [
                    clang, '--target=aarch64-none-elf', '-mstrict-align', '-ffreestanding',
                    '-fno-builtin', '-mgeneral-regs-only', '-fno-stack-protector',
                    '-fno-asynchronous-unwind-tables', '-O2', '-g', '-DFX_FREESTANDING=1',
                    '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                ]
                if src.suffix == '.c':
                    flags += ['-std=c11', '-Wall', '-Wextra', '-Werror']
                flags += ['-c', str(src), '-o', str(obj)]
                subprocess.run(flags, cwd=ROOT, check=True, timeout=60)
                objs.append(str(obj))
            elf = folder / 'kern.elf'
            subprocess.run([lld, '-m', 'aarch64elf', '-T', str(ld_f), *objs, '-o', str(elf)],
                           cwd=ROOT, check=True, timeout=60)
            res = run_cmd(
                ['timeout', '10', 'qemu-system-aarch64', '-M', 'virt', '-cpu', 'cortex-a53',
                 '-smp', '4', '-m', '512', '-nic', 'none', '-nographic', '-semihosting',
                 '-kernel', to_runner_path(elf)],
                capture_output=True, text=True, timeout=45,
            )
            self.assertEqual(res.returncode, 0, f'QEMU PA!=VA private root failed:\n{res.stdout}\n{res.stderr}')
            self.assertIn('PA_NE_VA_PRIVATE_ROOT_OK', res.stdout)

    def test_native_linux_hw01_aarch64_emits_only_dc_ivac(self) -> None:
        clang = _find_host_tool('clang')
        if not clang:
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1':
                self.fail('clang required for AArch64 assembly verification')
            self.skipTest('clang unavailable')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fx-w4-hw01-', dir=TMP_ROOT) as td:
            asm_out = Path(td) / 'native_linux.s'
            subprocess.run(
                [
                    clang, '--target=aarch64-none-elf', '-std=c11', '-O2',
                    '-ffreestanding', '-fno-builtin', '-mgeneral-regs-only',
                    '-Wall', '-Wextra', '-Werror', '-DFX_FREESTANDING=1',
                    '-I', str(ROOT / 'include'), '-I', str(ROOT / 'src'),
                    '-S', str(ROOT / 'src/native_linux.c'), '-o', str(asm_out),
                ],
                cwd=ROOT, check=True, timeout=60,
            )
            asm_txt = asm_out.read_text(encoding='utf-8')
            self.assertNotIn('civac', asm_txt, 'src/native_linux.c must never emit dc civac on OSCOM RX POOL lines (HW-01)')
            self.assertIn('dc\tivac', asm_txt.replace('dc ivac', 'dc\tivac'))


if __name__ == '__main__':
    unittest.main()
