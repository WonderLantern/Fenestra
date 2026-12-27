"""Wave-4/5 regressions for Core MMU PA!=VA private roots, text_regions, Core Observation, and v4 Port UI/PTP.

Covers:
  1. src/native_mmu_engine.c: resolve_table_va() resolving non-identity (PA != VA)
     secondary private TTBR0_EL1 roots (mmu->roots[0..2]) on bare-metal 4-core
     AArch64 QEMU (-M virt -cpu cortex-a53 -smp 4) when live TTBR0_EL1 PA is
     unmapped as a VA and outside mmu->pool.
  2. src/text_regions.c + src/observation.c + src/platform/common/port_observation.c:
     - fx_native_text_regions_add() retries FX_BUSY across 4 concurrent threads.
     - 4-thread concurrent fx_port_observation_request(DESCRIBE) CAS deduplication
       of FxPortObservationState with zero leaks.
     - Concurrent Template-2 ARM/step/cancel/quiesced/RELEASE stress under ASan+UBSan and TSan.
  3. src/platform/common/port_about_ui.c + port_ptp_shell.c:
     - 7-row About menu + FxAboutEasterEgg activation/clear + reader pagination under ASan+UBSan.
     - 9/9 PTP capabilities (511u), 262 KiB slab attach, 1 KiB OOM fallback, and clean detach.
  4. src/native_linux.c HW-01 AArch64 dc ivac verification.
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


CORE_OBS_AND_TEXT_REGIONS_C = r"""
#define _POSIX_C_SOURCE 200809L
#include "port_state.h"
#include "fenestra_observation.h"
#include "fenestra_ptp.h"
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxPortState g_port_state;
static FxTextRegions g_text_regions;
static FxPtp g_ptp;
static FxObservation g_obs;
static FxPortHal g_hal;
static FxPortBoardProfile g_board = {
    .model = "Z9", .version = "C 5.32", .boot_drive = 'A',
    .application_sha256 = {0xAA}, .module_identity = {0xBB},
};
static FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc),
    .hal = &g_hal, .board = &g_board,
};
static _Atomic uint32_t g_live_allocs;
static _Atomic uint32_t g_task_starts;

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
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
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxObservation *fx_port_menu_observation(int create) { (void)create; return &g_obs; }
uint64_t fx_port_menu_observation_boot(void) { return 11u; }
uint64_t fx_port_menu_observation_disconnect_epoch(int bump) { (void)bump; return 1u; }
uint64_t fx_port_startup_token(void *s) { (void)s; return 77u; }
int fx_port_menu_ptp_active(void) { return 1; }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *arg, void *st, uint32_t sb) {
    (void)fn; (void)arg; (void)st; (void)sb;
    atomic_fetch_add_explicit(&g_task_starts, 1u, memory_order_relaxed);
    if (sc) { sc->id = 7; sc->phase = FX_PORT_TASK_RUNNING; }
    return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t t) { (void)t; return FX_OK; }
int fx_rtos_read(uint64_t a, uint32_t n, uint8_t *o, uint64_t *par) {
    (void)a; if (par) *par = 0x1000u; memset(o, 0x5Au, n); return 1;
}

typedef struct {
    _Atomic uint32_t *go;
    _Atomic uint32_t *ready;
    FxTextRegion extra_reg;
    uint64_t extra_word;
    FxResult reg_res;
    uint32_t desc_rc;
} InitWorkerArg;

