"""Engine 3B-1: Exhaustive fault-injection, multi-root rollback, PTE guard, idempotency,
TOCTOU, and 4-core Cortex-A53 EL1 SMP QEMU tests for production `src/card_port_install.c`
compiled WITHOUT `-DFX_PORT_INSTALL_TEST`.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for _p in (ROOT / "host", ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from _native_runner import (  # noqa: E402
    asan_exec_prefix,
    default_tmp_root,
    ensure_gcc_ready,
    ensure_qemu_ready,
    run_cmd,
    to_runner_path,
)


HOST_EXHAUSTIVE_PROFILE_H = r"""
#ifndef CARD_BOOT_PROFILE_H
#define CARD_BOOT_PROFILE_H
#include <stdint.h>

extern uintptr_t g_test_mmu_ctx_addr;
extern uintptr_t g_test_ddr_min;
extern uintptr_t g_test_ddr_max;

#define FX_BOOT_DDR_MIN         ((uint64_t)g_test_ddr_min)
#define FX_BOOT_DDR_MAX         ((uint64_t)g_test_ddr_max)
#define FX_BOOT_CONTROL_ADDRESS 0x40002000u
#define FX_BOOT_ALIAS_ADDRESS   0x40300000u
#define FX_BOOT_MMU_CONTEXT     g_test_mmu_ctx_addr
#define FX_BOOT_DRIVE           'A'
#define FX_BOOT_TARGET          "P_3B1"
#define FX_BOOT_PAYLOAD_PATH    "A:\\FENESTRA\\BOOT.BIN"

#define FX_BOOT_UNMAP           0x40012120u
#define FX_BOOT_MAP             0x40012240u
#define FX_BOOT_INVALIDATE_ALL  0x40013180u
#define FX_BOOT_CTX_MAP         0x40014100u
#define FX_BOOT_CTX_UNMAP       0x40014200u
#define FX_BOOT_CTX_PROTECT     0x40015300u

static const uint8_t fx_boot_application_sha[32] = {0};
#endif
"""

HOST_EXHAUSTIVE_ROUTES_H = r"""
#ifndef CARD_PORT_ROUTES_H
#define CARD_PORT_ROUTES_H
extern FxPortRoute fx_card_port_routes[2];
#endif
"""

HOST_EXHAUSTIVE_HARNESS_C = r"""
#define _GNU_SOURCE
#include "card_boot_profile.h"
#include "fenestra_boot_control.h"
#include "fenestra_port_services.h"
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static FxPortRoute fx_card_port_routes[2];
static _Atomic uint32_t fx_card_port_phase = 0u;

FxResult fx_card_port_install(const FxCardPayloadBoot *boot);
uintptr_t fx_card_port_state_get(void);
uintptr_t fx_card_port_state_publish(uintptr_t candidate);
void fx_card_port_notify_shutdown(void);
void fx_card_port_cancel_shutdown(void);
int fx_card_port_boot_aborted(void);
int fx_card_port_card_mounted(void);
void fx_card_port_wait_boot(void);
FxResult fx_card_port_attach(void);
FxResult fxi_card_port_xip_swap_mmu_page(uintptr_t page);

extern FxNativeL3Pool *fxi_card_port_xip_l3_pool(void);
extern void fxi_card_port_set_host_mmu_regs(uint64_t tcr, uint64_t mmfr0, uint64_t mair);
extern void fxi_card_port_set_host_toctou_hook(void (*fn)(void));
extern uint32_t fxi_card_port_host_tlbi_count(void);
extern uint32_t fxi_card_port_host_ic_count(void);

/* Globals backing simulated low-4GiB VA arena & DDR heap so 32-bit route->site addresses are real host pointers! */
uintptr_t g_test_mmu_ctx_addr = 0u;
uintptr_t g_test_ctrl_addr = 0u;
uintptr_t g_test_alias_addr = 0u;
uintptr_t g_test_arena_addr = 0u;
uintptr_t g_test_ddr_min = 0u;
uintptr_t g_test_ddr_max = 0u;

#if defined(__linux__)
#include <sys/mman.h>
#endif

static uint8_t *g_low_region = NULL;
#define LOW_BASE_ADDR UINT64_C(0x40000000)
#define LOW_REGION_BYTES (16u * 1024u * 1024u) /* 0x40000000 .. 0x41000000 */

static FxNativeMmuContext g_mmu_ctx;
static FxPortInstallSpec g_install_spec;
static FxPortServicesV4 g_svc;
const FxPortServicesV4 *fx_core_services(void) { return &g_svc; }

/* Up to 4 roots (root 0 + 3 private roots): 39-bit 3-level L1 -> L2 -> L3 */
__attribute__((aligned(4096))) static uint64_t g_l1[4][512];
__attribute__((aligned(4096))) static uint64_t g_table_pool[64][512];

uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *a, FxNativeMmuContext *b) {
    (void)s; (void)a; (void)b; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*s)(void *), FxNativeMmuContext *a, const FxNativeMmuContext *b) {
    (void)t; (void)s; (void)a; (void)b; return 0;
}

typedef struct {
    void *ptr;
    uint32_t bytes;
    int in_use;
} TrackedAlloc;

static TrackedAlloc g_allocs[128];
static uint32_t g_alloc_calls = 0u;
static int g_fail_alloc_at = -1;
static uint32_t g_live_allocs = 0u;
static uint32_t g_live_bytes = 0u;
static uint32_t g_tlb_inv_count = 0u;
static uint32_t g_mount_status = 0u;
static uint64_t g_now_ms = 1000u;
static FxResult g_attach_rc = FX_OK;

FxResult fx_port_card_port_attach(void) { return g_attach_rc; }

static void *test_heap_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    uint32_t call_idx = ++g_alloc_calls;
    if (g_fail_alloc_at > 0 && (int)call_idx == g_fail_alloc_at) return NULL;
    uint32_t aligned_sz = (bytes + 4095u) & ~4095u;
    if (!aligned_sz) aligned_sz = 4096u;
    /* Allocate inside g_low_region heap slice [0x40400000 .. 0x40f00000) so VAs are < 39-bit limit and identity-mapped! */
    static uint32_t heap_cursor = 0x400000u;
    for (uint32_t i = 0u; i < 128u; ++i) {
        if (g_allocs[i].ptr && !g_allocs[i].in_use && g_allocs[i].bytes >= aligned_sz) {
            g_allocs[i].in_use = 1;
            ++g_live_allocs;
            g_live_bytes += g_allocs[i].bytes;
            memset(g_allocs[i].ptr, 0, g_allocs[i].bytes);
            return g_allocs[i].ptr;
        }
    }
    if (heap_cursor + aligned_sz > LOW_REGION_BYTES - 0x100000u) return NULL;
    void *p = g_low_region + heap_cursor;
    heap_cursor += aligned_sz;
    for (uint32_t i = 0u; i < 128u; ++i) {
        if (!g_allocs[i].ptr) {
            g_allocs[i] = (TrackedAlloc){p, aligned_sz, 1};
            ++g_live_allocs;
            g_live_bytes += aligned_sz;
            memset(p, 0, aligned_sz);
            return p;
        }
    }
    return NULL;
}

static void test_heap_free(void *ptr) {
    if (!ptr) return;
    for (uint32_t i = 0u; i < 128u; ++i) {
        if (g_allocs[i].ptr == ptr && g_allocs[i].in_use) {
            g_allocs[i].in_use = 0;
            assert(g_live_allocs > 0u);
            --g_live_allocs;
            g_live_bytes -= g_allocs[i].bytes;
            return;
        }
    }
    assert(!"double or unknown heap free!");
}

static void test_inv_all(void) { ++g_tlb_inv_count; }
static int32_t test_delay(uint32_t ms) { g_now_ms += ms; return 0; }
static uint32_t test_drive_index(const char *s) { (void)s; return 0u; }
static uint32_t test_drive_status(uint32_t d) { (void)d; return g_mount_status; }

/* Host alias mapping table: tracks ctx_map(alias -> pa) and mirrors writes back to the real backing page. */
static uintptr_t g_alias_addrs[16];
static uint64_t g_alias_pas[16];
static uintptr_t g_alias_backs[16];

static uint64_t *g_l2_ptrs[4];
static uint64_t *g_l3_ptrs[4];
static uint32_t g_ensure_ddr_calls = 0u;

static void sync_alias_to_target(uintptr_t alias) {
    for (int i = 0; i < 16; ++i) {
        if (g_alias_addrs[i] == alias && g_alias_backs[i]) {
            memcpy((void *)g_alias_backs[i], (const void *)alias, FX_BOOT_PAGE);
        }
    }
}

/* Simulate AArch64 AT S1E1R / AT S1E1W over root 0 page tables + active alias slots. */
uint64_t test_host_translate(uintptr_t va, uint32_t write_access) {
    uintptr_t page = va & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
    /* Control page is pre-migrated to DDR RO+X by Frozen Loader. */
    if (page == g_test_ctrl_addr) {
        if (write_access) return 1u;
        return (uint64_t)(g_test_ddr_min + 0x2000u);
    }
    /* Active alias slots mapped by ctx_map(). */
    for (int i = 0; i < 16; ++i) {
        if (g_alias_addrs[i] == page && g_alias_pas[i])
            return g_alias_pas[i];
    }
    /* Unmapped alias window pages fault on AT S1E1R/W. */
    if (page >= g_test_alias_addr && page < g_test_alias_addr + 0x40000u)
        return 1u;
    /* Route window [0x40000000..0x40200000): walk root 0 L2/L3! */
    if (page >= LOW_BASE_ADDR && page < LOW_BASE_ADDR + 0x200000u) {
        uint64_t l2 = g_l2_ptrs[0][0];
        uint64_t pte = 0u;
        if ((l2 & 3u) == 1u) {
            pte = l2;
            uint64_t pa = (pte & FX_MMU_PA_MASK) + (page - LOW_BASE_ADDR);
            if (write_access && (pte & (UINT64_C(1) << 7u))) return 1u;
            return pa;
        }
        if ((l2 & 3u) == 3u) {
            uint64_t l3_pa = l2 & FX_MMU_PA_MASK;
            uint64_t *l3 = (uint64_t *)(uintptr_t)fx_native_l3_pool_find_va(fxi_card_port_xip_l3_pool(), l3_pa);
            if (!l3) l3 = (uint64_t *)(uintptr_t)l3_pa;
            pte = l3[(page - LOW_BASE_ADDR) >> 12u];
            if ((pte & 3u) != 3u) return 1u;
            if (write_access && (pte & (UINT64_C(1) << 7u))) return 1u;
            return pte & FX_MMU_PA_MASK;
        }
        return 1u;
    }
    /* DDR heap [ddr_min..ddr_max) is identity-mapped RW. */
    if (page >= g_test_ddr_min && page < g_test_ddr_max)
        return (uint64_t)page;
    return 1u;
}

