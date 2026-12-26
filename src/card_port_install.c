#ifndef FX_PORT_INSTALL_TEST
#include "card_boot_profile.h"
#endif
#include "card_boot_native.h"
#include <stdatomic.h>

typedef struct {
    uint64_t gate;
    uint32_t site,before,link,reserved;
} FxPortRoute;

enum { FX_VENEER_WORDS = 6u, FX_VENEER_BYTES = 24u };

#ifndef FX_PORT_INSTALL_TEST
#include "card_port_routes.h"
#define FX_ROUTE_SITE_PTR(s) ((uintptr_t)(s))
#define FX_ROUTE_ALIAS_PTR(base, idx) ((base) + (idx) * FX_BOOT_PAGE)
#define FX_ROUTE_WRITE_PTR(alias_base, off) ((alias_base) + (off))
#define FX_ACTIVE_ALIAS() fx_card_boot_active_alias()
#define FX_ROUTE_ALIASES_BASE(alias) ((alias) + UINT32_C(0x10000))
#define ROUTE_COUNT (sizeof(fx_card_port_routes)/sizeof(fx_card_port_routes[0]))
#include "fenestra_native_mmu.h"
#include "fenestra_memory.h"
#ifndef FX_BOOT_DDR_MIN
#define FX_BOOT_DDR_MIN UINT64_C(0xa00000000)
#endif
#ifndef FX_BOOT_DDR_MAX
#define FX_BOOT_DDR_MAX UINT64_C(0xa40000000)
#endif
#define FX_XIP_SWAP_ATTRS UINT64_C(0x31c)        /* AttrIndx[4:2] | SH[9:8] taken from the DDR leaf */
#define FX_XIP_PTE_RO (UINT64_C(1) << 7)          /* AP[2]: Read-Only at EL1 (and EL0 when AP[1]=1) */
#define FX_XIP_PTE_AF (UINT64_C(1) << 10)
#define FX_XIP_PTE_CONTIG (UINT64_C(1) << 52)
#define FX_XIP_PTE_PXN (UINT64_C(1) << 53)
#if defined(__aarch64__)
static uint64_t xip_bbm_enter(void) { uint64_t d; __asm__ volatile("mrs %0,daif; msr daifset,#3" : "=r"(d) :: "memory"); return d; }
static void xip_bbm_tlbi(void) { __asm__ volatile("dsb ishst; tlbi vmalle1is; dsb ish; isb" ::: "memory"); }
static void xip_bbm_leave(uint64_t d) { __asm__ volatile("msr daif,%0" :: "r"(d) : "memory"); }
static uint64_t xip_read_tcr(void) { uint64_t v; __asm__ volatile("mrs %0,tcr_el1" : "=r"(v)); return v; }
static uint64_t xip_read_mmfr0(void) { uint64_t v; __asm__ volatile("mrs %0,id_aa64mmfr0_el1" : "=r"(v)); return v; }
static uint64_t xip_read_mair(void) { uint64_t v; __asm__ volatile("mrs %0,mair_el1" : "=r"(v)); return v; }
#else
static uint64_t g_xip_host_tcr = UINT64_C(0x200803519), g_xip_host_mmfr0 = UINT64_C(2), g_xip_host_mair = UINT64_C(0xff);
static uint32_t g_xip_host_tlbi_count = 0u;
static void (*g_xip_host_before_enter_hook)(void) = 0;
void fxi_card_port_set_host_mmu_regs(uint64_t tcr, uint64_t mmfr0, uint64_t mair) { g_xip_host_tcr = tcr; g_xip_host_mmfr0 = mmfr0; g_xip_host_mair = mair; }
void fxi_card_port_set_host_toctou_hook(void (*fn)(void)) { g_xip_host_before_enter_hook = fn; }
uint32_t fxi_card_port_host_tlbi_count(void) { return g_xip_host_tlbi_count; }
static uint64_t xip_bbm_enter(void) { if (g_xip_host_before_enter_hook) g_xip_host_before_enter_hook(); return 0u; }
static void xip_bbm_tlbi(void) { ++g_xip_host_tlbi_count; }
static void xip_bbm_leave(uint64_t d) { (void)d; }
static uint64_t xip_read_tcr(void) { return g_xip_host_tcr; }
static uint64_t xip_read_mmfr0(void) { return g_xip_host_mmfr0; }
static FxResult xip_swap_mmu_page(uintptr_t page);
FxResult fxi_card_port_xip_swap_mmu_page(uintptr_t page) { return xip_swap_mmu_page(page); }
static uint64_t xip_read_mair(void) { return g_xip_host_mair; }
#endif

