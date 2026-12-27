/* Break-Before-Make (BBM) XIP MMU-primitive page migration for Card-Boot Port install.
 * Migrates any XIP code page hosting stock MMU primitives into DDR across all TTBR0 roots
 * under masked IRQs without leaving an unmapped window for executing MMU helpers (#123). */
#include "fenestra_boot_control.h"
#include "fenestra_core_runtime.h"
#include "fenestra_port_services.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#include <stdatomic.h>

#define XIP_FN(addr, type) ((type)(uintptr_t)(addr))
#define FX_XIP_SWAP_ATTRS UINT64_C(0x31c)
#define FX_XIP_PTE_RO (UINT64_C(1) << 7)
#define FX_XIP_PTE_AF (UINT64_C(1) << 10)
#define FX_XIP_PTE_CONTIG (UINT64_C(1) << 52)
#define FX_XIP_PTE_PXN (UINT64_C(1) << 53)

static FxNativeL3Pool g_xip_l3_pool;
FxNativeL3Pool *fxi_card_port_xip_l3_pool(void) { return &g_xip_l3_pool; }

#if defined(__aarch64__)
static uint64_t xip_bbm_enter(void) { uint64_t d; __asm__ volatile("mrs %0,daif; msr daifset,#3" : "=r"(d) :: "memory"); return d; }
static void xip_bbm_tlbi(void) { __asm__ volatile("dsb ishst; tlbi vmalle1is; dsb ish; isb" ::: "memory"); }
static void xip_bbm_leave(uint64_t d) { __asm__ volatile("msr daif,%0" :: "r"(d) : "memory"); }
static uint64_t xip_read_tcr(void) { uint64_t v; __asm__ volatile("mrs %0,tcr_el1" : "=r"(v)); return v; }
static uint64_t xip_read_mmfr0(void) { uint64_t v; __asm__ volatile("mrs %0,id_aa64mmfr0_el1" : "=r"(v)); return v; }
static uint64_t xip_read_mair(void) { uint64_t v; __asm__ volatile("mrs %0,mair_el1" : "=r"(v)); return v; }
static void xip_clean(uintptr_t alias, uint32_t bytes) {
    uint64_t ctr;
    __asm__ volatile("mrs %0,ctr_el0" : "=r"(ctr));
    uintptr_t line = (uintptr_t)4u << ((ctr >> 16u) & 15u);
    uintptr_t end = alias + bytes;
    for (uintptr_t p = alias & ~(line - 1u); p < end; p += line)
        __asm__ volatile("dc cvau,%0" :: "r"(p) : "memory");
}
static void xip_sync_icache(void) { __asm__ volatile("dsb ish; ic ialluis; dsb ish; isb" ::: "memory"); }
#else
static uint64_t g_xip_host_tcr = UINT64_C(0x200803519), g_xip_host_mmfr0 = UINT64_C(2), g_xip_host_mair = UINT64_C(0xff);
static uint32_t g_xip_host_tlbi_count = 0u;
static uint32_t g_xip_host_ic_count = 0u;
static void (*g_xip_host_before_enter_hook)(void) = 0;
void fxi_card_port_set_host_mmu_regs(uint64_t tcr, uint64_t mmfr0, uint64_t mair) { g_xip_host_tcr = tcr; g_xip_host_mmfr0 = mmfr0; g_xip_host_mair = mair; }
void fxi_card_port_set_host_toctou_hook(void (*fn)(void)) { g_xip_host_before_enter_hook = fn; }
uint32_t fxi_card_port_host_tlbi_count(void) { return g_xip_host_tlbi_count; }
uint32_t fxi_card_port_host_ic_count(void) { return g_xip_host_ic_count; }
static uint64_t xip_bbm_enter(void) { if (g_xip_host_before_enter_hook) g_xip_host_before_enter_hook(); return 0u; }
static void xip_bbm_tlbi(void) { ++g_xip_host_tlbi_count; }
static void xip_bbm_leave(uint64_t d) { (void)d; }
static uint64_t xip_read_tcr(void) { return g_xip_host_tcr; }
static uint64_t xip_read_mmfr0(void) { return g_xip_host_mmfr0; }
static uint64_t xip_read_mair(void) { return g_xip_host_mair; }
static void xip_clean(uintptr_t alias, uint32_t bytes) { (void)alias; (void)bytes; }
static void xip_sync_icache(void) { ++g_xip_host_ic_count; }
#endif

static void *xip_alloc(const FxPortInstallSpec *spec, uint32_t bytes) {
    return (spec && spec->heap_allocate)
        ? XIP_FN(spec->heap_allocate, void *(*)(uint32_t, uint32_t))(bytes, 0u) : 0;
}