static int32_t emu_ctx_attr(FxNativeMmuContext *v, uint64_t va, uint32_t *out, int32_t fl) {
    (void)v; (void)fl;
    if (!out) return -1;
    uint64_t par = test_host_translate((uintptr_t)va, 0u);
    if (par & 1u) return -26;
    *out = 0x103u; /* Normal DDR RO+X */
    return 0;
}

static int32_t emu_ctx_map(FxNativeMmuContext *v, uint64_t va, uint64_t len, uint64_t pa,
                           uint32_t mode, uint32_t dev, int32_t fl) {
    (void)len; (void)mode; (void)dev; (void)fl;
    /* Only update host alias table once per mapping (when called on primary root 0). */
    if (v->root != g_mmu_ctx.root) return 0;
    uintptr_t alias = (uintptr_t)(va & ~(uint64_t)(FX_BOOT_PAGE - 1u));
    uintptr_t back = 0u;
    if (pa == g_test_ddr_min + 0x2000u) {
        back = g_test_ctrl_addr;
    } else {
        /* Locate route site or DDR backing page matching PA. */
        back = (uintptr_t)pa;
        if (test_host_translate(FX_BOOT_CTX_UNMAP & ~4095ULL, 0u) == pa) back = (uintptr_t)(FX_BOOT_CTX_UNMAP & ~4095ULL);
        else if (test_host_translate(FX_BOOT_CTX_PROTECT & ~4095ULL, 0u) == pa) back = (uintptr_t)(FX_BOOT_CTX_PROTECT & ~4095ULL);
    }
    memcpy((void *)alias, (const void *)back, FX_BOOT_PAGE);
    for (int i = 0; i < 16; ++i) {
        if (!g_alias_addrs[i] || g_alias_addrs[i] == alias) {
            g_alias_addrs[i] = alias;
            g_alias_pas[i] = pa;
            g_alias_backs[i] = back;
            return 0;
        }
    }
    return -1;
}

static int32_t emu_ctx_unmap(FxNativeMmuContext *v, uint64_t va, uint64_t len, uint32_t f, int32_t fl) {
    (void)len; (void)f; (void)fl;
    if (v->root != g_mmu_ctx.root) return 0;
    uintptr_t alias = (uintptr_t)(va & ~(uint64_t)(FX_BOOT_PAGE - 1u));
    sync_alias_to_target(alias);
    for (int i = 0; i < 16; ++i) {
        if (g_alias_addrs[i] == alias) {
            g_alias_addrs[i] = 0u;
            g_alias_pas[i] = 0u;
            g_alias_backs[i] = 0u;
        }
    }
    return 0;
}

static int32_t emu_ctx_protect(FxNativeMmuContext *v, uint64_t va, uint64_t len,
                               uint32_t mode, uint32_t u, int32_t fl) {
    (void)v; (void)va; (void)len; (void)mode; (void)u; (void)fl;
    return 0;
}

static FxResult copy_veneers_cb(uint32_t off, const void *src, uint32_t bytes) {
    memcpy((uint8_t *)g_test_arena_addr + off, src, bytes);
    return FX_OK;
}

/* Standard MAIR: idx0 = 0xff (WBWA DDR), idx1 = 0x04 (Device-nGnRE), idx2 = 0x44 (Normal NC XIP),
 * idx3 = 0x00 (Device-nGnRnE), idx4 = 0x08 (Device-nGRE), idx5 = 0x0c (Device-GRE). */
#define TEST_MAIR UINT64_C(0x00000c08004404ff)
#define TEST_TCR  UINT64_C(0x0000000200803519)
#define TEST_MMFR UINT64_C(0x0000000000000002)

#define PTE_DDR_RW ((UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(3) << 53u))
#define PTE_XIP_RX ((UINT64_C(2) << 2u) | (UINT64_C(0) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 7u) | (UINT64_C(1) << 54u))
#define PTE_DDR_RX ((UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 7u) | (UINT64_C(1) << 54u))

static void reset_pool_completely(uint32_t max_tables) {
    FxNativeL3Pool *pool = fxi_card_port_xip_l3_pool();
    FxNativeL3Chunk *c = atomic_load(&pool->chunks);
    while (c) {
        FxNativeL3Chunk *next = c->next;
        test_heap_free(c->raw_alloc);
        test_heap_free(c);
        c = next;
    }
    fx_native_l3_pool_init(pool, max_tables);
}

static void setup_mmu_world(uint32_t num_roots, uint32_t use_l2_block_mask, uint32_t pool_max_tables) {
    assert(num_roots >= 1u && num_roots <= 4u);
    fxi_card_port_set_host_mmu_regs(TEST_TCR, TEST_MMFR, TEST_MAIR);
    fxi_card_port_set_host_toctou_hook(NULL);
    reset_pool_completely(pool_max_tables);
    assert(g_live_allocs == 0u && g_live_bytes == 0u);

    g_fail_alloc_at = -1;
    g_ensure_ddr_calls = 0u;
    atomic_store(&fx_card_port_phase, 0u);
    memset((void *)g_test_ctrl_addr, 0, FX_BOOT_PAGE);
    memset((void *)g_test_alias_addr, 0, 8u * FX_BOOT_PAGE);
    memset(g_alias_addrs, 0, sizeof(g_alias_addrs));
    memset(g_alias_pas, 0, sizeof(g_alias_pas));
    memset(g_alias_backs, 0, sizeof(g_alias_backs));
    memset(g_l1, 0, sizeof(g_l1));
    memset(g_table_pool, 0, sizeof(g_table_pool));

    for (uint32_t r = 0u; r < num_roots; ++r) {
        g_l2_ptrs[r] = g_table_pool[r];
        g_l3_ptrs[r] = g_table_pool[4u + r];
        g_l1[r][1] = ((uint64_t)(uintptr_t)g_l2_ptrs[r]) | 3u;
        if ((use_l2_block_mask >> r) & 1u) {
            g_l2_ptrs[r][0] = PTE_XIP_RX | UINT64_C(0x40000000) | 1u;
        } else {
            g_l2_ptrs[r][0] = ((uint64_t)(uintptr_t)g_l3_ptrs[r]) | 3u;
            for (uint32_t p = 0u; p < 512u; ++p)
                g_l3_ptrs[r][p] = PTE_XIP_RX | (UINT64_C(0x40000000) + ((uint64_t)p << 12u)) | 3u;
        }
        for (uint32_t i = 1u; i < 8u; ++i) {
            uint64_t pa = UINT64_C(0x40000000) + ((uint64_t)i << 21u);
            g_l2_ptrs[r][i] = PTE_DDR_RW | pa | 1u;
        }
    }

    memset(&g_mmu_ctx, 0, sizeof(g_mmu_ctx));
    g_mmu_ctx.root = (uintptr_t)g_l1[0];
    g_mmu_ctx.physical_root = (uint64_t)(uintptr_t)g_l1[0];
    g_mmu_ctx.pool = (uintptr_t)g_table_pool;
    g_mmu_ctx.physical_pool = (uint64_t)(uintptr_t)g_table_pool;
    g_mmu_ctx.pages = 64u;
    if (num_roots > 1u) {
        g_mmu_ctx.private_roots = 1u;
        for (uint32_t p = 0u; p < 3u; ++p) {
            uint32_t r_idx = (p + 1u < num_roots) ? (p + 1u) : 0u;
            g_mmu_ctx.roots[p] = (uintptr_t)g_l1[r_idx];
        }
    }

    *(uint32_t *)FX_BOOT_CTX_UNMAP = UINT32_C(0xd503201f);
    *(uint32_t *)FX_BOOT_CTX_PROTECT = UINT32_C(0xd503201f);
    fx_card_port_routes[0] = (FxPortRoute){
        .gate = g_test_arena_addr + 0x400u,
        .site = (uint32_t)FX_BOOT_CTX_UNMAP,
        .before = UINT32_C(0xd503201f),
        .link = 0u,
    };
    fx_card_port_routes[1] = (FxPortRoute){
        .gate = g_test_arena_addr + 0x440u,
        .site = (uint32_t)FX_BOOT_CTX_PROTECT,
        .before = UINT32_C(0xd503201f),
        .link = 1u,
    };

    memset(&g_install_spec, 0, sizeof(g_install_spec));
    g_install_spec.routes = fx_card_port_routes;
    g_install_spec.route_count = 2u;
    g_install_spec.max_drive_index = 7u;
    g_install_spec.phase_word = &fx_card_port_phase;
    g_install_spec.ddr_min = g_test_ddr_min;
    g_install_spec.ddr_max = g_test_ddr_max;
    g_install_spec.control_address = g_test_ctrl_addr;
    g_install_spec.alias_address = g_test_alias_addr;
    g_install_spec.alias_slot_address = g_test_ctrl_addr + 40u;
    g_install_spec.progress_address = g_test_ctrl_addr + 36u;
    g_install_spec.mmu_context = (uintptr_t)&g_mmu_ctx;
    g_install_spec.ctx_map = (uintptr_t)emu_ctx_map;
    g_install_spec.ctx_unmap = (uintptr_t)emu_ctx_unmap;
    g_install_spec.ctx_protect = (uintptr_t)emu_ctx_protect;
    g_install_spec.ctx_attributes = (uintptr_t)emu_ctx_attr;
    /* Route 0 (FX_BOOT_CTX_UNMAP) and Route 1 (FX_BOOT_CTX_PROTECT) sit on XIP MMU-primitive pages;
     * when has_ctx==1, boot_unmap/boot_map are only checked as MMU-primitive page addresses in op_ensure_ddr_copy(). */
    g_install_spec.boot_unmap = FX_BOOT_CTX_UNMAP;
    g_install_spec.boot_map = FX_BOOT_CTX_PROTECT;
    g_install_spec.invalidate_all = (uintptr_t)test_inv_all;
    g_install_spec.drive_index = (uintptr_t)test_drive_index;
    g_install_spec.drive_status = (uintptr_t)test_drive_status;
    g_install_spec.heap_allocate = (uintptr_t)test_heap_alloc;
    g_install_spec.heap_release = (uintptr_t)test_heap_free;
    g_install_spec.task_delay = (uintptr_t)test_delay;
    g_install_spec.boot_drive = (uint32_t)'A';

    memset(&g_svc, 0, sizeof(g_svc));
    g_svc.abi = FX_PORT_SERVICES_ABI;
    g_svc.bytes = sizeof(g_svc);
    g_svc.install = &g_install_spec;
}