static FxNativeL3Pool g_xip_l3_pool;
FxNativeL3Pool *fxi_card_port_xip_l3_pool(void) { return &g_xip_l3_pool; }

static int xip_mair_is_normal(uint64_t pte, uint64_t mair) {
    uint64_t attr = (mair >> (((pte >> 2u) & 7u) * 8u)) & 0xffu;
    return (attr & 0xf0u) != 0u && (attr & 0x0fu) != 0u;
}

static int xip_mair_is_wbwa(uint64_t pte, uint64_t mair) {
    return ((mair >> (((pte >> 2u) & 7u) * 8u)) & 0xffu) == 0xffu;
}

static int xip_source_pte_ok(uint64_t pte, uint32_t level, uint64_t mair, int in_ddr) {
    /* Stock SOLID OS maps shared RO executable .text leaves with AP[2:1]=0b11
     * (0x...7cf: RO + EL0-readable). Require AP[2]=1 (RO, rejecting both EL1-RW
     * AP[2:1]=0b00 and EL0-RW AP[2:1]=0b01) while allowing AP[1]=0 or 1.
     * Reject CONTIG only when swapping a cold-XIP leaf to a new DDR PA. */
    if ((level != 2u && level != 3u) || !(pte & FX_XIP_PTE_AF) || !(pte & FX_XIP_PTE_RO)) return 0;
    if ((pte & FX_XIP_PTE_PXN) || (!in_ddr && (pte & FX_XIP_PTE_CONTIG))) return 0;
    return xip_mair_is_normal(pte, mair);
}

static int xip_ddr_leaf_ok(uint64_t pte, uint64_t ddr_pa, uint64_t xip_pa,
                           const FxNativeMmuGeometry *geo, uint64_t mair) {
    (void)geo;
    if (!(pte & FX_XIP_PTE_AF) || (pte & FX_XIP_PTE_RO) || !xip_mair_is_wbwa(pte, mair)) return 0;
    if (ddr_pa < FX_BOOT_DDR_MIN || ddr_pa >= FX_BOOT_DDR_MAX || ddr_pa == xip_pa) return 0;
    return 1;
}

typedef struct { const FxNativeMmuContext *mmu; const FxNativeMmuGeometry *geo; uint64_t root0, mair; } FxXipPoolCtx;

static void *xip_pool_alloc(uint32_t bytes, uint32_t flags) { (void)flags; return fx_card_boot_allocate(0, bytes); }
static void xip_pool_free(void *ptr) { if (ptr) fx_card_boot_release(0, ptr); }

static FxResult xip_pool_va_to_pa(void *ctx, uintptr_t va, uint64_t *pa_out) {
    const FxXipPoolCtx *c = (const FxXipPoolCtx *)ctx;
    uint64_t *pte = NULL, pa = 0u;
    uint32_t lvl = 0u;
    if (fx_native_mmu_walk_locked(c->mmu, &g_xip_l3_pool, c->geo, c->root0, (uint64_t)va, NULL, NULL, &pte, &pa, &lvl) != FX_OK ||
        !xip_ddr_leaf_ok(*pte, pa, 0u, c->geo, c->mair))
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
    fx_card_boot_sync_instructions();
    for (uint32_t s = 0u; s < split_count; ++s) xip_return_l3_pa(l3_pas[s]);
}