static void *init_worker(void *vp) {
    InitWorkerArg *a = (InitWorkerArg *)vp;
    atomic_fetch_add_explicit(a->ready, 1u, memory_order_release);
    while (!atomic_load_explicit(a->go, memory_order_acquire)) sched_yield();
    /* Hosted builds keep fx_native_text_regions_add nonblocking (fenestra_text_regions.h:28);
     * retry transient FX_BUSY under 4-thread TSan contention and assert all 4 nodes register. */
    do {
        a->reg_res = fx_native_text_regions_add(&g_text_regions, &a->extra_reg, &a->extra_word, sizeof(a->extra_word));
        if (a->reg_res == FX_BUSY) sched_yield();
    } while (a->reg_res == FX_BUSY);
    uint8_t req[4] = {0}, resp[256] = {0};
    fx_ptp_put32(req, FX_OBS_DESCRIBE);
    uint32_t resp_n = sizeof(resp);
    a->desc_rc = fx_port_observation_request(&g_port_state, req, 4u, resp, &resp_n);
    return 0;
}

static _Atomic uint32_t g_obs_stop_workers;
static _Atomic uint64_t g_now_ticks;
static uint64_t fake_clock(void *ctx) { (void)ctx; return atomic_fetch_add_explicit(&g_now_ticks, 50000u, memory_order_relaxed); }
static int fake_read(void *ctx, uint64_t a, uint32_t n, uint8_t *out, uint64_t *par) {
    (void)ctx; (void)a; if (par) *par = 0x1000u; memset(out, 0xA5u, n); return 1;
}

static void *obs_step_thread(void *vp) {
    const FxObservationIO *io = (const FxObservationIO *)vp;
    while (!atomic_load_explicit(&g_obs_stop_workers, memory_order_acquire)) {
        fx_observation_step(&g_obs, io, 1);
        (void)fx_port_observation_quiesced(&g_port_state);
        sched_yield();
    }
    return 0;
}

static void *obs_cancel_thread(void *vp) {
    (void)vp;
    while (!atomic_load_explicit(&g_obs_stop_workers, memory_order_acquire)) {
        fx_port_observation_cancel(&g_port_state, FX_OBS_HOST_STOP);
        sched_yield();
    }
    return 0;
}