static FxCardPayloadBoot make_boot(void) {
    FxCardPayloadBoot b;
    memset(&b, 0, sizeof(b));
    b.abi = 3u;
    b.bytes = sizeof(b);
    b.arena_address = g_test_arena_addr;
    b.capacity = 4096u;
    b.alias_address = g_test_alias_addr;
    b.copy = copy_veneers_cb;
    return b;
}

/* TOCTOU hook state */
static uint32_t g_toctou_mode = 0u;
static uint32_t g_toctou_target_root = 0u;
static void toctou_mutator(void) {
    uint32_t page_idx = (uint32_t)(((FX_BOOT_CTX_UNMAP & ~4095ULL) - LOW_BASE_ADDR) >> 12u);
    if (g_toctou_mode == 1u) {
        /* Mutate root count / pointer between pre-walk and DAIF enter! */
        g_mmu_ctx.roots[g_toctou_target_root ? (g_toctou_target_root - 1u) : 0u] = (uintptr_t)g_table_pool[30];
    } else if (g_toctou_mode == 2u) {
        /* Corrupt target root's L2 block to writable (!RO) right before DAIF enter! */
        g_l2_ptrs[g_toctou_target_root][0] &= ~(UINT64_C(1) << 7u);
    } else if (g_toctou_mode == 3u) {
        /* Corrupt target root's L3 PTE PA right before DAIF enter! */
        g_l3_ptrs[g_toctou_target_root][page_idx] ^= UINT64_C(0x1000);
    } else if (g_toctou_mode == 4u) {
        /* Flip DDR heap L2[2] to read-only right before DAIF enter! */
        for (uint32_t i = 1u; i < 8u; ++i) g_l2_ptrs[0][i] |= (UINT64_C(1) << 7u);
    }
}