static FxResult xip_precheck_roots(const FxNativeMmuContext *mmu, const FxNativeMmuGeometry *geo,
                                   uint64_t mair, uint64_t roots[FX_NOR_CPU_MAX_ROOTS],
                                   uint32_t *count_out, uint64_t *xip_pa_out, uint32_t *need_l3_out) {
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
            !xip_source_pte_ok(*pte, level, mair, pa >= FX_BOOT_DDR_MIN && pa < FX_BOOT_DDR_MAX) ||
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

static int xip_page_hosts_mmu_primitive(uintptr_t page) {
    static const uintptr_t prims[] = {FX_BOOT_UNMAP, FX_BOOT_MAP, FX_BOOT_INVALIDATE_ALL,
                                      FX_BOOT_CTX_MAP, FX_BOOT_CTX_UNMAP, FX_BOOT_CTX_PROTECT};
    for (size_t g = 0u; g < sizeof(prims) / sizeof(prims[0]); ++g)
        if ((prims[g] & ~(uintptr_t)(FX_BOOT_PAGE - 1u)) == page) return 1;
    return 0;
}

/* #123: fx_card_boot_ensure_ddr_copy() refuses (FX_CAPABILITY) a cold-XIP page that hosts a
 * native MMU primitive, because its unmap->map window would execute the very page being
 * remapped. This Port already runs from PIE DDR, so copy the page into DDR and swap the L3
 * output address in every active root with an IRQ/FIQ-masked break-before-make that never
 * executes XIP code. Supports 1..4 roots (including transactional 2 MiB L2->L3 BBM splits
 * with full rollback on root-k failure), rejects invalid/writable/PXN/contiguous/Device
 * PTEs (while accepting stock SOLID OS AP[2:1]=0b11 RO+EL0-readable code leaves), returns
 * FX_OK idempotently if all roots already map to DDR, and re-verifies all roots
 * and PTEs under DAIF mask to close pre-allocation walk TOCTOU. */
static FxResult xip_swap_mmu_page(uintptr_t page) {
    if (page & (FX_BOOT_PAGE - 1u)) return FX_ARGUMENT;
    const FxNativeMmuContext *mmu = (const FxNativeMmuContext *)(uintptr_t)FX_BOOT_MMU_CONTEXT;
    const uint64_t mair = xip_read_mair();
    FxNativeMmuGeometry geo = {0};
    if (fx_native_mmu_geometry_from_regs(xip_read_tcr(), xip_read_mmfr0(), mair, &geo) != FX_OK)
        return FX_CAPABILITY;
    uint64_t pre_roots[FX_NOR_CPU_MAX_ROOTS], xip_pa = (uint64_t)page;
    uint32_t pre_count = 0u, need_l3 = 0u;
    if (xip_precheck_roots(mmu, &geo, mair, pre_roots, &pre_count, &xip_pa, &need_l3) != FX_OK)
        return FX_CAPABILITY;
    if (xip_pa >= FX_BOOT_DDR_MIN && xip_pa < FX_BOOT_DDR_MAX)
        return FX_OK;

    void *raw = fx_card_boot_allocate(0, 2u * FX_BOOT_PAGE - 1u);
    if (!raw) return FX_BUDGET;
    const uintptr_t ddr = ((uintptr_t)raw + (FX_BOOT_PAGE - 1u)) & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
    uint64_t *leaf = NULL, ddr_pa = 0u;
    uint32_t leaf_level = 0u;
    if (fx_native_mmu_walk_locked(mmu, &g_xip_l3_pool, &geo, pre_roots[0], ddr,
                                  NULL, NULL, &leaf, &ddr_pa, &leaf_level) != FX_OK ||
        !xip_ddr_leaf_ok(*leaf, ddr_pa, xip_pa, &geo, mair)) {
        fx_card_boot_release(0, raw);
        return FX_CAPABILITY;
    }
    const uint64_t pre_leaf = *leaf;
    FxNativeL3Chunk *const prev_head = atomic_load_explicit(&g_xip_l3_pool.chunks, memory_order_acquire);
    if (need_l3) {
        uint32_t avail = fx_native_l3_pool_available(&g_xip_l3_pool);
        uint32_t ask = need_l3 <= avail ? need_l3 : avail;
        if (ask) {
            FxXipPoolCtx pctx = {mmu, &geo, pre_roots[0], mair};
            FxResult pr = fx_native_l3_pool_ensure(&g_xip_l3_pool, ask,
                xip_pool_alloc, xip_pool_free, xip_pool_va_to_pa, &pctx);
            if (pr != FX_OK) {
                xip_reclaim_unused_chunks(prev_head);
                fx_card_boot_release(0, raw);
                return pr;
            }
        }
    }
    memcpy((void *)ddr, (const void *)page, FX_BOOT_PAGE);
    fx_card_boot_clean(ddr, FX_BOOT_PAGE);

    uint64_t roots[FX_NOR_CPU_MAX_ROOTS], olds[FX_NOR_CPU_MAX_ROOTS], news[FX_NOR_CPU_MAX_ROOTS];
    uint64_t *ptes[FX_NOR_CPU_MAX_ROOTS], *split_l2[FX_NOR_CPU_MAX_ROOTS];
    uint64_t split_orig[FX_NOR_CPU_MAX_ROOTS], split_pa[FX_NOR_CPU_MAX_ROOTS];
    uint32_t count = 0u, unique = 0u, splits = 0u;
    FxResult tx_err = FX_OK;
    const uint64_t daif = xip_bbm_enter();
    if (fx_native_mmu_collect_roots_locked(mmu, roots, &count) != FX_OK ||
        count != pre_count || *leaf != pre_leaf) {
        tx_err = FX_CAPABILITY;
    }
    for (uint32_t i = 0u; i < count && tx_err == FX_OK; ++i) {
        if (roots[i] != pre_roots[i]) { tx_err = FX_CAPABILITY; break; }
        uint64_t *pte = NULL, pa = 0u;
        uint32_t level = 0u, k = 0u;
        if (fx_native_mmu_walk_locked(mmu, &g_xip_l3_pool, &geo, roots[i], page,
                                      NULL, NULL, &pte, &pa, &level) != FX_OK ||
            pa != xip_pa || !xip_source_pte_ok(*pte, level, mair, 0)) {
            tx_err = FX_CAPABILITY;
            break;
        }
        if (level == 2u) {
            uint64_t *l2_slot = pte, l2_orig = *pte, *l3_pte = NULL;
            FxResult sr = fx_native_mmu_ensure_l3_locked(
                mmu, &g_xip_l3_pool, &geo, roots[i], page, 0, NULL, NULL, xip_bbm_tlbi, &l3_pte);
            if (sr != FX_OK) {
                tx_err = (sr == FX_BUDGET) ? FX_BUDGET : FX_CAPABILITY;
                break;
            }
            split_l2[splits] = l2_slot;
            split_orig[splits] = l2_orig;
            split_pa[splits] = (*l2_slot) & FX_MMU_PA_MASK;
            ++splits;
            pte = l3_pte;
            if (!pte || !xip_source_pte_ok(*pte, 3u, mair, 0) || ((*pte) & FX_MMU_PA_MASK) != xip_pa) {
                tx_err = FX_CAPABILITY;
                break;
            }
        }
        while (k < unique && ptes[k] != pte) ++k;
        if (k == unique) {
            ptes[unique] = pte;
            olds[unique] = *pte;
            news[unique] = (olds[unique] & ~(FX_MMU_PA_MASK | FX_XIP_SWAP_ATTRS)) |
                           (ddr_pa & FX_MMU_PA_MASK) | (pre_leaf & FX_XIP_SWAP_ATTRS) | FX_XIP_PTE_RO;
            ++unique;
        }
    }
    if (tx_err != FX_OK) {
        xip_rollback_splits_locked(split_l2, split_orig, split_pa, splits);
        xip_bbm_leave(daif);
        xip_reclaim_unused_chunks(prev_head);
        fx_card_boot_release(0, raw);
        return tx_err;
    }
    for (uint32_t k = 0u; k < unique; ++k) fx_native_mmu_write_pte_locked(ptes[k], 0u);
    xip_bbm_tlbi();
    for (uint32_t k = 0u; k < unique; ++k) fx_native_mmu_write_pte_locked(ptes[k], news[k]);
    xip_bbm_tlbi();
    fx_card_boot_sync_instructions();
    xip_bbm_leave(daif);
    return FX_OK; /* the DDR copy now backs live code and is never released */
}

static FxResult migrate_route_page(uintptr_t page) {
    if (xip_page_hosts_mmu_primitive(page)) return xip_swap_mmu_page(page);
    return fx_card_boot_ensure_ddr_copy(page, FX_BOOT_PAGE, 1u);
}
#define FX_MIGRATE_ROUTE_PAGE(va) migrate_route_page(va)
#define FX_MAP_ALIAS_BATCH(va, al) fx_card_boot_map_alias_raw((va), (al))
#define FX_UNMAP_ALIAS_BATCH(al) fx_card_boot_unmap_alias_raw(al)
#define FX_INVALIDATE_BATCH(cond) do { if (cond) fx_card_boot_invalidate_tlb(); } while (0)
#else
#include "card_port_install_test_defs.h"
#ifndef FX_ACTIVE_ALIAS
#define FX_ACTIVE_ALIAS() ((uintptr_t)FX_BOOT_ALIAS_ADDRESS)
#endif
#ifndef FX_ROUTE_ALIASES_BASE
#define FX_ROUTE_ALIASES_BASE(alias) FX_ROUTE_ALIASES_ADDR
#endif
#define FX_MIGRATE_ROUTE_PAGE(va) ((void)(va), FX_OK)
#define FX_MAP_ALIAS_BATCH(va, al) fx_card_boot_map_alias((va), (al))
#define FX_UNMAP_ALIAS_BATCH(al) fx_card_boot_unmap_alias(al)
#define FX_INVALIDATE_BATCH(cond) ((void)(cond))
#endif

extern _Atomic uint32_t fx_card_port_phase;

#define PHASE_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_CONTROL_ADDRESS)
#define GATE_R ((const _Atomic uint32_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 4u))
#define STATE_R ((const _Atomic uintptr_t *)(uintptr_t)(FX_BOOT_CONTROL_ADDRESS + 8u))
#define PROGRESS_R ((const _Atomic uint32_t *)(uintptr_t)FX_BOOT_PROGRESS_ADDRESS)
#define GATE_W(alias) ((_Atomic uint32_t *)((alias) + 4u))
#define STATE_W(alias) ((_Atomic uintptr_t *)((alias) + 8u))

static void gate_finish_commit(uintptr_t alias, uint32_t set_bits) {
    uint32_t g = atomic_load_explicit(GATE_R, memory_order_acquire);
    for (;;) {
        uint32_t next = (g & ~(uint32_t)FX_BOOT_GATE_COMMITTING) | set_bits;
        if (atomic_compare_exchange_weak_explicit(
                GATE_W(alias), &g, next, memory_order_acq_rel, memory_order_acquire))
            return;
    }
}

FxResult fx_card_port_install(const FxCardPayloadBoot *boot) {
    if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT)
        return FX_INTERRUPTED;
    if (atomic_load_explicit(&fx_card_port_phase, memory_order_acquire))
        return FX_STATE;
    const uintptr_t ctrl_alias = (boot && boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->alias_address)
        ? (uintptr_t)boot->alias_address : FX_ACTIVE_ALIAS();
    FxResult result = fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, ctrl_alias);
    if (result != FX_OK) return result;