static void xip_free(const FxPortInstallSpec *spec, void *ptr) {
    if (ptr && spec && spec->heap_release)
        XIP_FN(spec->heap_release, void (*)(void *))(ptr);
}

static int xip_mair_is_normal(uint64_t pte, uint64_t mair) {
    uint64_t attr = (mair >> (((pte >> 2u) & 7u) * 8u)) & 0xffu;
    return (attr & 0xf0u) != 0u && (attr & 0x0fu) != 0u;
}

static int xip_mair_is_wbwa(uint64_t pte, uint64_t mair) {
    return ((mair >> (((pte >> 2u) & 7u) * 8u)) & 0xffu) == 0xffu;
}

static int xip_source_pte_ok(uint64_t pte, uint32_t level, uint64_t mair, int in_ddr) {
    if ((level != 2u && level != 3u) || !(pte & FX_XIP_PTE_AF) || !(pte & FX_XIP_PTE_RO)) return 0;
    if ((pte & FX_XIP_PTE_PXN) || (!in_ddr && (pte & FX_XIP_PTE_CONTIG))) return 0;
    return xip_mair_is_normal(pte, mair);
}

static int xip_ddr_leaf_ok(const FxPortInstallSpec *spec, uint64_t pte, uint64_t ddr_pa,
                           uint64_t xip_pa, uint64_t mair) {
    if (!(pte & FX_XIP_PTE_AF) || (pte & FX_XIP_PTE_RO) || !xip_mair_is_wbwa(pte, mair)) return 0;
    return ddr_pa >= spec->ddr_min && ddr_pa < spec->ddr_max && ddr_pa != xip_pa;
}

typedef struct {
    const FxPortInstallSpec *spec;
    const FxNativeMmuContext *mmu;
    const FxNativeMmuGeometry *geo;
    uint64_t root0, mair;
} FxXipPoolCtx;

static void *xip_pool_alloc(uint32_t bytes, uint32_t flags) {
    (void)flags;
    const FxPortServicesV4 *svc = fx_core_services();
    return xip_alloc(svc ? svc->install : 0, bytes);
}

static void xip_pool_free(void *ptr) {
    const FxPortServicesV4 *svc = fx_core_services();
    xip_free(svc ? svc->install : 0, ptr);
}

static FxResult xip_pool_va_to_pa(void *ctx, uintptr_t va, uint64_t *pa_out) {
    const FxXipPoolCtx *c = (const FxXipPoolCtx *)ctx;
    uint64_t *pte = NULL, pa = 0u;
    uint32_t lvl = 0u;
    if (fx_native_mmu_walk_locked(c->mmu, &g_xip_l3_pool, c->geo, c->root0, (uint64_t)va,
                                  NULL, NULL, &pte, &pa, &lvl) != FX_OK ||
        !xip_ddr_leaf_ok(c->spec, *pte, pa, 0u, c->mair))
        return FX_CAPABILITY;
    *pa_out = pa;
    return FX_OK;
}

static void xip_return_l3_pa(uint64_t pa) {
    for (FxNativeL3Chunk *c = atomic_load_explicit(&g_xip_l3_pool.chunks, memory_order_acquire); c; c = c->next)
        for (uint32_t i = 0u; i < c->count; ++i)
            if (c->entries[i].pa == pa && c->entries[i].in_use) {
                c->entries[i].in_use = 0u;
                atomic_fetch_add_explicit(&g_xip_l3_pool.counts, 1u, memory_order_acq_rel);
                return;
            }
}

static void xip_reclaim_unused_chunks(FxNativeL3Chunk *prev_head) {
    for (;;) {
        FxNativeL3Chunk *head = atomic_load_explicit(&g_xip_l3_pool.chunks, memory_order_acquire);
        if (!head || head == prev_head) return;
        for (uint32_t i = 0u; i < head->count; ++i)
            if (head->entries[i].in_use) return;
        atomic_store_explicit(&g_xip_l3_pool.chunks, head->next, memory_order_release);
        atomic_fetch_sub_explicit(&g_xip_l3_pool.counts, ((uint64_t)head->count << 32u) | head->count, memory_order_acq_rel);
        xip_pool_free(head->raw_alloc);
        xip_pool_free(head);
    }
}

static void xip_rollback_splits_locked(uint64_t *const *l2_slots, const uint64_t *l2_origs,
                                       const uint64_t *l3_pas, uint32_t split_count) {
    if (!split_count) return;
    for (uint32_t s = split_count; s > 0u; --s) fx_native_mmu_write_pte_locked(l2_slots[s - 1u], 0u);
    xip_bbm_tlbi();
    for (uint32_t s = split_count; s > 0u; --s) fx_native_mmu_write_pte_locked(l2_slots[s - 1u], l2_origs[s - 1u]);
    xip_bbm_tlbi();
    xip_sync_icache();
    for (uint32_t s = 0u; s < split_count; ++s) xip_return_l3_pa(l3_pas[s]);
}