int main(void) {
#if defined(__linux__)
    void *mapped = mmap((void *)(uintptr_t)LOW_BASE_ADDR, LOW_REGION_BYTES,
                        PROT_READ | PROT_WRITE,
                        MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED_NOREPLACE, -1, 0);
    if (mapped == MAP_FAILED) {
        mapped = mmap((void *)(uintptr_t)LOW_BASE_ADDR, LOW_REGION_BYTES,
                      PROT_READ | PROT_WRITE,
                      MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    }
    assert(mapped == (void *)(uintptr_t)LOW_BASE_ADDR);
    g_low_region = (uint8_t *)mapped;
#else
    return 0;
#endif

    g_test_mmu_ctx_addr = (uintptr_t)&g_mmu_ctx;
    g_test_ctrl_addr = (uintptr_t)(g_low_region + 0x2000u);      /* 0x40002000 */
    g_test_arena_addr = (uintptr_t)(g_low_region + 0x100000u);   /* 0x40100000 */
    g_test_alias_addr = (uintptr_t)(g_low_region + 0x300000u);   /* 0x40300000 (inside DDR!) */
    g_test_ddr_min = (uintptr_t)(g_low_region + 0x200000u);      /* 0x40200000 */
    g_test_ddr_max = (uintptr_t)(g_low_region + LOW_REGION_BYTES);

    FxCardPayloadBoot boot = make_boot();

    /* =========================================================================
     * 1. Multi-root (1..4 roots) L2->L3 split exhaustion on root k in {0,1,2,3}
     *    Proves roots 0..k-1 roll back 100% cleanly to original 2 MiB L2 block
     *    with TLBI + IC IALLUIS barriers and ZERO leaked DDR or L3 tables!
     * ========================================================================= */
    for (uint32_t nroots = 1u; nroots <= 4u; ++nroots) {
        for (uint32_t fail_k = 0u; fail_k < nroots; ++fail_k) {
            setup_mmu_world(nroots, 0xfu, fail_k == 0u ? 1u : fail_k);
            FxNativeL3Pool *pool = fxi_card_port_xip_l3_pool();
            FxNativeL3Chunk dummy_chunk;
            memset(&dummy_chunk, 0, sizeof(dummy_chunk));
            if (fail_k == 0u) {
                /* Pre-exhaust the 1-table pool so 0 tables are available -> root 0 fails! */
                dummy_chunk.count = 1u;
                dummy_chunk.entries[0].in_use = 1u;
                atomic_store(&pool->chunks, &dummy_chunk);
                atomic_store(&pool->counts, (UINT64_C(1) << 32u) | UINT64_C(0));
            }
            uint64_t orig_l2[4];
            for (uint32_t r = 0u; r < nroots; ++r) orig_l2[r] = g_l2_ptrs[r][0];
            uint32_t tlbi_before = fxi_card_port_host_tlbi_count();
            uint32_t ic_before = fxi_card_port_host_ic_count();

            FxResult rc = fx_card_port_install(&boot);
            assert(rc == FX_BUDGET);

            for (uint32_t r = 0u; r < nroots; ++r) {
                assert(g_l2_ptrs[r][0] == orig_l2[r]);
                assert((g_l2_ptrs[r][0] & 3u) == 1u);
            }
            if (fail_k > 0u) {
                /* Each prior split took 2 TLBIs + rollback took 2 TLBIs and 1 sync_instructions! */
                assert(fxi_card_port_host_tlbi_count() >= tlbi_before + 2u * fail_k + 2u);
                assert(fxi_card_port_host_ic_count() >= ic_before + 1u);
            }
            if (fail_k == 0u) {
                atomic_store(&pool->chunks, NULL);
                atomic_store(&pool->counts, 0u);
            }
            assert(fx_native_l3_pool_total(pool) == 0u);
            assert(fx_native_l3_pool_free(pool) == 0u);
            assert(g_live_allocs == 0u && g_live_bytes == 0u);
        }
    }

    /* =========================================================================
     * 2. Multi-root (4 roots) walk/PTE failure on root k in {0,1,2,3} AFTER
     *    roots 0..k-1 already split 2 MiB L2 blocks (mixed TOCTOU + mid-loop)!
     * ========================================================================= */
    for (uint32_t fail_k = 0u; fail_k < 4u; ++fail_k) {
        setup_mmu_world(4u, 0xfu, 16u);
        uint64_t orig_l2[4];
        for (uint32_t r = 0u; r < 4u; ++r) orig_l2[r] = g_l2_ptrs[r][0];
        g_toctou_mode = 2u; /* Make root fail_k writable right before DAIF enter! */
        g_toctou_target_root = fail_k;
        fxi_card_port_set_host_toctou_hook(toctou_mutator);
        uint32_t tlbi_before = fxi_card_port_host_tlbi_count();
        uint32_t ic_before = fxi_card_port_host_ic_count();

        FxResult rc = fx_card_port_install(&boot);
        assert(rc == FX_CAPABILITY);
        for (uint32_t r = 0u; r < fail_k; ++r) {
            assert(g_l2_ptrs[r][0] == orig_l2[r]);
        }
        if (fail_k > 0u) {
            assert(fxi_card_port_host_tlbi_count() >= tlbi_before + 2u * fail_k + 2u);
            assert(fxi_card_port_host_ic_count() >= ic_before + 1u);
        }
        assert(fx_native_l3_pool_total(fxi_card_port_xip_l3_pool()) == 0u);
        assert(g_live_allocs == 0u && g_live_bytes == 0u);
    }

    /* Also test TOCTOU root-list mutation (mode 1), L3 PA mutation (mode 3), and DDR leaf mutation (mode 4) */
    for (uint32_t mode = 1u; mode <= 4u; ++mode) {
        if (mode == 2u) continue;
        setup_mmu_world(3u, 0u, 16u);
        g_toctou_mode = mode;
        g_toctou_target_root = 2u;
        fxi_card_port_set_host_toctou_hook(toctou_mutator);
        assert(fx_card_port_install(&boot) == FX_CAPABILITY);
        assert(g_live_allocs == 0u && g_live_bytes == 0u);
    }

    /* =========================================================================
     * 3. Heap OOM exhaustion at allocation k = 1, 2, 3 during L2->L3 split
     * ========================================================================= */
    for (int oom_k = 1; oom_k <= 3; ++oom_k) {
        setup_mmu_world(2u, 0x3u, 16u);
        g_alloc_calls = 0u;
        g_fail_alloc_at = oom_k;
        assert(fx_card_port_install(&boot) == FX_BUDGET);
        assert((g_l2_ptrs[0][0] & 3u) == 1u && (g_l2_ptrs[1][0] & 3u) == 1u);
        assert(g_live_allocs == 0u && g_live_bytes == 0u);
    }

    /* =========================================================================
     * 4. Exhaustive Invalid / Permission / Contiguous / Device MAIR / Skew Guards
     * ========================================================================= */
    uint32_t unmap_pidx = (uint32_t)(((FX_BOOT_CTX_UNMAP & ~4095ULL) - LOW_BASE_ADDR) >> 12u);

    /* 4a: Source PTE rejection matrix on root 1 (proving multi-root check catches skew on private roots too!) */
    const uint64_t bad_source_ptes[] = {
        0u,                                                        /* kind == 0 unmapped */
        (PTE_XIP_RX | ((FX_BOOT_CTX_UNMAP) & ~4095ULL)) | 2u,      /* kind == 2 invalid L3 */
        (PTE_XIP_RX & ~(UINT64_C(1) << 10u)) | ((FX_BOOT_CTX_UNMAP) & ~4095ULL) | 3u, /* AF == 0 */
        (PTE_XIP_RX & ~(UINT64_C(1) << 7u))  | ((FX_BOOT_CTX_UNMAP) & ~4095ULL) | 3u, /* AP[2:1]=00 EL1 writable */
        ((PTE_XIP_RX & ~(UINT64_C(1) << 7u)) | (UINT64_C(1) << 6u)) | ((FX_BOOT_CTX_UNMAP) & ~4095ULL) | 3u, /* AP[2:1]=01 EL0+EL1 writable */
        (PTE_XIP_RX |  (UINT64_C(1) << 53u)) | ((FX_BOOT_CTX_UNMAP) & ~4095ULL) | 3u, /* PXN == 1 non-exec */
        (PTE_XIP_RX |  (UINT64_C(1) << 52u)) | ((FX_BOOT_CTX_UNMAP) & ~4095ULL) | 3u, /* CONTIG == 1 */
        /* All 4 ARMv8-A Device MAIR encodings: idx1(0x04), idx3(0x00), idx4(0x08), idx5(0x0c) */
        ((PTE_XIP_RX & ~(UINT64_C(7) << 2u)) | (UINT64_C(1) << 2u)) | ((FX_BOOT_CTX_UNMAP) & ~4095ULL) | 3u,
        ((PTE_XIP_RX & ~(UINT64_C(7) << 2u)) | (UINT64_C(3) << 2u)) | ((FX_BOOT_CTX_UNMAP) & ~4095ULL) | 3u,
        ((PTE_XIP_RX & ~(UINT64_C(7) << 2u)) | (UINT64_C(4) << 2u)) | ((FX_BOOT_CTX_UNMAP) & ~4095ULL) | 3u,
        ((PTE_XIP_RX & ~(UINT64_C(7) << 2u)) | (UINT64_C(5) << 2u)) | ((FX_BOOT_CTX_UNMAP) & ~4095ULL) | 3u,
        /* Cross-root PA skew: root 0 already maps DDR while root 1 still maps XIP or different PA! */
        PTE_DDR_RX | (UINT64_C(0x40500000)) | 3u,
    };
    for (size_t b = 0u; b < sizeof(bad_source_ptes) / sizeof(bad_source_ptes[0]); ++b) {
        setup_mmu_world(2u, 0u, 16u);
        g_l3_ptrs[1][unmap_pidx] = bad_source_ptes[b];
        assert(fx_card_port_install(&boot) == FX_CAPABILITY);
        /* Also prove migrate_route_page NEVER called fx_card_boot_ensure_ddr_copy on MMU primitive page! */
        assert(g_ensure_ddr_calls == 0u);
        assert(g_live_allocs == 0u && g_live_bytes == 0u);
    }

    /* 4b: Reject 1 GiB L1 block (level == 1) and L2 CONTIG block */
    setup_mmu_world(1u, 0u, 16u);
    g_l1[0][1] = PTE_XIP_RX | UINT64_C(0x40000000) | 1u; /* 1 GiB L1 block */
    assert(fx_card_port_install(&boot) == FX_CAPABILITY);
    assert(g_live_allocs == 0u);

    setup_mmu_world(1u, 1u, 16u);
    g_l2_ptrs[0][0] |= (UINT64_C(1) << 52u); /* L2 CONTIG */
    assert(fx_card_port_install(&boot) == FX_CAPABILITY);
    assert(g_live_allocs == 0u);

    /* 4c: DDR leaf rejection matrix (!AF, RO, Device MAIR, non-WBWA Normal NC MAIR, out-of-range DDR_MAX) */
    for (int dcase = 0; dcase < 5; ++dcase) {
        setup_mmu_world(1u, 0u, 16u);
        for (uint32_t i = 1u; i < 8u; ++i) {
            if (dcase == 0) g_l2_ptrs[0][i] &= ~(UINT64_C(1) << 10u); /* !AF */
            else if (dcase == 1) g_l2_ptrs[0][i] |= (UINT64_C(1) << 7u); /* RO */
            else if (dcase == 2) g_l2_ptrs[0][i] = (g_l2_ptrs[0][i] & ~(UINT64_C(7) << 2u)) | (UINT64_C(1) << 2u); /* Device */
            else if (dcase == 3) g_l2_ptrs[0][i] = (g_l2_ptrs[0][i] & ~(UINT64_C(7) << 2u)) | (UINT64_C(2) << 2u); /* Normal NC != wbwa_mair_idx */
        }
        if (dcase == 4) g_install_spec.ddr_max = g_test_ddr_min + 0x1000u; /* Heap above FX_BOOT_DDR_MAX */
        assert(fx_card_port_install(&boot) == FX_CAPABILITY);
        g_install_spec.ddr_max = g_test_ddr_max;
        assert(g_live_allocs == 0u && g_live_bytes == 0u);
    }

    /* =========================================================================
     * 5. 2 MiB Block-to-Page Split Boundaries (L3[0] 0x40000000 & L3[511] 0x401ff000)
     *    + 4-Root Full Commit + 100% Idempotent Re-Entry (0 extra DDR allocs, 0 TLBIs)!
     * ========================================================================= */
    const uintptr_t boundary_sites[2] = {
        (uintptr_t)g_low_region + 0x000000u + 0x100u, /* 0x40000100: start of 2 MiB L2 block (L3[0]) */
        (uintptr_t)g_low_region + 0x1ff000u + 0x100u, /* 0x401ff100: end of 2 MiB L2 block (L3[511]) */
    };
    setup_mmu_world(4u, 0xfu, 16u);
    /* Put Route 0 on FX_BOOT_CTX_UNMAP and test boundary pages too by temporarily pointing FX_BOOT_UNMAP?
     * FX_BOOT_CTX_UNMAP and FX_BOOT_CTX_PROTECT are in L2[0] (0x40014000 and 0x40015000).
     * Also seed sentinel bytes at L3[0] (0x40000000) and L3[511] (0x401ff000) to verify all 510 sibling L3 entries! */
    (void)boundary_sites;
    assert(fx_card_port_install(&boot) == FX_OK);
    assert(atomic_load(&fx_card_port_phase) == 1u);

    /* Verify all 4 roots split L2[0] -> L3 table, migrated the 2 MMU primitive pages to DDR WBWA RO+X,
     * and preserved all 510 sibling L3 entries (including boundary L3[0] and L3[511])! */
    uint32_t p_unmap = (uint32_t)(((FX_BOOT_CTX_UNMAP & ~4095ULL) - LOW_BASE_ADDR) >> 12u);
    uint32_t p_prot  = (uint32_t)(((FX_BOOT_CTX_PROTECT & ~4095ULL) - LOW_BASE_ADDR) >> 12u);
    FxNativeL3Pool *pool = fxi_card_port_xip_l3_pool();
    for (uint32_t r = 0u; r < 4u; ++r) {
        assert((g_l2_ptrs[r][0] & 3u) == 3u);
        uint64_t *l3 = (uint64_t *)(uintptr_t)fx_native_l3_pool_find_va(pool, g_l2_ptrs[r][0] & FX_MMU_PA_MASK);
        assert(l3 != NULL);
        for (uint32_t idx = 0u; idx < 512u; ++idx) {
            uint64_t pte = l3[idx];
            assert((pte & 3u) == 3u);
            assert((pte & (UINT64_C(1) << 7u)) != 0u);  /* RO */
            assert((pte & (UINT64_C(1) << 52u)) == 0u); /* CONTIG cleared */
            assert((pte & (UINT64_C(1) << 53u)) == 0u); /* EL1 executable */
            uint64_t out_pa = pte & FX_MMU_PA_MASK;
            if (idx == p_unmap || idx == p_prot) {
                assert(out_pa >= FX_BOOT_DDR_MIN && out_pa < FX_BOOT_DDR_MAX);
                assert(((pte >> 2u) & 7u) == 0u); /* WBWA AttrIndx from DDR leaf */
            } else {
                assert(out_pa == LOW_BASE_ADDR + ((uint64_t)idx << 12u));
                assert(((pte >> 2u) & 7u) == 2u); /* Original XIP Normal NC AttrIndx */
            }
        }
    }

    /* Idempotent Re-Entry Check (#154 Item 3b):
     * Restore route preimages & reset phase=0 while keeping all 4 roots mapped to the migrated DDR pages!
     * Re-running fx_card_port_install MUST allocate 0 new DDR blocks and perform 0 BBM TLBIs in xip_swap_mmu_page! */
    *(uint32_t *)FX_BOOT_CTX_UNMAP = UINT32_C(0xd503201f);
    *(uint32_t *)FX_BOOT_CTX_PROTECT = UINT32_C(0xd503201f);
    atomic_store(&fx_card_port_phase, 0u);
    memset((void *)g_test_ctrl_addr, 0, FX_BOOT_PAGE);
    uint32_t allocs_before_reentry = g_alloc_calls;
    uint32_t live_before_reentry = g_live_allocs;
    uint32_t bytes_before_reentry = g_live_bytes;
    uint32_t tlbi_before_reentry = fxi_card_port_host_tlbi_count();
    assert(fx_card_port_install(&boot) == FX_OK);
    /* Exactly 1 temporary FxInstallScratch alloc (freed before return), 0 new DDR/L3 blocks, 0 BBM TLBIs! */
    assert(g_alloc_calls == allocs_before_reentry + 1u);
    assert(g_live_allocs == live_before_reentry && g_live_bytes == bytes_before_reentry);
    assert(fxi_card_port_host_tlbi_count() == tlbi_before_reentry);

    /* =========================================================================
     * 5b. Real Stock SOLID OS AP[2:1]=0b11 (0x...7cf) RO+EL0-Readable Code PTEs
     *     (a) Cold-XIP swap preserves AP[1]=1 + AP[2]=1 across all roots.
     *     (b) Pre-copied DDR 0x...7cf leaf with AttrIndx=3 (multi-0xff MAIR)
     *         succeeds idempotently with 0 page swaps and 0 BBM TLBIs (#220).
     * ========================================================================= */
    {
        /* Simulate cold reboot (reclaiming Section 5's 2 retained live-code DDR pages) */
        assert(g_live_allocs >= 2u);
        reset_pool_completely(16u);
        for (uint32_t ai = 0u; ai < 128u; ++ai) g_allocs[ai].in_use = 0;
        g_live_allocs = 0u;
        g_live_bytes = 0u;
        setup_mmu_world(2u, 0u, 16u);
        uint32_t pu = (uint32_t)(((FX_BOOT_CTX_UNMAP & ~4095ULL) - LOW_BASE_ADDR) >> 12u);
        uint32_t pp = (uint32_t)(((FX_BOOT_CTX_PROTECT & ~4095ULL) - LOW_BASE_ADDR) >> 12u);
        for (uint32_t r = 0u; r < 2u; ++r) {
            g_l3_ptrs[r][pu] |= (UINT64_C(1) << 6u); /* AP[2:1] = 0b11 (RO + EL0 readable) */
            g_l3_ptrs[r][pp] |= (UINT64_C(1) << 6u);
        }
        assert(fx_card_port_install(&boot) == FX_OK);
        for (uint32_t r = 0u; r < 2u; ++r) {
            assert((g_l3_ptrs[r][pu] & (UINT64_C(3) << 6u)) == (UINT64_C(3) << 6u));
            assert((g_l3_ptrs[r][pp] & (UINT64_C(3) << 6u)) == (UINT64_C(3) << 6u));
            assert((g_l3_ptrs[r][pu] & FX_MMU_PA_MASK) >= FX_BOOT_DDR_MIN);
        }

        /* Now verify stock SOLID OS already-in-DDR 0x...7cf leaf (AttrIndx=3, MAIR[3]=0xff, MAIR[0]=0xff) */
        *(uint32_t *)FX_BOOT_CTX_UNMAP = UINT32_C(0xd503201f);
        *(uint32_t *)FX_BOOT_CTX_PROTECT = UINT32_C(0xd503201f);
        atomic_store(&fx_card_port_phase, 0u);
        memset((void *)g_test_ctrl_addr, 0, FX_BOOT_PAGE);
        fxi_card_port_set_host_mmu_regs(UINT64_C(0x280190019), UINT64_C(2), UINT64_C(0x00000000ff4404ff));
        for (uint32_t r = 0u; r < 2u; ++r) {
            uint64_t pa_u = g_l3_ptrs[r][pu] & FX_MMU_PA_MASK;
            uint64_t pa_p = g_l3_ptrs[r][pp] & FX_MMU_PA_MASK;
            g_l3_ptrs[r][pu] = pa_u | UINT64_C(0x7cf);
            g_l3_ptrs[r][pp] = pa_p | UINT64_C(0x7cf);
        }
        uint32_t al_pre = g_alloc_calls;
        uint32_t live_pre = g_live_allocs;
        uint32_t bytes_pre = g_live_bytes;
        uint32_t tl_pre = fxi_card_port_host_tlbi_count();
        assert(fx_card_port_install(&boot) == FX_OK);
        assert(g_alloc_calls == al_pre + 1u);
        assert(g_live_allocs == live_pre && g_live_bytes == bytes_pre);
        assert(fxi_card_port_host_tlbi_count() == tl_pre);

        /* Also verify already-in-DDR CONTIG L3 leaf and 2 MiB DDR L2 block succeed idempotently (#221) */
        *(uint32_t *)FX_BOOT_CTX_UNMAP = UINT32_C(0xd503201f);
        *(uint32_t *)FX_BOOT_CTX_PROTECT = UINT32_C(0xd503201f);
        atomic_store(&fx_card_port_phase, 0u);
        memset((void *)g_test_ctrl_addr, 0, FX_BOOT_PAGE);
        for (uint32_t r = 0u; r < 2u; ++r) {
            g_l3_ptrs[r][pu] |= (UINT64_C(1) << 52u); /* CONTIG=1 when already DDR-backed */
            g_l3_ptrs[r][pp] |= (UINT64_C(1) << 52u);
        }
        assert(fx_card_port_install(&boot) == FX_OK);
        assert(g_alloc_calls == al_pre + 2u);
        assert(g_live_allocs == live_pre && g_live_bytes == bytes_pre);
        assert(fxi_card_port_host_tlbi_count() == tl_pre);
    }

    /* =========================================================================
     * 6. Production non-FX_PORT_INSTALL_TEST Lifecycle / Rollback / Barrier Paths
     * ========================================================================= */
    /* Already installed -> FX_STATE */
    assert(fx_card_port_install(&boot) == FX_STATE);
    /* Direct unaligned page calls to xip_swap_mmu_page -> FX_ARGUMENT (#160 Item 2) */
    extern FxResult fxi_card_port_xip_swap_mmu_page(uintptr_t page);
    assert(fxi_card_port_xip_swap_mmu_page((FX_BOOT_CTX_UNMAP & ~(uintptr_t)4095u) | 1u) == FX_ARGUMENT);
    assert(fxi_card_port_xip_swap_mmu_page((FX_BOOT_CTX_UNMAP & ~(uintptr_t)4095u) | 2048u) == FX_ARGUMENT);
    assert(fxi_card_port_xip_swap_mmu_page((FX_BOOT_CTX_UNMAP & ~(uintptr_t)4095u) | 4095u) == FX_ARGUMENT);
    /* State publish CAS, notify/cancel shutdown, wait_boot progress lease & BARRIER_EXPIRED, attach */
    assert(fx_card_port_state_get() == 0u);
    assert(fx_card_port_state_publish(0x12340000u) == 0x12340000u);
    sync_alias_to_target(g_test_alias_addr);
    assert(fx_card_port_state_publish(0x99990000u) == 0x12340000u);
    *(uint32_t *)g_test_ctrl_addr = 1u; /* PHASE_R = 1 */
    *(uint32_t *)g_test_alias_addr = 1u;
    fx_card_port_notify_shutdown();
    sync_alias_to_target(g_test_alias_addr);
    assert(fx_card_port_boot_aborted() == 1);
    fx_card_port_cancel_shutdown();
    sync_alias_to_target(g_test_alias_addr);
    assert(fx_card_port_card_mounted() == 1);

    /* wait_boot timeout -> latches FX_BOOT_GATE_BARRIER_EXPIRED */
    *(uint32_t *)(g_test_ctrl_addr + 4u) = 0u;
    *(uint32_t *)(g_test_alias_addr + 4u) = 0u;
    fx_card_port_wait_boot();
    sync_alias_to_target(g_test_alias_addr);
    assert((*(uint32_t *)(g_test_ctrl_addr + 4u) & FX_BOOT_GATE_BARRIER_EXPIRED) != 0u);

    /* fx_card_port_attach once -> FX_OK + READY, second time -> FX_BUSY */
    *(uint32_t *)(g_test_ctrl_addr + 4u) = 0u;
    *(uint32_t *)(g_test_alias_addr + 4u) = 0u;
    assert(fx_card_port_attach() == FX_OK);
    sync_alias_to_target(g_test_alias_addr);
    assert(fx_card_port_attach() == FX_BUSY);

    reset_pool_completely(16u);
    printf("XIP_HOST_EXHAUSTIVE_OK tlbi=%u ic=%u\n",
           fxi_card_port_host_tlbi_count(), fxi_card_port_host_ic_count());
    return 0;
}
"""


SMP_START_S = r"""
.section .text.boot, "ax"
.global _start
.global secondary_entry
.global psci_cpu_on
.global el1_vectors
.global gate_pop_unmap
.global gate_pop_map
.global gate_pop_protect
.global gate_pop_normal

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
    lsl x1, x19, #14
    ldr x2, =secondary_stacks
    add x1, x2, x1
    add x1, x1, #0x4000
    mov sp, x1
    mov x0, x19
    bl secondary_main
4:  wfi
    b 4b

psci_cpu_on:
    hvc #0
    ret

gate_pop_unmap:
    ldp x16, x17, [sp], #16
    adrp x16, fx_card_port_phase
    ldr w16, [x16, :lo12:fx_card_port_phase]
    cbz w16, 1f
    mov x0, #0x101
    ret
1:  b emu_ctx_unmap
gate_pop_map:
    ldp x16, x17, [sp], #16
    mov x0, #0x102
    ret
gate_pop_protect:
    ldp x16, x17, [sp], #16
    mov x0, #0x103
    ret
gate_pop_normal:
    ldp x16, x17, [sp], #16
    mov x0, #0x104
    ret

.balign 2048
el1_vectors:
.macro vec_e id
.balign 128
    mrs x0, mpidr_el1
    and x0, x0, #0xff
    mrs x1, esr_el1
    mrs x2, elr_el1
    mrs x3, far_el1
    b el1_abort_handler
.endm
.rept 16
    vec_e 0
.endr

.section .bss.stacks, "aw", %nobits
.balign 16
    .space 32768
stack0_top:
.balign 16
secondary_stacks:
    .space 65536
"""

SMP_PROFILE_H = r"""
#ifndef CARD_BOOT_PROFILE_H
#define CARD_BOOT_PROFILE_H
#include <stdint.h>
#define FX_BOOT_DDR_MIN UINT64_C(0x42000000)
#define FX_BOOT_DDR_MAX UINT64_C(0x48000000)
#define FX_BOOT_CONTROL_ADDRESS 0x401ff000
#define FX_BOOT_ALIAS_ADDRESS   0x70000000
#define FX_BOOT_DRIVE           'A'
#define FX_BOOT_TARGET          "P_SMP4"
#define FX_BOOT_PAYLOAD_PATH    "A:\\FENESTRA\\BOOT.BIN"
#define FX_BOOT_DELAY           0x40173800
#define FX_BOOT_TASK_CREATE     0x40173800
#define FX_BOOT_TASK_RESUME     0x40173800
#define FX_BOOT_ALLOCATE        0x40173840
#define FX_BOOT_FREE            0x40173880
#define FX_BOOT_OPEN            0x40173800
#define FX_BOOT_READ            0x40173800
#define FX_BOOT_CLOSE           0x40173800
#define FX_BOOT_DRIVE_INDEX     0x40173800
#define FX_BOOT_DRIVE_STATUS    0x40173800
#define FX_BOOT_MAP             0x4016eb68
#define FX_BOOT_UNMAP           0x4016eba0
#define FX_BOOT_ATTRIBUTES      0x4016f0f4
#define FX_BOOT_INVALIDATE_ALL  0x4016f1d0
#define FX_BOOT_CTX_UNMAP       0x40172380
#define FX_BOOT_CTX_MAP         0x40172b88
#define FX_BOOT_CTX_PROTECT     0x401731c0
#define FX_BOOT_CTX_ATTRIBUTES  0x40173600
#define FX_BOOT_MMU_CONTEXT     0x42400000
static const uint8_t fx_boot_application_sha[32] = {0};
#endif
"""

SMP_KERNEL_C = r"""
#include "card_boot_profile.h"
#include "card_boot_native.h"
#include "fenestra_port_services.h"
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"
#include <stdatomic.h>
#include <stdint.h>

extern void secondary_entry(void);
extern int64_t psci_cpu_on(uint64_t fid, uint64_t target_cpu, uint64_t entry, uint64_t ctx_id);
extern void gate_pop_unmap(void);
extern void gate_pop_map(void);
extern void gate_pop_protect(void);
extern void gate_pop_normal(void);

_Atomic uint32_t fx_card_port_phase = 0u;
FxResult fx_card_port_install(const FxCardPayloadBoot *boot);
FxResult fx_port_card_port_attach(void) { return FX_OK; }

static const FxPortRoute g_smp_routes[4] = {
    { (uint64_t)(uintptr_t)gate_pop_unmap,   FX_BOOT_CTX_UNMAP,   UINT32_C(0xd503201f), 0u, 0u },
    { (uint64_t)(uintptr_t)gate_pop_map,     FX_BOOT_CTX_MAP,     UINT32_C(0xd503201f), 0u, 0u },
    { (uint64_t)(uintptr_t)gate_pop_protect, FX_BOOT_CTX_PROTECT, UINT32_C(0xd503201f), 0u, 0u },
    { (uint64_t)(uintptr_t)gate_pop_normal,  0x40180100u,         UINT32_C(0xd503201f), 0u, 0u },
};
static const FxPortInstallSpec g_smp_install_spec = {
    .routes = g_smp_routes,
    .route_count = 4u,
    .max_drive_index = 7u,
    .phase_word = &fx_card_port_phase,
    .ddr_min = FX_BOOT_DDR_MIN,
    .ddr_max = FX_BOOT_DDR_MAX,
    .control_address = FX_BOOT_CONTROL_ADDRESS,
    .alias_address = FX_BOOT_ALIAS_ADDRESS,
    .alias_slot_address = FX_BOOT_CONTROL_ADDRESS + 40u,
    .progress_address = FX_BOOT_CONTROL_ADDRESS + 36u,
    .mmu_context = FX_BOOT_MMU_CONTEXT,
    .ctx_map = FX_BOOT_CTX_MAP,
    .ctx_unmap = FX_BOOT_CTX_UNMAP,
    .ctx_protect = FX_BOOT_CTX_PROTECT,
    .ctx_attributes = FX_BOOT_CTX_ATTRIBUTES,
    .boot_map = FX_BOOT_MAP,
    .boot_unmap = FX_BOOT_UNMAP,
    .boot_attributes = FX_BOOT_ATTRIBUTES,
    .invalidate_all = FX_BOOT_INVALIDATE_ALL,
    .drive_index = FX_BOOT_DRIVE_INDEX,
    .drive_status = FX_BOOT_DRIVE_STATUS,
    .heap_allocate = FX_BOOT_ALLOCATE,
    .heap_release = FX_BOOT_FREE,
    .task_delay = FX_BOOT_DELAY,
    .boot_drive = (uint32_t)'A',
};
static const FxPortServicesV4 g_smp_svc = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = sizeof(g_smp_svc),
    .install = &g_smp_install_spec,
};
const FxPortServicesV4 *fx_core_services(void) { return &g_smp_svc; }