#ifdef FX_PORT_INSTALL_TEST
    const int use_veneers = (boot && boot->copy != 0);
#else
    /* Production PIE gates pop (x16, x17) pushed by the 24-byte veneer island;
     * branching directly to route->gate without veneers would corrupt SP. */
    if (!boot || !boot->copy) return FX_ARGUMENT;
    const int use_veneers = 1;
#endif
    const uintptr_t veneer_base = (boot && boot->bytes >= FX_CARD_BOOT_V2_MIN_BYTES && boot->arena_address)
        ? (uintptr_t)boot->arena_address : (uintptr_t)FX_CARD_PAYLOAD_ADDRESS;
    if (use_veneers) {
        const uint32_t veneer_bytes = (uint32_t)(ROUTE_COUNT * FX_VENEER_BYTES);
        if (veneer_bytes > boot->capacity) return FX_BOUNDS;
        uint32_t veneers[ROUTE_COUNT * FX_VENEER_WORDS];
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            uint64_t target = fx_card_port_routes[i].gate;
            if (!target || (target & 3u)) return FX_INTEGRITY;
            uint32_t *v = &veneers[i * FX_VENEER_WORDS];
            v[0] = UINT32_C(0xa9bf47f0); /* stp x16, x17, [sp, #-16]! */
            v[1] = UINT32_C(0x58000070); /* ldr x16, [pc, #12]        */
            v[2] = UINT32_C(0xd61f0200); /* br  x16                   */
            v[3] = UINT32_C(0xd503201f); /* nop                       */
            v[4] = (uint32_t)(target & UINT32_C(0xffffffff));
            v[5] = (uint32_t)(target >> 32);
        }
        result = boot->copy(0u, veneers, veneer_bytes);
        if (result != FX_OK) return result;
    }

    uintptr_t page_va[ROUTE_COUNT];
    uintptr_t page_alias[ROUTE_COUNT];
    uint8_t page_open[ROUTE_COUNT];
    uint16_t route_page[ROUTE_COUNT];
    uint16_t route_off[ROUTE_COUNT];
    uint32_t branches[ROUTE_COUNT];
    size_t unique_pages = 0u;
    size_t mapped = 0u;
    const uintptr_t route_aliases_base = FX_ROUTE_ALIASES_BASE(ctrl_alias);

    /* Validate all preimages and gather unique route pages before any MMU mutation. */
    for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
        const FxPortRoute *route = &fx_card_port_routes[i];
        uintptr_t site_ptr = FX_ROUTE_SITE_PTR(route->site);
        uintptr_t page = site_ptr & ~(uintptr_t)(FX_BOOT_PAGE - 1u);
        int64_t dest = use_veneers ? (int64_t)(veneer_base + i * FX_VENEER_BYTES) : (int64_t)route->gate;
        int64_t delta = dest - (int64_t)route->site;
        if ((delta & 3) || delta < -(INT64_C(1) << 27) || delta >= (INT64_C(1) << 27) ||
            *(const volatile uint32_t *)site_ptr != route->before) {
            result = FX_INTEGRITY;
            break;
        }
        size_t pi = unique_pages;
        for (size_t k = 0u; k < unique_pages; ++k) {
            if (page_va[k] == page) { pi = k; break; }
        }
        if (pi == unique_pages) {
            page_va[unique_pages] = page;
            page_alias[unique_pages] = FX_ROUTE_ALIAS_PTR(route_aliases_base, unique_pages);
            page_open[unique_pages] = 0u;
            ++unique_pages;
        }
        route_page[i] = (uint16_t)pi;
        route_off[i] = (uint16_t)(site_ptr - page);
        branches[i] = (route->link ? UINT32_C(0x94000000) : UINT32_C(0x14000000)) |
                      ((uint32_t)(delta / 4) & UINT32_C(0x3ffffff));
    }

    /* Migrate one 4 KiB route page at a time so multiple live XIP pages are never
     * simultaneously unmapped during early boot (C-03). */
    if (result == FX_OK && unique_pages) {
        for (size_t i = 0u; i < unique_pages && result == FX_OK; ++i)
            result = FX_MIGRATE_ROUTE_PAGE(page_va[i]);
    }

    /* Batch raw alias mappings and perform ONE TLB invalidation before verifying preimages (P1-03). */
    if (result == FX_OK) {
        for (size_t k = 0u; k < unique_pages; ++k) {
            result = FX_MAP_ALIAS_BATCH(page_va[k], page_alias[k]);
            if (result != FX_OK) break;
            page_open[k] = 1u;
            ++mapped;
        }
    }

    FX_INVALIDATE_BATCH(mapped != 0u);
    if (result == FX_OK) {
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            if (*(const volatile uint32_t *)FX_ROUTE_WRITE_PTR(page_alias[route_page[i]], route_off[i]) !=
                fx_card_port_routes[i].before) {
                result = FX_INTEGRITY;
                break;
            }
        }
    }

    int committing = 0;
    if (result == FX_OK) {
        /* Atomically enter COMMITTING only if ABORT has not been set. */
        uint32_t g = atomic_load_explicit(GATE_R, memory_order_acquire);
        for (;;) {
            if (g & FX_BOOT_GATE_ABORT) {
                result = FX_INTERRUPTED;
                break;
            }
            if (atomic_compare_exchange_weak_explicit(
                    GATE_W(ctrl_alias), &g, g | FX_BOOT_GATE_COMMITTING,
                    memory_order_acq_rel, memory_order_acquire)) {
                committing = 1;
                break;
            }
        }
    }

    int written = 0;
    if (result == FX_OK && committing) {
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            uintptr_t dst = FX_ROUTE_WRITE_PTR(page_alias[route_page[i]], route_off[i]);
            atomic_store_explicit((_Atomic uint32_t *)dst, branches[i], memory_order_relaxed);
            fx_card_boot_clean(dst, 4u);
        }
        fx_card_boot_sync_instructions();
        written = 1;
        /* Cancel BEFORE unmapping if ABORT arrived while COMMITTING was held. */
        if (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT)
            result = FX_INTERRUPTED;
    }

    if (result == FX_OK) {
        int any_unmapped = 0;
        for (size_t k = mapped; k > 0u; --k) {
            size_t idx = k - 1u;
            FxResult cleanup = FX_UNMAP_ALIAS_BATCH(page_alias[idx]);
            if (cleanup == FX_OK) {
                page_open[idx] = 0u;
                any_unmapped = 1;
            } else {
                /* Mark uncertain (2) so rollback verifies/re-maps via ensure_alias before writing. */
                page_open[idx] = 2u;
                result = cleanup;
                break;
            }
        }
        FX_INVALIDATE_BATCH(any_unmapped || result != FX_OK);
        /* Re-check ABORT after unmap before publishing fx_card_port_phase = 1 (R4-01). */
        if (result == FX_OK &&
            (atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT)) {
            result = FX_INTERRUPTED;
        }
    }

    uint32_t finish_bits = 0u;
    if (result != FX_OK && written) {
        /* Revert every patched route back to route->before on post-write failure. */
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            size_t pi = route_page[i];
            if (page_open[pi] == 0u) {
                if (fx_card_boot_map_alias(page_va[pi], page_alias[pi]) == FX_OK)
                    page_open[pi] = 1u;
            } else if (page_open[pi] == 2u) {
                /* Previous unmap failed; verify alias is still writable or re-map safely (F-14). */
                if (fx_card_boot_ensure_alias(page_va[pi], page_alias[pi]) == FX_OK)
                    page_open[pi] = 1u;
                else
                    page_open[pi] = 0u;
            }
            if (page_open[pi] == 1u) {
                uintptr_t dst = FX_ROUTE_WRITE_PTR(page_alias[pi], route_off[i]);
                atomic_store_explicit((_Atomic uint32_t *)dst, fx_card_port_routes[i].before,
                                      memory_order_relaxed);
                fx_card_boot_clean(dst, 4u);
            }
        }
        fx_card_boot_sync_instructions();
        for (size_t i = 0u; i < ROUTE_COUNT; ++i) {
            uintptr_t site_ptr = FX_ROUTE_SITE_PTR(fx_card_port_routes[i].site);
            if (*(const volatile uint32_t *)site_ptr != fx_card_port_routes[i].before)
                finish_bits |= FX_BOOT_GATE_ROLLBACK_FAILED;
        }
    }

    int any_cleanup = 0;
    for (size_t k = mapped; k > 0u; --k) {
        size_t idx = k - 1u;
        if (page_open[idx]) {
#ifndef FX_PORT_INSTALL_TEST
            (void)fx_card_boot_unmap_alias_raw(page_alias[idx]);
#else
            (void)fx_card_boot_unmap_alias(page_alias[idx]);
#endif
            page_open[idx] = 0u;
            any_cleanup = 1;
        }
    }