static FxResult xip_precheck_roots(const FxPortInstallSpec *spec, const FxNativeMmuContext *mmu,
                                   const FxNativeMmuGeometry *geo, uint64_t mair,
                                   uint64_t roots[FX_NOR_CPU_MAX_ROOTS], uint32_t *count_out,
                                   uint64_t *xip_pa_out, uint32_t *need_l3_out) {
    uint64_t *l2_seen[FX_NOR_CPU_MAX_ROOTS];
    uint32_t count = 0u, need_l3 = 0u;
    uint64_t xip_pa = 0u;
    if (fx_native_mmu_collect_roots_locked(mmu, roots, &count) != FX_OK || !count)
        return FX_CAPABILITY;
    for (uint32_t i = 0u; i < count; ++i) {
        uint64_t *pte = NULL, pa = 0u;
        uint32_t level = 0u;
        if (fx_native_mmu_walk_locked(mmu, &g_xip_l3_pool, geo, roots[i], *xip_pa_out,
                                      NULL, NULL, &pte, &pa, &level) != FX_OK ||
            !xip_source_pte_ok(*pte, level, mair, pa >= spec->ddr_min && pa < spec->ddr_max) ||
            (i && pa != xip_pa))
            return FX_CAPABILITY;
        xip_pa = pa;
        if (level == 2u) {
            uint32_t j = 0u;
            while (j < need_l3 && l2_seen[j] != pte) ++j;
            if (j == need_l3) l2_seen[need_l3++] = pte;
        }
    }
    *count_out = count;
    *xip_pa_out = xip_pa;
    *need_l3_out = need_l3;
    return FX_OK;
}

typedef struct {
    uint64_t *ptes[FX_NOR_CPU_MAX_ROOTS];
    uint64_t news[FX_NOR_CPU_MAX_ROOTS];
    uint64_t *split_l2[FX_NOR_CPU_MAX_ROOTS];
    uint64_t split_orig[FX_NOR_CPU_MAX_ROOTS];
    uint64_t split_pa[FX_NOR_CPU_MAX_ROOTS];
    uint32_t unique, splits;
} FxXipTx;

static FxResult xip_build_tx_locked(const FxNativeMmuContext *mmu, const FxNativeMmuGeometry *geo,
                                    uint64_t mair, uintptr_t page, uint64_t xip_pa,
                                    uint64_t ddr_pa, uint64_t pre_leaf, const uint64_t *leaf,
                                    const uint64_t *pre_roots, uint32_t pre_count, FxXipTx *tx) {
    uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
    uint32_t count = 0u;
    if (fx_native_mmu_collect_roots_locked(mmu, roots, &count) != FX_OK ||
        count != pre_count || *leaf != pre_leaf)
        return FX_CAPABILITY;
    for (uint32_t i = 0u; i < count; ++i) {
        if (roots[i] != pre_roots[i]) return FX_CAPABILITY;
        uint64_t *pte = NULL, pa = 0u;
        uint32_t level = 0u, k = 0u;
        if (fx_native_mmu_walk_locked(mmu, &g_xip_l3_pool, geo, roots[i], page,
                                      NULL, NULL, &pte, &pa, &level) != FX_OK ||
            pa != xip_pa || !xip_source_pte_ok(*pte, level, mair, 0))
            return FX_CAPABILITY;
        if (level == 2u) {
            uint64_t *l2_slot = pte, l2_orig = *pte, *l3_pte = NULL;
            FxResult sr = fx_native_mmu_ensure_l3_locked(
                mmu, &g_xip_l3_pool, geo, roots[i], page, 0, NULL, NULL, xip_bbm_tlbi, &l3_pte);
            if (sr != FX_OK) return (sr == FX_BUDGET) ? FX_BUDGET : FX_CAPABILITY;
            tx->split_l2[tx->splits] = l2_slot;
            tx->split_orig[tx->splits] = l2_orig;
            tx->split_pa[tx->splits] = (*l2_slot) & FX_MMU_PA_MASK;
            ++tx->splits;
            pte = l3_pte;
            if (!pte || !xip_source_pte_ok(*pte, 3u, mair, 0) || ((*pte) & FX_MMU_PA_MASK) != xip_pa)
                return FX_CAPABILITY;
        }
        while (k < tx->unique && tx->ptes[k] != pte) ++k;
        if (k == tx->unique) {
            tx->ptes[tx->unique] = pte;
            tx->news[tx->unique] = (*pte & ~(FX_MMU_PA_MASK | FX_XIP_SWAP_ATTRS)) |
                                   (ddr_pa & FX_MMU_PA_MASK) | (pre_leaf & FX_XIP_SWAP_ATTRS) | FX_XIP_PTE_RO;
            ++tx->unique;
        }
    }
    return FX_OK;
}