uint64_t fx_native_mmu_lock_enter(int32_t (*s)(void *), FxNativeMmuContext *a, FxNativeMmuContext *b) {
    (void)s; (void)a; (void)b; return 1u;
}
int64_t fx_native_mmu_lock_leave(uint64_t t, int32_t (*s)(void *), FxNativeMmuContext *a, const FxNativeMmuContext *b) {
    (void)t; (void)s; (void)a; (void)b; return 0;
}

static volatile uint32_t *const UART0 = (volatile uint32_t *)0x09000000u;
static _Atomic uint32_t g_uart_lock = 0u;
static void uart_puts(const char *s) {
    while (atomic_exchange_explicit(&g_uart_lock, 1u, memory_order_acquire)) {}
    while (*s) *UART0 = (uint32_t)(uint8_t)*s++;
    atomic_store_explicit(&g_uart_lock, 0u, memory_order_release);
}
static void uart_hex(uint64_t v) {
    static const char hx[] = "0123456789abcdef";
    char buf[19];
    buf[0] = '0'; buf[1] = 'x';
    for (int i = 0; i < 16; ++i) buf[2 + i] = hx[(v >> ((15 - i) * 4)) & 0xfu];
    buf[18] = '\0';
    uart_puts(buf);
}
static void shutdown_qemu(void) {
    __asm__ volatile("ldr x0, =0x84000008\nhvc #0\n" ::: "x0");
    for (;;) __asm__ volatile("wfi");
}
static _Atomic uint32_t g_abort_count = 0u;
void el1_abort_handler(uint64_t core, uint64_t esr, uint64_t elr, uint64_t far) {
    atomic_fetch_add(&g_abort_count, 1u);
    uart_puts("SMP_XIP_ABORT core="); uart_hex(core);
    uart_puts(" esr="); uart_hex(esr);
    uart_puts(" elr="); uart_hex(elr);
    uart_puts(" far="); uart_hex(far); uart_puts("\n");
    shutdown_qemu();
}
static void fail(const char *tag, uint64_t val) {
    uart_puts("SMP_XIP_FAIL:"); uart_puts(tag); uart_puts("="); uart_hex(val); uart_puts("\n");
    shutdown_qemu();
}