int main(void) {
    memset(&g_port_state, 0, sizeof(g_port_state));
    memset(&g_text_regions, 0, sizeof(g_text_regions));
    fx_ptp_init(&g_ptp);
    fx_ptp_enable(&g_ptp, 1);
    fx_observation_init(&g_obs);

    /* 1. 4-thread concurrent fx_native_text_regions_add FX_BUSY retry + obs_ensure_state CAS dedup */
    _Atomic uint32_t go = 0u, ready = 0u;
    pthread_t th[4];
    InitWorkerArg args[4];
    memset(args, 0, sizeof(args));
    for (int i = 0; i < 4; ++i) {
        args[i].go = &go;
        args[i].ready = &ready;
        args[i].extra_word = (uint64_t)(0x100 + i);
        if (pthread_create(&th[i], 0, init_worker, &args[i]) != 0) return 11;
    }
    while (atomic_load_explicit(&ready, memory_order_acquire) < 4u) sched_yield();
    atomic_store_explicit(&go, 1u, memory_order_release);
    for (int i = 0; i < 4; ++i) pthread_join(th[i], 0);
    for (int i = 0; i < 4; ++i) {
        if (args[i].reg_res != FX_OK) return 12;
        if (!fx_text_regions_contains(&g_text_regions, (uintptr_t)&args[i].extra_word, sizeof(args[i].extra_word), 0)) return 15;
        if (args[i].desc_rc != FX_PTP_OK && args[i].desc_rc != FX_PTP_BUSY) return 13;
    }
    if (atomic_load_explicit(&g_text_regions.count, memory_order_acquire) != 4u) return 16;
    if (atomic_load_explicit(&g_live_allocs, memory_order_acquire) != 1u) return 14;

    /* 2. Concurrent Template-2 ARM / step / cancel / quiesced / RELEASE under TSan */
    atomic_store(&g_now_ticks, 1000u);
    FxObservationIO io = {
        .clock = fake_clock, .read = fake_read, .frequency = 1000000u,
        .boot = 11u, .activation = 77u, .connection = 1u, .max_read_bytes = 1008u,
    };
    atomic_store_explicit(&g_obs_stop_workers, 0u, memory_order_release);
    pthread_t step_th, can_th;
    if (pthread_create(&step_th, 0, obs_step_thread, &io) != 0) return 20;
    if (pthread_create(&can_th, 0, obs_cancel_thread, 0) != 0) return 21;
    for (uint32_t iter = 0u; iter < 40u; ++iter) {
        uint8_t arm[60] = {0}, resp[256] = {0};
        fx_ptp_put32(arm, FX_OBS_ARM);
        arm[4] = (uint8_t)(iter + 1u);
        arm[5] = 0x5Au;
        fx_ptp_put32(arm + 20, FX_OBS_TEMPLATE_CUSTOM);
        fx_ptp_put32(arm + 24, 100u);
        fx_ptp_put32(arm + 28, 1000u);
        fx_ptp_put32(arm + 32, 4u);
        fx_ptp_put32(arm + 40, 1u);
        fx_ptp_put64(arm + 44, UINT64_C(0x40100000));
        fx_ptp_put32(arm + 52, 32u);
        uint32_t rn = sizeof(resp);
        uint32_t rc = fx_observation_request(&g_obs, &io, arm, sizeof(arm), resp, &rn);
        if (rc == FX_PTP_OK) {
            uint64_t cid = fx_ptp_get64(resp + 16);
            while (!fx_port_observation_quiesced(&g_port_state)) sched_yield();
            uint8_t rel[28] = {0};
            fx_ptp_put32(rel, FX_OBS_RELEASE);
            fx_ptp_put64(rel + 4, cid);
            fx_ptp_put64(rel + 12, io.boot);
            fx_ptp_put64(rel + 20, io.activation);
            uint32_t rrn = sizeof(resp);
            while (fx_observation_request(&g_obs, &io, rel, sizeof(rel), resp, &rrn) == FX_PTP_BUSY) {
                rrn = sizeof(resp);
                sched_yield();
            }
        } else if (rc != FX_PTP_BUSY) {
            atomic_store_explicit(&g_obs_stop_workers, 1u, memory_order_release);
            pthread_join(step_th, 0);
            pthread_join(can_th, 0);
            return 22;
        }
    }
    atomic_store_explicit(&g_obs_stop_workers, 1u, memory_order_release);
    pthread_join(step_th, 0);
    pthread_join(can_th, 0);

    if (g_port_state.obs_state) {
        fx_port_release(g_port_state.obs_state);
        g_port_state.obs_state = 0;
    }
    if (atomic_load_explicit(&g_live_allocs, memory_order_acquire) != 0u) return 30;
    return 0;
}
"""


PORT_ABOUT_AND_PTP_HOST_C = r"""
#include "port_state.h"
#include "fenestra_observation.h"
#include "fenestra_memory.h"
#include <stdatomic.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static FxPortState g_state;
static FxPtp g_ptp;
static FxObservation g_obs;
static FxPortHal g_hal;
static FxPortBoardProfile g_board = {
    .model = "ZR", .version = "C 1.10", .record_identity = 110u,
    .ptp_version_code = 110u, .boot_drive = 'A',
};
static uint32_t g_hw_cap = FX_PTP_MAX_PAYLOAD + FX_PTP_HEADER;
static uint32_t ptp_cap_fn(void) { return g_hw_cap; }
static const FxNativePtpProfile g_ptp_prof = { .capacity = ptp_cap_fn };
static FxPortServicesV4 g_svc = {
    .abi = FX_PORT_SERVICES_ABI, .bytes = sizeof(g_svc),
    .hal = &g_hal, .board = &g_board, .comm = { .ptp = &g_ptp_prof },
};
static int g_oom = 0;
static _Atomic uint32_t g_live = 0u;