FxResult fxi_card_port_xip_swap_mmu_page_spec(const FxPortInstallSpec *spec, uintptr_t page) {
    if (!spec || (page & (FX_BOOT_PAGE - 1u))) return FX_ARGUMENT;
    const FxNativeMmuContext *mmu = (const FxNativeMmuContext *)spec->mmu_context;
    const uint64_t mair = xip_read_mair();
    FxNativeMmuGeometry geo = {0};
    if (!mmu || fx_native_mmu_geometry_from_regs(xip_read_tcr(), xip_read_mmfr0(), mair, &geo) != FX_OK)
        return FX_CAPABILITY;
    uint64_t pre_roots[FX_NOR_CPU_MAX_ROOTS], xip_pa = (uint64_t)page;
    uint32_t pre_count = 0u, need_l3 = 0u;
    if (xip_precheck_roots(spec, mmu, &geo, mair, pre_roots, &pre_count, &xip_pa, &need_l3) != FX_OK)
        return FX_CAPABILITY;
    if (xip_pa >= spec->ddr_min && xip_pa < spec->ddr_max) return FX_OK;

    void *raw = xip_alloc(spec, 2u * FX_BOOT_PAGE - 1u);
    if (!raw) return FX_BUDGET;
    const uintptr_t ddr = ((uintptr_t)raw + (FX_BOOT_PAGE - 1u)) & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
    uint64_t *leaf = NULL, ddr_pa = 0u;
    uint32_t leaf_level = 0u;
    if (fx_native_mmu_walk_locked(mmu, &g_xip_l3_pool, &geo, pre_roots[0], ddr,
                                  NULL, NULL, &leaf, &ddr_pa, &leaf_level) != FX_OK ||
        !xip_ddr_leaf_ok(spec, *leaf, ddr_pa, xip_pa, mair)) {
        xip_free(spec, raw);
        return FX_CAPABILITY;
    }
    const uint64_t pre_leaf = *leaf;
    FxNativeL3Chunk *const prev_head = atomic_load_explicit(&g_xip_l3_pool.chunks, memory_order_acquire);
    if (need_l3) {
        uint32_t avail = fx_native_l3_pool_available(&g_xip_l3_pool);
        uint32_t ask = need_l3 <= avail ? need_l3 : avail;
        if (ask) {
            FxXipPoolCtx pctx = {spec, mmu, &geo, pre_roots[0], mair};
            FxResult pr = fx_native_l3_pool_ensure(&g_xip_l3_pool, ask,
                xip_pool_alloc, xip_pool_free, xip_pool_va_to_pa, &pctx);
            if (pr != FX_OK) { xip_reclaim_unused_chunks(prev_head); xip_free(spec, raw); return pr; }
        }
    }
    memcpy((void *)ddr, (const void *)page, FX_BOOT_PAGE);
    xip_clean(ddr, FX_BOOT_PAGE);

    FxXipTx tx = {0};
    const uint64_t daif = xip_bbm_enter();
    FxResult tx_err = xip_build_tx_locked(mmu, &geo, mair, page, xip_pa, ddr_pa, pre_leaf, leaf, pre_roots, pre_count, &tx);
    if (tx_err != FX_OK) {
        xip_rollback_splits_locked(tx.split_l2, tx.split_orig, tx.split_pa, tx.splits);
        xip_bbm_leave(daif);
        xip_reclaim_unused_chunks(prev_head);
        xip_free(spec, raw);
        return tx_err;
    }
    for (uint32_t k = 0u; k < tx.unique; ++k) fx_native_mmu_write_pte_locked(tx.ptes[k], 0u);
    xip_bbm_tlbi();
    for (uint32_t k = 0u; k < tx.unique; ++k) fx_native_mmu_write_pte_locked(tx.ptes[k], tx.news[k]);
    xip_bbm_tlbi();
    xip_sync_icache();
    xip_bbm_leave(daif);
    return FX_OK;
}

#if !defined(__aarch64__)
FxResult fxi_card_port_xip_swap_mmu_page(uintptr_t page) {
    const FxPortServicesV4 *svc = fx_core_services();
    return svc ? fxi_card_port_xip_swap_mmu_page_spec(svc->install, page) : FX_STATE;
}
#endif