#ifndef FX_PORT_INSTALL_TEST
    if (any_cleanup) fx_card_boot_invalidate_tlb();
#else
    (void)any_cleanup;
#endif

    if (result == FX_OK && committing) {
        /* PIE Port has real writable .data: publish phase directly without alias churn. */
        atomic_store_explicit(&fx_card_port_phase, 1u, memory_order_release);
        fx_card_boot_sync_instructions();
        finish_bits |= FX_BOOT_GATE_COMMITTED;
        /* Publication owns these retained routes for the rest of the boot. */
    }
    if (committing)
        gate_finish_commit(ctrl_alias, finish_bits);
    return result;
}

uintptr_t fx_card_port_state_get(void) {
    return atomic_load_explicit(STATE_R, memory_order_acquire);
}

uintptr_t fx_card_port_state_publish(uintptr_t candidate) {
    uintptr_t current = fx_card_port_state_get();
    if (current || !candidate) return current;
    uintptr_t alias = FX_ACTIVE_ALIAS();
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, alias) != FX_OK) return 0u;
    uintptr_t expected = 0u;
    if (atomic_compare_exchange_strong_explicit(STATE_W(alias), &expected, candidate,
            memory_order_acq_rel, memory_order_acquire)) {
        return candidate;
    }
    return expected;
}