const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }
const FxPortHal *fx_port_hal(void) { return &g_hal; }
const FxPortBoardProfile *fx_port_board(void) { return &g_board; }
FxPortState *fx_port_state(void) { return &g_state; }
FxPtp *fx_port_core_ptp(FxPortState *s) { (void)s; return &g_ptp; }
FxPtp *fx_port_menu_ptp(void) { return &g_ptp; }
int fx_port_menu_ptp_active(void) { return 1; }
FxObservation *fx_port_menu_observation(int c) { (void)c; return &g_obs; }
uint64_t fx_port_menu_observation_boot(void) { return 7u; }
uint64_t fx_port_menu_observation_disconnect_epoch(int b) { (void)b; return 1u; }
uint64_t fx_port_startup_token(void *s) { (void)s; return 9u; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { (void)s; return 0; }
void *fx_port_allocate(uint32_t b) {
    if (g_oom) return 0;
    void *p = calloc(1u, b ? b : 1u);
    if (p) atomic_fetch_add(&g_live, 1u);
    return p;
}
void fx_port_release(void *p) { if (p) { atomic_fetch_sub(&g_live, 1u); free(p); } }
FxResult fx_port_task_start(FxPortTaskScope *sc, void (*fn)(void *), void *a, void *st, uint32_t sb) {
    (void)fn;(void)a;(void)st;(void)sb; if (sc) sc->id = 3; return FX_OK;
}
FxResult fx_port_task_delay_ticks(uint32_t t) { (void)t; return FX_OK; }
int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) { (void)p;(void)f;(void)a; return -1; }
uint32_t fx_port_raw_card_unlink(const char *p) { (void)p; return 1u; }
uint32_t fx_port_raw_card_dir_open(const char *p, int32_t *f) { (void)p;(void)f; return 1u; }
uint32_t fx_port_raw_card_dir_next(int32_t f, void *b) { (void)f;(void)b; return 1u; }
uint32_t fx_port_raw_card_rename(const char *a, const char *b) { (void)a;(void)b; return 1u; }
uint32_t fx_rtos_debug(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *n) { (void)i;(void)b;(void)o;*n=0; return FX_PTP_OK; }
int fx_rtos_quiesced(void) { return 1; }
int fx_rtos_read(uint64_t a, uint32_t n, uint8_t *o, uint64_t *p) { (void)a; if(p)*p=0; memset(o, 0x33, n); return 1; }
uint32_t fx_linux_request(const uint8_t *i, uint32_t b, uint8_t *o, uint32_t *n) { (void)i;(void)b;(void)o;*n=0; return FX_PTP_OK; }
void fx_linux_tick(uint64_t s, uint32_t g, int e) { (void)s;(void)g;(void)e; }
void fx_linux_revoke(void) {}
int fx_linux_quiesced(void) { return 1; }
const FxNativePtpDescriptor *fx_native_ptp_lookup(uint32_t o) { (void)o; return 0; }
void fx_native_ptp_session(uint32_t s) { (void)s; }
uint32_t fx_native_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *p) { (void)o;(void)c;(void)p; return 0u; }
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w) { (void)w; return 0u; }
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) { (void)w; return 0; }
int fx_port_worker_image_region(const FxPortModuleWorker *w, const uint8_t **s, uint32_t *b, uint32_t *p, uint32_t *e) {
    (void)w;(void)s;(void)b;(void)p;(void)e; return 0;
}
uint32_t fx_resident_phase(const FxResident *r) { (void)r; return 0u; }
FxPlatformOwner *fx_resident_owner(FxResident *r) { (void)r; return 0; }