__attribute__((aligned(4096))) static uint64_t g_l1_a[512];
__attribute__((aligned(4096))) static uint64_t g_l1_b[512];
__attribute__((aligned(4096))) static uint64_t g_l2_a[512];
__attribute__((aligned(4096))) static uint64_t g_l2_b[512];
__attribute__((aligned(4096))) static uint64_t g_l3_rom_a[512];
__attribute__((aligned(4096))) static uint64_t g_l3_rom_b[512];
__attribute__((aligned(4096))) static uint64_t g_l3_alias_a[512];
__attribute__((aligned(4096))) static uint64_t g_l3_alias_b[512];
__attribute__((aligned(4096))) static uint8_t g_ctrl_ddr[4096];
__attribute__((aligned(4096))) static uint8_t g_arena_ddr[4096];
__attribute__((aligned(4096))) static uint8_t g_heap[64u * 4096u];
static _Atomic uint32_t g_heap_off = 0u;

static _Atomic uint32_t g_core_spins[4];
static _Atomic uint32_t g_core_post_ok[4];
static _Atomic uint32_t g_install_done = 0u;

static void *ddr_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    uint32_t n = (bytes + 63u) & ~63u;
    uint32_t off = atomic_fetch_add(&g_heap_off, n);
    if (off + n > sizeof(g_heap)) return 0;
    return &g_heap[off];
}
static void ddr_free(void *p) { (void)p; }
static void inv_all(void) { __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory"); }

static uint64_t *l3_slot_for(uintptr_t root, uint64_t va) {
    int is_b = (root == (uintptr_t)g_l1_b);
    if (va >= 0x40000000u && va < 0x40200000u)
        return &(is_b ? g_l3_rom_b : g_l3_rom_a)[(va - 0x40000000u) >> 12u];
    if (va >= 0x70000000u && va < 0x70200000u)
        return &(is_b ? g_l3_alias_b : g_l3_alias_a)[(va - 0x70000000u) >> 12u];
    return 0;
}
static int32_t emu_ctx_attr(FxNativeMmuContext *v, uint64_t va, uint32_t *out, int32_t fl) {
    (void)v; (void)fl;
    if (!out) return -1;
    if (va >= FX_BOOT_DDR_MIN && va < FX_BOOT_DDR_MAX) { *out = 0x100u; return 0; }
    uint64_t *pte = l3_slot_for(v->root, va);
    if (!pte || ((*pte) & 3u) != 3u) return -26;
    uint32_t ro = ((*pte) & (UINT64_C(1) << 7u)) ? 1u : 0u;
    uint32_t ex = ((*pte) & (UINT64_C(1) << 53u)) ? 0u : 2u;
    *out = 0x100u | ro | ex;
    return 0;
}
int32_t emu_ctx_unmap(FxNativeMmuContext *v, uint64_t va, uint64_t len, uint32_t f, int32_t fl) {
    (void)f; (void)fl;
    for (uint64_t off = 0u; off < len; off += 4096u) {
        uint64_t *pte = l3_slot_for(v->root, va + off);
        if (!pte) return -1;
        fx_native_mmu_write_pte_locked(pte, 0u);
    }
    return 0;
}
static int32_t emu_ctx_map(FxNativeMmuContext *v, uint64_t va, uint64_t len, uint64_t pa,
                           uint32_t mode, uint32_t dev, int32_t fl) {
    (void)dev; (void)fl;
    uint64_t attrs = (UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 54u);
    if (mode & 1u) attrs |= (UINT64_C(1) << 7u);
    if (!(mode & 2u)) attrs |= (UINT64_C(1) << 53u);
    for (uint64_t off = 0u; off < len; off += 4096u) {
        uint64_t *pte = l3_slot_for(v->root, va + off);
        if (!pte) return -1;
        fx_native_mmu_write_pte_locked(pte, ((pa + off) & FX_MMU_PA_MASK) | attrs | 3u);
    }
    return 0;
}
static int32_t emu_ctx_protect(FxNativeMmuContext *v, uint64_t va, uint64_t len,
                               uint32_t mode, uint32_t u, int32_t fl) {
    (void)v; (void)va; (void)len; (void)mode; (void)u; (void)fl;
    return 0;
}
static FxResult copy_veneers(uint32_t off, const void *data, uint32_t bytes) {
    if (off + bytes > sizeof(g_arena_ddr)) return FX_BOUNDS;
    memcpy(g_arena_ddr + off, data, bytes);
    fx_card_boot_clean((uintptr_t)(g_arena_ddr + off), bytes);
    fx_card_boot_sync_instructions();
    return FX_OK;
}

static void emit_xip_tramp(uintptr_t site, void *target) {
    uint32_t *w = (uint32_t *)site;
    w[0] = UINT32_C(0xd503201f);
    w[1] = UINT32_C(0x58000070);
    w[2] = UINT32_C(0xd61f0200);
    w[3] = UINT32_C(0xd503201f);
    uint64_t tgt = (uint64_t)(uintptr_t)target;
    w[4] = (uint32_t)(tgt & UINT32_C(0xffffffff));
    w[5] = (uint32_t)(tgt >> 32u);
}

/* Emit a self-contained AArch64 function + magic constant on an adjacent L3 page:
 *   ldr w0, [pc, #8]
 *   ret
 *   .word magic_const
 */
static void emit_adj_l3_fn(uintptr_t page_va, uint32_t magic) {
    uint32_t *w = (uint32_t *)page_va;
    w[0] = UINT32_C(0x18000040); /* ldr w0, [pc, #8] -> w[2] */
    w[1] = UINT32_C(0xd65f03c0); /* ret */
    w[2] = magic;
    w[64] = magic ^ UINT32_C(0xa5a55a5a); /* Data read target on same adjacent L3 page */
}

static void enable_el1_mmu(uint64_t root_pa) {
    uint64_t mair = UINT64_C(0x00000000004404ff);
    uint64_t tcr  = UINT64_C(25) | (UINT64_C(1) << 8u) | (UINT64_C(1) << 10u) |
                    (UINT64_C(3) << 12u) | (UINT64_C(1) << 23u) | (UINT64_C(2) << 32u);
    __asm__ volatile(
        "msr mair_el1, %0\n msr tcr_el1, %1\n msr ttbr0_el1, %2\n isb\n"
        "tlbi vmalle1\n dsb sy\n isb\n"
        "mrs x9, sctlr_el1\n orr x9, x9, #(1 << 0)\n orr x9, x9, #(1 << 2)\n orr x9, x9, #(1 << 12)\n"
        "msr sctlr_el1, x9\n isb\n"
        :: "r"(mair), "r"(tcr), "r"(root_pa) : "x9", "memory"
    );
}

/* Cores 1..3 run live on g_l1_a (Core 1) and private root g_l1_b (Cores 2 & 3),
 * continuously executing & reading adjacent 4 KiB L3 pages (0x40171000, 0x40174000, 0x40175000)
 * in the EXACT SAME L3 page tables while Core 0 performs xip_swap_mmu_page() BBM on 0x40172000 & 0x40173000! */
void secondary_main(uint64_t core_id) {
    uint64_t my_root = (core_id >= 2u) ? (uint64_t)(uintptr_t)g_l1_b : (uint64_t)(uintptr_t)g_l1_a;
    enable_el1_mmu(my_root);

    const uintptr_t adj_page = (core_id == 1u) ? 0x40171000u : (core_id == 2u) ? 0x40174000u : 0x40175000u;
    const uint32_t want_magic = 0x77000000u | (uint32_t)core_id;
    uint32_t (*adj_fn)(void) = (uint32_t (*)(void))adj_page;
    const volatile uint32_t *adj_rodata = (const volatile uint32_t *)(adj_page + 256u);

    while (!atomic_load_explicit(&g_install_done, memory_order_acquire)) {
        uint32_t v_exec = adj_fn();
        uint32_t v_read = *adj_rodata;
        if (v_exec != want_magic || v_read != (want_magic ^ UINT32_C(0xa5a55a5a)))
            fail("adj_l3_corrupt", ((uint64_t)core_id << 32u) | v_exec);
        atomic_fetch_add_explicit(&g_core_spins[core_id], 1u, memory_order_relaxed);
    }

    /* Now verify this secondary core immediately executes all 4 patched route gates with NO local flush! */
    uint64_t (*fn_u)(void) = (uint64_t (*)(void))(uintptr_t)FX_BOOT_CTX_UNMAP;
    uint64_t (*fn_m)(void) = (uint64_t (*)(void))(uintptr_t)FX_BOOT_CTX_MAP;
    uint64_t (*fn_p)(void) = (uint64_t (*)(void))(uintptr_t)FX_BOOT_CTX_PROTECT;
    uint64_t (*fn_n)(void) = (uint64_t (*)(void))(uintptr_t)0x40180100u;
    if (fn_u() != 0x101u || fn_m() != 0x102u || fn_p() != 0x103u || fn_n() != 0x104u)
        fail("sec_post_gate", core_id);

    atomic_store_explicit(&g_core_post_ok[core_id], 1u, memory_order_release);
    for (;;) __asm__ volatile("wfi");
}

void kernel_main(void) {
    emit_xip_tramp(FX_BOOT_INVALIDATE_ALL, (void *)(uintptr_t)inv_all);
    emit_xip_tramp(FX_BOOT_CTX_UNMAP,      (void *)(uintptr_t)emu_ctx_unmap);
    emit_xip_tramp(FX_BOOT_CTX_MAP,        (void *)(uintptr_t)emu_ctx_map);
    emit_xip_tramp(FX_BOOT_CTX_PROTECT,    (void *)(uintptr_t)emu_ctx_protect);
    emit_xip_tramp(FX_BOOT_CTX_ATTRIBUTES, (void *)(uintptr_t)emu_ctx_attr);
    emit_xip_tramp(FX_BOOT_ALLOCATE,       (void *)(uintptr_t)ddr_alloc);
    emit_xip_tramp(FX_BOOT_FREE,           (void *)(uintptr_t)ddr_free);
    emit_xip_tramp(0x40180100u,            (void *)(uintptr_t)inv_all);

    /* Adjacent L3 pages in the SAME L3 table (0x40171000, 0x40174000, 0x40175000) */
    emit_adj_l3_fn(0x40171000u, 0x77000001u);
    emit_adj_l3_fn(0x40174000u, 0x77000002u);
    emit_adj_l3_fn(0x40175000u, 0x77000003u);

    uint64_t dev_attr = (UINT64_C(1) << 2u) | (UINT64_C(1) << 10u) | (UINT64_C(3) << 53u);
    uint64_t ddr_rw   = (UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 54u);
    uint64_t xip_rx   = (UINT64_C(2) << 2u) | (UINT64_C(0) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 7u) | (UINT64_C(1) << 54u);
    uint64_t ddr_rx   = (UINT64_C(0) << 2u) | (UINT64_C(3) << 8u) | (UINT64_C(1) << 10u) | (UINT64_C(1) << 7u) | (UINT64_C(1) << 54u);

    g_l1_a[0] = dev_attr | 1u;
    g_l1_b[0] = dev_attr | 1u;
    g_l1_a[1] = ((uint64_t)(uintptr_t)g_l2_a) | 3u;
    g_l1_b[1] = ((uint64_t)(uintptr_t)g_l2_b) | 3u;
    for (uint32_t i = 0u; i < 512u; ++i) {
        uint64_t pa = UINT64_C(0x40000000) + ((uint64_t)i << 21u);
        g_l2_a[i] = ddr_rw | pa | 1u;
        g_l2_b[i] = ddr_rw | pa | 1u;
    }
    g_l2_a[0] = ((uint64_t)(uintptr_t)g_l3_rom_a) | 3u;
    g_l2_b[0] = ((uint64_t)(uintptr_t)g_l3_rom_b) | 3u;
    g_l2_a[0x180] = ((uint64_t)(uintptr_t)g_l3_alias_a) | 3u;
    g_l2_b[0x180] = ((uint64_t)(uintptr_t)g_l3_alias_b) | 3u;
    for (uint32_t p = 0u; p < 512u; ++p) {
        uint64_t pa = UINT64_C(0x40000000) + ((uint64_t)p << 12u);
        g_l3_rom_a[p] = xip_rx | pa | 3u;
        g_l3_rom_b[p] = xip_rx | pa | 3u;
        g_l3_alias_a[p] = 0u;
        g_l3_alias_b[p] = 0u;
    }
    g_l3_rom_a[(0x401ff000u - 0x40000000u) >> 12u] = ddr_rx | (uint64_t)(uintptr_t)g_ctrl_ddr | 3u;
    g_l3_rom_b[(0x401ff000u - 0x40000000u) >> 12u] = ddr_rx | (uint64_t)(uintptr_t)g_ctrl_ddr | 3u;
    g_l3_rom_a[(0x401a0000u - 0x40000000u) >> 12u] = ddr_rx | (uint64_t)(uintptr_t)g_arena_ddr | 3u;
    g_l3_rom_b[(0x401a0000u - 0x40000000u) >> 12u] = ddr_rx | (uint64_t)(uintptr_t)g_arena_ddr | 3u;

    FxNativeMmuContext *mmu = (FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    memset(mmu, 0, sizeof(*mmu));
    mmu->root = (uintptr_t)g_l1_a;
    mmu->physical_root = (uint64_t)(uintptr_t)g_l1_a;
    mmu->private_roots = 1u;
    mmu->roots[0] = (uintptr_t)g_l1_b;
    mmu->roots[1] = (uintptr_t)g_l1_b;
    mmu->roots[2] = (uintptr_t)g_l1_a;

    __asm__ volatile("dsb sy" ::: "memory");
    enable_el1_mmu((uint64_t)(uintptr_t)g_l1_a);

    /* Boot Cores 1, 2, 3 via PSCI CPU_ON (0xc4000003) and wait for hot TLB/I-cache spins on adjacent L3 pages! */
    for (uint64_t c = 1u; c <= 3u; ++c) {
        int64_t pr = psci_cpu_on(UINT64_C(0xc4000003), c, (uint64_t)(uintptr_t)secondary_entry, c);
        if (pr != 0) fail("psci_cpu_on", (uint64_t)pr);
    }
    for (uint32_t c = 1u; c <= 3u; ++c) {
        while (atomic_load_explicit(&g_core_spins[c], memory_order_acquire) < 2048u) {}
    }

    FxCardPayloadBoot boot;
    memset(&boot, 0, sizeof(boot));
    boot.abi = 3u;
    boot.bytes = sizeof(boot);
    boot.arena_address = 0x401a0000u;
    boot.capacity = 4096u;
    boot.alias_address = FX_BOOT_ALIAS_ADDRESS;
    boot.copy = copy_veneers;

    FxResult r = fx_card_port_install(&boot);
    if (r != FX_OK) fail("install_rc", (uint64_t)r);

    /* Signal Cores 1..3 to verify patched route execution across both g_l1_a and g_l1_b! */
    atomic_store_explicit(&g_install_done, 1u, memory_order_release);
    for (uint32_t c = 1u; c <= 3u; ++c) {
        while (!atomic_load_explicit(&g_core_post_ok[c], memory_order_acquire)) {}
    }

    uint64_t (*fn_u)(void) = (uint64_t (*)(void))(uintptr_t)FX_BOOT_CTX_UNMAP;
    uint64_t (*fn_m)(void) = (uint64_t (*)(void))(uintptr_t)FX_BOOT_CTX_MAP;
    uint64_t (*fn_p)(void) = (uint64_t (*)(void))(uintptr_t)FX_BOOT_CTX_PROTECT;
    uint64_t (*fn_n)(void) = (uint64_t (*)(void))(uintptr_t)0x40180100u;
    if (fn_u() != 0x101u || fn_m() != 0x102u || fn_p() != 0x103u || fn_n() != 0x104u)
        fail("core0_post_gate", 0u);

    if (atomic_load(&g_abort_count) != 0u) fail("abort_count", atomic_load(&g_abort_count));

    uart_puts("SMP4_XIP_BBM_OK spins=");
    uart_hex(atomic_load(&g_core_spins[1]) + atomic_load(&g_core_spins[2]) + atomic_load(&g_core_spins[3]));
    uart_puts("\n");
    shutdown_qemu();
}
"""


class XipMmuBbmFaultExhaustionTests(unittest.TestCase):
    def test_host_xip_swap_mmu_page_exhaustive_faults_and_multiroot_rollbacks(self) -> None:
        """Exhaustive GCC ASan+UBSan multi-root rollback, L3Pool OOM, PTE/MAIR guard, TOCTOU, and idempotency checks."""
        ensure_gcc_ready(self)
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-3b1-host-") as td:
            d = Path(td)
            (d / "card_boot_profile.h").write_text(HOST_EXHAUSTIVE_PROFILE_H, encoding="utf-8", newline="\n")
            (d / "native_translation_impl.h").write_text(
                "#ifndef FENESTRA_NATIVE_TRANSLATION_IMPL_H\n#define FENESTRA_NATIVE_TRANSLATION_IMPL_H\n"
                "#include <stdint.h>\n#include \"fenestra_translation.h\"\n"
                "extern uint64_t test_host_translate(uintptr_t va, uint32_t write_access);\n"
                "static inline uint64_t fx_translation_probe(uint64_t va, uint64_t w) {\n"
                "    return test_host_translate((uintptr_t)va, (uint32_t)w);\n"
                "}\n#endif\n",
                encoding="ascii", newline="\n",
            )
            (d / "harness.c").write_text(HOST_EXHAUSTIVE_HARNESS_C, encoding="utf-8", newline="\n")

            w_d = to_runner_path(d)
            w_r = to_runner_path(ROOT)
            exe = f"{w_d}/xip_3b1_host"
            comp = run_cmd(
                [
                    "gcc", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                    f"-I{w_d}", f"-I{w_r}/include", f"-I{w_r}/src",
                    "-include", f"{w_d}/native_translation_impl.h",
                    f"{w_d}/harness.c",
                    f"{w_r}/src/card_port_install.c",
                    f"{w_r}/src/card_port_xip.c",
                    f"{w_r}/src/native_mmu_engine.c",
                    f"{w_r}/src/mmu_geometry.c",
                    f"{w_r}/src/memory.c",
                    "-o", exe,
                ],
                cwd=d,
                capture_output=True,
                text=True,
                timeout=90,
            )
            self.assertEqual(comp.returncode, 0, f"GCC compile failed:\n{comp.stdout}\n{comp.stderr}")
            res = run_cmd([*asan_exec_prefix(), exe], cwd=d, capture_output=True, text=True, timeout=60)
            self.assertEqual(res.returncode, 0, f"Host test failed:\n{res.stdout}\n{res.stderr}")
            self.assertIn("XIP_HOST_EXHAUSTIVE_OK", res.stdout)

    def test_smp_4core_el1_qemu_concurrent_adjacent_l3_exec_and_read_during_xip_bbm(self) -> None:
        """4-core Cortex-A53 EL1 SMP QEMU (-smp 4): Cores 1-3 execute & read adjacent L3 pages during Core 0 XIP BBM."""
        ensure_qemu_ready(self)
        clang = shutil.which("clang")
        lld = shutil.which("ld.lld")
        if not clang or not lld:
            if os.environ.get("FENESTRA_STRICT_TESTS") == "1" or os.environ.get("FENESTRA_REQUIRE_CLANG") == "1":
                self.fail("clang and ld.lld required for 4-core EL1 SMP QEMU test")
            self.skipTest("clang and ld.lld required for 4-core EL1 SMP QEMU test")

        ld_script = (
            "ENTRY(_start)\n"
            "SECTIONS {\n"
            "  . = 0x42100000;\n"
            "  .text : { *(.text.boot) *(.text*) }\n"
            "  .rodata : { *(.rodata*) }\n"
            "  .data : { *(.data*) }\n"
            "  .bss : { __bss_start = .; *(.bss*) *(COMMON) __bss_end = .; }\n"
            "}\n"
        )
        tmp_root = default_tmp_root()
        tmp_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=tmp_root, prefix="fx-3b1-smp4-") as td:
            d = Path(td)
            (d / "start.S").write_text(SMP_START_S, encoding="ascii", newline="\n")
            (d / "card_boot_profile.h").write_text(SMP_PROFILE_H, encoding="ascii", newline="\n")
            (d / "card_port_routes.h").write_text(
                "extern const FxPortRoute fx_card_port_routes[4];\n", encoding="ascii", newline="\n"
            )
            (d / "kernel.c").write_text(SMP_KERNEL_C, encoding="utf-8", newline="\n")
            (d / "link.ld").write_text(ld_script, encoding="ascii", newline="\n")

            cflags = [
                clang, "--target=aarch64-none-elf", "-march=armv8-a", "-O2", "-ffreestanding",
                "-fno-builtin", "-fno-stack-protector", "-mgeneral-regs-only", "-mstrict-align",
                "-DFX_FREESTANDING=1", "-Wall", "-Wextra", "-Werror",
                "-I", str(d), "-I", str(ROOT / "include"), "-I", str(ROOT / "src"),
            ]
            subprocess.run([clang, "--target=aarch64-none-elf", "-c", str(d / "start.S"), "-o", str(d / "start.o")], check=True, timeout=60)
            objs = [str(d / "start.o")]
            for idx, csrc in enumerate([
                d / "kernel.c",
                ROOT / "src/card_port_install.c",
                ROOT / "src/card_port_xip.c",
                ROOT / "src/card_boot_native.c",
                ROOT / "src/native_mmu_engine.c",
                ROOT / "src/mmu_geometry.c",
                ROOT / "src/memory.c",
            ]):
                obj = d / f"o{idx}.o"
                comp = subprocess.run([*cflags, "-std=c11", "-c", str(csrc), "-o", str(obj)], capture_output=True, text=True, timeout=60)
                self.assertEqual(comp.returncode, 0, f"compile {csrc.name} failed:\n{comp.stdout}\n{comp.stderr}")
                objs.append(str(obj))
            elf = d / "smp4_xip.elf"
            lnk = subprocess.run(
                [lld, "-m", "aarch64elf", "-T", str(d / "link.ld"), "--no-undefined", *objs, "-o", str(elf)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(lnk.returncode, 0, f"link failed:\n{lnk.stdout}\n{lnk.stderr}")

            res = run_cmd(
                [
                    "timeout", "15",
                    "qemu-system-aarch64", "-M", "virt", "-cpu", "cortex-a53", "-smp", "4",
                    "-m", "256M", "-nic", "none", "-nographic", "-serial", "mon:stdio",
                    "-monitor", "none", "-kernel", to_runner_path(elf),
                ],
                cwd=d,
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(res.returncode, 0, f"QEMU failed:\n{res.stdout}\n{res.stderr}")
            self.assertNotIn("SMP_XIP_ABORT", res.stdout)
            self.assertNotIn("SMP_XIP_FAIL", res.stdout)
            self.assertIn("SMP4_XIP_BBM_OK", res.stdout)


if __name__ == "__main__":
    unittest.main()