static _Atomic uint32_t g_shutdown_aborted;
static _Atomic uint32_t g_shutdown_requested;

void fx_card_port_notify_shutdown(void) {
    /* Always latch Port-owned shutdown flag even if a private TTBR0 root lacks alias (M-11). */
    atomic_store_explicit(&g_shutdown_requested, 1u, memory_order_release);
    uintptr_t alias = FX_ACTIVE_ALIAS();
    if (atomic_load_explicit(PHASE_R, memory_order_acquire) != 0u &&
        fx_card_boot_alias_live(FX_BOOT_CONTROL_ADDRESS, alias)) {
        uint32_t prev = atomic_fetch_or_explicit(GATE_W(alias), FX_BOOT_GATE_ABORT, memory_order_acq_rel);
        if (!(prev & FX_BOOT_GATE_ABORT))
            atomic_store_explicit(&g_shutdown_aborted, 1u, memory_order_release);
    }
}

void fx_card_port_cancel_shutdown(void) {
    atomic_store_explicit(&g_shutdown_requested, 0u, memory_order_release);
    uintptr_t alias = FX_ACTIVE_ALIAS();
    if (!atomic_exchange_explicit(&g_shutdown_aborted, 0u, memory_order_acq_rel))
        return;
    if (atomic_load_explicit(PHASE_R, memory_order_acquire) != 0u &&
        fx_card_boot_alias_live(FX_BOOT_CONTROL_ADDRESS, alias))
        atomic_fetch_and_explicit(GATE_W(alias), ~(uint32_t)FX_BOOT_GATE_ABORT, memory_order_release);
}