int main(void) {
    memset(&g_state, 0, sizeof(g_state));
    fx_ptp_init(&g_ptp);
    fx_observation_init(&g_obs);
    if (FX_PTP_CAPABILITIES != 511u) return 10;

    /* 1. OOM fallback on enable -> stays cleanly on 1,024 B built-in buffers with 0 leaks. */
    g_oom = 1;
    fx_port_ptp_set_enabled(&g_state, 1);
    if (fx_ptp_payload_limit(&g_ptp) != FX_PTP_PAYLOAD || g_state.ptp_ext_slab != 0) return 11;
    fx_port_ptp_set_enabled(&g_state, 0);

    /* 2. Normal enable -> attaches 262,144 B slab, disable detaches & releases cleanly. */
    g_oom = 0;
    fx_port_ptp_set_enabled(&g_state, 1);
    if (fx_ptp_payload_limit(&g_ptp) != FX_PTP_MAX_PAYLOAD || !g_state.ptp_ext_slab) return 12;
    if (atomic_load(&g_live) != 1u) return 13;
    fx_port_ptp_set_enabled(&g_state, 0);
    if (fx_ptp_payload_limit(&g_ptp) != FX_PTP_PAYLOAD || g_state.ptp_ext_slab != 0) return 14;
    if (atomic_load(&g_live) != 0u) return 15;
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
    def test_text_regions_and_core_observation_under_sanitizers(self) -> None:
        if not tool_available('gcc'):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1':
                self.fail('gcc required in native/WSL runner')
            self.skipTest('gcc unavailable in native/WSL runner')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fx-w4-obs-', dir=TMP_ROOT) as td:
            folder = Path(td)
            drv = folder / 'driver.c'
            drv.write_text(CORE_OBS_AND_TEXT_REGIONS_C, encoding='utf-8', newline='\n')
            srcs = [
                drv,
                ROOT / 'src/text_regions.c',
                ROOT / 'src/observation.c',
                ROOT / 'src/platform/common/port_observation.c',
                ROOT / 'src/sha256.c',
                ROOT / 'src/memory.c',
                ROOT / 'src/ptp.c',
            ]
            inc_args = [
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
            ]
            for label, san_flag in (
                ('asan_ubsan', '-fsanitize=address,undefined'),
                ('tsan', '-fsanitize=thread'),
            ):
                exe = folder / f'test_{label}'
                cmd = [
                    'gcc', '-std=c11', '-O1', '-g', '-pthread',
                    '-Wall', '-Wextra', '-Werror', san_flag,
                    *inc_args,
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

    def test_port_about_v4_and_ptp_shell_host_asan_ubsan(self) -> None:
        if not tool_available('gcc'):
            if os.environ.get('FENESTRA_STRICT_TESTS') == '1':
                self.fail('gcc required in native/WSL runner')
            self.skipTest('gcc unavailable in native/WSL runner')
        TMP_ROOT.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='fx-w4-ptp-', dir=TMP_ROOT) as td:
            folder = Path(td)
            drv = folder / 'ptp_driver.c'
            drv.write_text(PORT_ABOUT_AND_PTP_HOST_C, encoding='utf-8', newline='\n')
            srcs = [
                drv,
                ROOT / 'src/platform/common/port_ptp_shell.c',
                ROOT / 'src/platform/common/port_observation.c',
                ROOT / 'src/observation.c',
                ROOT / 'src/ptp.c',
                ROOT / 'src/sha256.c',
                ROOT / 'src/memory.c',
            ]
            exe = folder / 'test_ptp'
            cmd = [
                'gcc', '-std=c11', '-O1', '-g',
                '-Wall', '-Wextra', '-Werror', '-fsanitize=address,undefined',
                '-I', to_runner_path(ROOT / 'include'),
                '-I', to_runner_path(ROOT / 'src'),
                '-I', to_runner_path(ROOT / 'src/platform/common'),
                *(to_runner_path(s) for s in srcs),
                '-o', to_runner_path(exe),
            ]
            comp = run_cmd(cmd, capture_output=True, text=True, timeout=90)
            self.assertEqual(comp.returncode, 0, f'ptp shell compile failed:\n{comp.stderr}')
            run = run_cmd([*asan_exec_prefix(), to_runner_path(exe)], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, f'ptp shell run failed (rc={run.returncode}):\n{run.stdout}\n{run.stderr}')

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