int fx_card_port_boot_aborted(void) {
    if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) != 0u)
        return 1;
    if ((atomic_load_explicit(GATE_R, memory_order_acquire) & FX_BOOT_GATE_ABORT) != 0u)
        return 1;
    return fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED;
}

int fx_card_port_card_mounted(void) {
    return fx_card_boot_mount_state(0) == FX_CARD_MOUNT_READY;
}

void fx_card_port_wait_boot(void) {
    uint32_t phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
    if (phase == 0u || phase == 2u || phase == 4u) return;
    if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) != 0u) return;
    if (atomic_load_explicit(GATE_R, memory_order_acquire) &
        (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED))
        return;
    const uint64_t began = fx_card_boot_clock_ms(0);
    uint64_t last_progress_ms = began;
    uint32_t last_seq = atomic_load_explicit(PROGRESS_R, memory_order_acquire);
    uint32_t idle_iters = 0u;
    /* Progress-lease wait (SL-10): renews 10 s idle lease while progress_seq advances,
     * bounded by 30 s hard cap and independent iteration caps. */
    for (uint32_t iter = 0u; iter < 6001u; ++iter) {
        phase = atomic_load_explicit(PHASE_R, memory_order_acquire);
        if (phase == 0u || phase == 2u || phase == 4u) return;
        if (atomic_load_explicit(&g_shutdown_requested, memory_order_acquire) != 0u) return;
        uint32_t gate = atomic_load_explicit(GATE_R, memory_order_acquire);
        if (gate & (FX_BOOT_GATE_READY | FX_BOOT_GATE_ABORT | FX_BOOT_GATE_BARRIER_EXPIRED)) return;
        if (phase == 1u && fx_card_boot_mount_state(0) == FX_CARD_MOUNT_FAILED) return;
        uint64_t now = fx_card_boot_clock_ms(0);
        uint32_t seq = atomic_load_explicit(PROGRESS_R, memory_order_acquire);
        if (seq != last_seq) {
            last_seq = seq;
            last_progress_ms = now;
            idle_iters = 0u;
        } else {
            ++idle_iters;
        }
        if (idle_iters >= 2001u ||
            (now >= last_progress_ms && (now - last_progress_ms) >= 10000u) ||
            (now >= began && (now - began) >= 30000u))
            break;
        if (fx_card_boot_wait_ms(0, 5u) != FX_OK) break;
    }
    /* Latch BARRIER_EXPIRED so subsequent Stage-4 events never stack hangs (P1-05). */
    uintptr_t alias = FX_ACTIVE_ALIAS();
    if (fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, alias) == FX_OK)
        atomic_fetch_or_explicit(GATE_W(alias), FX_BOOT_GATE_BARRIER_EXPIRED, memory_order_release);
}

#if !defined(FX_PORT_INSTALL_TEST) || defined(FX_PORT_INSTALL_TEST_ATTACH)
FxResult fx_card_port_attach(void) {
    uintptr_t alias = FX_ACTIVE_ALIAS();
    FxResult r = fx_card_boot_ensure_alias(FX_BOOT_CONTROL_ADDRESS, alias);
    if (r != FX_OK) return r;
    uint32_t state = atomic_load_explicit(GATE_R, memory_order_acquire);
    if (state & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (state & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
    uint32_t prev = atomic_fetch_or_explicit(GATE_W(alias), FX_BOOT_GATE_ATTACHED, memory_order_acq_rel);
    if (prev & FX_BOOT_GATE_ABORT) return FX_INTERRUPTED;
    if (prev & FX_BOOT_GATE_ATTACHED) return FX_BUSY;
#ifdef FX_PORT_INSTALL_TEST_ATTACH
    extern FxResult fx_test_port_attach_hook(void);
    r = fx_test_port_attach_hook();
#elif defined(FX_CARD_PORT_ATTACH)
    extern FxResult FX_CARD_PORT_ATTACH(void);
    r = FX_CARD_PORT_ATTACH();
#else
    extern FxResult fx_port_card_attach(void);
    r = fx_port_card_attach();
#endif
    if (r == FX_OK)
        atomic_fetch_or_explicit(GATE_W(alias), FX_BOOT_GATE_READY, memory_order_release);
    return r;
}
#endif
