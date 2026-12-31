#include "micro_rtos.h"
#include "fenestra_memory.h"

#define PA_MASK UINT64_C(0x0000fffffffff000)

static _Atomic uint32_t g_pt_lock = 0u;

static inline void clean_dcache_line(uintptr_t va) {
    __asm__ volatile("dc cvac, %0" :: "r"(va) : "memory");
}

static void clean_dcache_range(uintptr_t addr, size_t bytes) {
    uintptr_t p = addr & ~(uintptr_t)63u;
    uintptr_t end = addr + bytes;
    for (; p < end; p += 64u)
        clean_dcache_line(p);
    __asm__ volatile("dsb ish" ::: "memory");
}

static void clean_inval_dcache_range(uintptr_t addr, size_t bytes) {
    uintptr_t p = addr & ~(uintptr_t)63u;
    uintptr_t end = addr + bytes;
    for (; p < end; p += 64u)
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

static uint64_t make_pte(uint64_t pa, uint32_t mair_idx, int writable, int executable, int level3) {
    uint64_t d = (pa & PA_MASK) | ((uint64_t)(mair_idx & 7u) << 2u) | (UINT64_C(1) << 10u);
    if (mair_idx == 0u)
        d |= (UINT64_C(3) << 8u); /* Inner Shareable Normal WBWA */
    d |= (UINT64_C(1) << 54u);    /* UXN = 1 in kernel TTBR0 roots */
    if (!writable) {
        d |= (UINT64_C(1) << 7u); /* AP[2] = 1 (Read-Only) */
        if (executable)
            d |= (UINT64_C(1) << 6u); /* AP[1] = 1 on RO+Exec code (matches stock SOLID OS 0x...7cf!) */
    }
    if (!executable)
        d |= (UINT64_C(1) << 53u); /* PXN = 1 */
    d |= level3 ? UINT64_C(3) : UINT64_C(1);
    return d;
}

static void phys_zero_bytes(uintptr_t addr, size_t len) {
    volatile uint8_t *p = (volatile uint8_t *)addr;
    for (size_t i = 0u; i < len; ++i)
        p[i] = 0u;
}

static void phys_copy_bytes(uintptr_t dst_addr, const uint8_t *src, size_t len) {
    volatile uint8_t *d = (volatile uint8_t *)dst_addr;
    for (size_t i = 0u; i < len; ++i)
        d[i] = src[i];
}

void rtos_apply_xip_seeds_phys(const FxQemuTargetConfig *cfg) {
    /* Runs BEFORE MMU enable on Core 0 (SCTLR_EL1.M == 0 -> Device-nGnRnE semantics):
     * MUST use byte-wise stores so unaligned offsets never trigger DFSC=0x21 alignment fault! */
    const uint8_t *blob = (const uint8_t *)(uintptr_t)RTOS_BLOB_ADDR;
    if (cfg->synthetic_mode) {
        /* Clear arena..control [0x501a0000, 0x50200000) before seeding. */
        phys_zero_bytes((uintptr_t)(RTOS_XIP_PA_BASE + UINT64_C(0x001a0000)), 0x60000u);
    }
    const FxXipSeedDesc *seeds = (const FxXipSeedDesc *)(blob + cfg->xip_seeds_offset);
    if (cfg->synthetic_mode) {
        for (uint32_t i = 0u; i < cfg->xip_seed_count; ++i) {
            uint64_t pg_start = (RTOS_XIP_PA_BASE + seeds[i].xip_offset) & ~UINT64_C(0xfff);
            uint64_t pg_end = (RTOS_XIP_PA_BASE + seeds[i].xip_offset + seeds[i].byte_len + 0xfffu) & ~UINT64_C(0xfff);
            phys_zero_bytes((uintptr_t)pg_start, (size_t)(pg_end - pg_start));
        }
    }
    for (uint32_t i = 0u; i < cfg->xip_seed_count; ++i) {
        uintptr_t dst = (uintptr_t)(RTOS_XIP_PA_BASE + seeds[i].xip_offset);
        const uint8_t *src = blob + seeds[i].data_offset;
        phys_copy_bytes(dst, src, seeds[i].byte_len);
        clean_inval_dcache_range(dst, seeds[i].byte_len);
    }
    if (cfg->nor_ddr_code_va >= UINT32_C(0x40200000) && cfg->nor_ddr_code_va < UINT32_C(0x48000000)) {
        uint64_t src_pg = RTOS_XIP_PA_BASE + ((uint64_t)(cfg->nor_ddr_code_va & ~UINT32_C(0xfff)) - RTOS_XIP_VA_BASE);
        phys_copy_bytes((uintptr_t)RTOS_SOLID_DDR_PA, (const uint8_t *)(uintptr_t)src_pg, 4096u);
        clean_inval_dcache_range((uintptr_t)RTOS_SOLID_DDR_PA, 4096u);
    }
    static const uint8_t k_nonid_tag[8] = { 'P', 'A', '!', '=', 'V', 'A', 'O', 'K' };
    phys_copy_bytes((uintptr_t)(RTOS_NONID_RO_PA + UINT64_C(0x001fd000)), k_nonid_tag, sizeof(k_nonid_tag));
    clean_inval_dcache_range((uintptr_t)(RTOS_NONID_RO_PA + UINT64_C(0x001fd000)), sizeof(k_nonid_tag));
}

static void populate_pagetables_at(uint64_t l1_a_base, uint64_t l1_b_base, uint64_t pool_base, uint64_t nor_ddr_code_va) {
    uint64_t *l1_a          = (uint64_t *)(uintptr_t)l1_a_base;
    uint64_t *l1_b          = (uint64_t *)(uintptr_t)l1_b_base;
    uint64_t *l2_low_a      = (uint64_t *)(uintptr_t)(pool_base + 0u * 4096u);
    uint64_t *l2_low_b      = (uint64_t *)(uintptr_t)(pool_base + 1u * 4096u);
    uint64_t *l3_0_a        = (uint64_t *)(uintptr_t)(pool_base + 2u * 4096u);
    uint64_t *l3_0_b        = (uint64_t *)(uintptr_t)(pool_base + 3u * 4096u);
    uint64_t *l2_ddr_a      = (uint64_t *)(uintptr_t)(pool_base + 4u * 4096u);
    uint64_t *l2_ddr_b      = (uint64_t *)(uintptr_t)(pool_base + 5u * 4096u);
    uint64_t *l3_pt_a       = (uint64_t *)(uintptr_t)(pool_base + 6u * 4096u);
    uint64_t *l3_pt_b       = (uint64_t *)(uintptr_t)(pool_base + 7u * 4096u);
    uint64_t *l3_ddr_sol_a  = (uint64_t *)(uintptr_t)(pool_base + 8u * 4096u);
    uint64_t *l3_ddr_sol_b  = (uint64_t *)(uintptr_t)(pool_base + 9u * 4096u);

    /* Clear unused pool pages [10..159] and unused L1/L2/L3 slots carefully so
     * live kernel mappings at L2[96..119] (0x4c000000) and L2[320] (0x68000000)
     * never experience a transient unmap if called while MMU is already ON! */
    memset((void *)(uintptr_t)(pool_base + 10u * 4096u), 0, (RTOS_POOL_PAGES - 10u) * 4096u);

    /* Populate L3_0_a & L3_0_b: VA [0x40000000, 0x40200000) -> identity PA (FxNorNative mapped == physical)
     * Pages 0..510 are RO+Exec; Page 511 (0x401ff000) is RO+NX non-DDR! */
    for (uint32_t i = 0u; i < 512u; ++i) {
        uint64_t pa = RTOS_XIP_PA_BASE + (uint64_t)i * 4096u;
        int exec = (i != 511u);
        uint64_t pte = make_pte(pa, 0u, 0, exec, 1);
        l3_0_a[i] = pte;
        l3_0_b[i] = pte;
    }

    /* Populate L3_pt_a & L3_pt_b: VA [0x68000000, 0x680b0000) -> PA [0x58000000, 0x580b0000) RW+NX.
     * Never zero live slots [0..1] or [16..175] while MMU is ON (self-maps l3_pt_a/l3_pt_b!). */
    l3_pt_a[0] = make_pte(RTOS_PT_PA_L1_A, 0u, 1, 0, 1);
    l3_pt_a[1] = make_pte(RTOS_PT_PA_L1_B, 0u, 1, 0, 1);
    l3_pt_b[0] = make_pte(RTOS_PT_PA_L1_A, 0u, 1, 0, 1);
    l3_pt_b[1] = make_pte(RTOS_PT_PA_L1_B, 0u, 1, 0, 1);
    for (uint32_t i = 2u; i < 16u; ++i) {
        l3_pt_a[i] = 0u;
        l3_pt_b[i] = 0u;
    }
    for (uint32_t i = 0u; i < RTOS_POOL_PAGES; ++i) {
        uint64_t pte = make_pte(RTOS_PT_PA_POOL + (uint64_t)i * 4096u, 0u, 1, 0, 1);
        l3_pt_a[16u + i] = pte;
        l3_pt_b[16u + i] = pte;
    }
    for (uint32_t i = 16u + RTOS_POOL_PAGES; i < 512u; ++i) {
        l3_pt_a[i] = 0u;
        l3_pt_b[i] = 0u;
    }

    /* Populate L2_ddr_a & L2_ddr_b: VA [0xa00000000, 0xa0fe00000) 127 x 2 MiB RW+NX blocks.
     * Leave slot 127 ([0xa0fe00000, 0xa10000000)) UNMAPPED so RTOS_SOLID_DDR_PA is NOT
     * identity-mapped RW, exercising fx_native_mmu_patch_ddr_in_place() Fallback path 2
     * (temporary RW scratch VA via FxNativeL3Pool) on real hardware MMU! */
    memset(l2_ddr_a, 0, 4096u);
    memset(l2_ddr_b, 0, 4096u);
    for (uint32_t i = 0u; i < 127u; ++i) {
        uint64_t pa = RTOS_DDR_BASE + ((uint64_t)i << 21u);
        uint64_t blk = make_pte(pa, 0u, 1, 0, 0);
        l2_ddr_a[i] = blk;
        l2_ddr_b[i] = blk;
    }

    /* Populate L2_low_a & L2_low_b:
     *  - [0]        -> L3_0_a / L3_0_b
     *  - [1..63]    -> 2 MiB RO+Exec XIP blocks -> identity PA [0x40200000, 0x48000000)
     *  - [64..95]   -> 0 (unmapped)
     *  - [96..119]  -> 2 MiB RWX micro-RTOS kernel + target blob [0x4c000000, 0x4f000000)
     *  - [120..319] -> 0 (COMPLETELY UNMAPPED: covers ALL XIP PAs 0x50..0x58 and PT PAs 0x58..!)
     *  - [320]      -> L3_pt_a / L3_pt_b (VA 0x68000000..0x680b0000 -> PA 0x58000000..0x580b0000)
     *  - [321..511] -> 0 (unmapped alias/scratch arena 0x68200000..0x80000000)
     */
    l2_low_a[0] = (RTOS_PT_PA_POOL + 2u * 4096u) | UINT64_C(3);
    l2_low_b[0] = (RTOS_PT_PA_POOL + 3u * 4096u) | UINT64_C(3);
    for (uint32_t i = 1u; i < 64u; ++i) {
        uint64_t pa = RTOS_XIP_PA_BASE + ((uint64_t)i << 21u);
        uint64_t blk = make_pte(pa, 0u, 0, 1, 0);
        l2_low_a[i] = blk;
        l2_low_b[i] = blk;
    }
    if (nor_ddr_code_va >= UINT64_C(0x40200000) && nor_ddr_code_va < RTOS_XIP_VA_END) {
        uint32_t blk_i2 = (uint32_t)((nor_ddr_code_va - RTOS_XIP_VA_BASE) >> 21u);
        uint64_t blk_pa = RTOS_XIP_PA_BASE + ((uint64_t)blk_i2 << 21u);
        uint32_t target_i3 = (uint32_t)((nor_ddr_code_va >> 12u) & 511u);
        for (uint32_t k = 0u; k < 512u; ++k) {
            uint64_t pa = (k == target_i3) ? RTOS_SOLID_DDR_PA : (blk_pa + (uint64_t)k * 4096ULL);
            uint64_t pte = make_pte(pa, 0u, 0, 1, 1); /* stock SOLID OS 0x...7cf RO+Exec */
            l3_ddr_sol_a[k] = pte;
            l3_ddr_sol_b[k] = pte;
        }
        l2_low_a[blk_i2] = (RTOS_PT_PA_POOL + 8u * 4096u) | UINT64_C(3);
        l2_low_b[blk_i2] = (RTOS_PT_PA_POOL + 9u * 4096u) | UINT64_C(3);
    }
    for (uint32_t i = 64u; i < 96u; ++i) {
        l2_low_a[i] = 0u;
        l2_low_b[i] = 0u;
    }
    for (uint32_t i = 96u; i < 120u; ++i) {
        uint64_t pa = UINT64_C(0x40000000) + ((uint64_t)i << 21u);
        uint64_t blk = make_pte(pa, 0u, 1, 1, 0);
        l2_low_a[i] = blk;
        l2_low_b[i] = blk;
    }
    for (uint32_t i = 120u; i < 320u; ++i) {
        l2_low_a[i] = 0u;
        l2_low_b[i] = 0u;
    }
    l2_low_a[320] = (RTOS_PT_PA_POOL + 6u * 4096u) | UINT64_C(3);
    l2_low_b[320] = (RTOS_PT_PA_POOL + 7u * 4096u) | UINT64_C(3);
    for (uint32_t i = 321u; i < 512u; ++i) {
        l2_low_a[i] = 0u;
        l2_low_b[i] = 0u;
    }
    /* Non-identity RO+Exec PA != VA control window: VA 0x69000000..0x69200000 -> PA 0x50000000..0x50200000 */
    l2_low_a[328] = make_pte(RTOS_NONID_RO_PA, 0u, 0, 1, 0);
    l2_low_b[328] = make_pte(RTOS_NONID_RO_PA, 0u, 0, 1, 0);

    /* Populate L1_a & L1_b:
     *  - L1[0]  -> 1 GiB Device-nGnRnE [0x00000000, 0x40000000) (GICv2 & UART)
     *  - L1[1]  -> L2_low_a / L2_low_b
     *  - L1[40] -> L2_ddr_a / L2_ddr_b ([0xa00000000, 0xa10000000))
     */
    for (uint32_t i = 0u; i < 512u; ++i) {
        if (i == 0u || i == 1u || i == 40u) continue;
        l1_a[i] = 0u;
        l1_b[i] = 0u;
    }
    uint64_t dev_l1 = make_pte(UINT64_C(0x00000000), 1u, 1, 0, 0);
    l1_a[0]  = dev_l1;
    l1_b[0]  = dev_l1;
    l1_a[1]  = (RTOS_PT_PA_POOL + 0u * 4096u) | UINT64_C(3);
    l1_b[1]  = (RTOS_PT_PA_POOL + 1u * 4096u) | UINT64_C(3);
    l1_a[40] = (RTOS_PT_PA_POOL + 4u * 4096u) | UINT64_C(3);
    l1_b[40] = (RTOS_PT_PA_POOL + 5u * 4096u) | UINT64_C(3);
}

void rtos_build_dual_pagetables_phys(const FxQemuTargetConfig *cfg) {
    memset((void *)(uintptr_t)RTOS_PT_PA_L1_A, 0, 8192u);
    populate_pagetables_at(RTOS_PT_PA_L1_A, RTOS_PT_PA_L1_B, RTOS_PT_PA_POOL,
                           cfg ? (uint64_t)cfg->nor_ddr_code_va : 0u);
    clean_inval_dcache_range((uintptr_t)RTOS_PT_PA_L1_A, 8192u);
    clean_inval_dcache_range((uintptr_t)RTOS_PT_PA_POOL, RTOS_POOL_PAGES * 4096u);
}

void rtos_enable_core_mmu(uint32_t core_id) {
    /* Core 2 runs on distinct private TTBR0_EL1 root g_l1_b (PA 0x58001000)! */
    uint64_t ttbr0 = (core_id == 2u) ? RTOS_PT_PA_L1_B : RTOS_PT_PA_L1_A;
    rtos_enable_mmu_asm(ttbr0, RTOS_TCR_EL1_VAL, RTOS_MAIR_EL1_VAL);
}

void rtos_populate_mmu_context_ram(const FxQemuTargetConfig *cfg) {
    /* Rebuilds dual page tables via VA 0x68000000+ (when MMU is already ON) and
     * initializes Nikon's 88-byte FxNativeMmuContext in DDR with private_roots = 1! */
    populate_pagetables_at(RTOS_PT_VA_L1_A, RTOS_PT_VA_L1_B, RTOS_PT_VA_POOL,
                           cfg ? (uint64_t)cfg->nor_ddr_code_va : 0u);
    clean_dcache_range((uintptr_t)RTOS_PT_VA_L1_A, 8192u);
    clean_dcache_range((uintptr_t)RTOS_PT_VA_POOL, RTOS_POOL_PAGES * 4096u);
    rtos_mmu_invalidate_all();

    FxNativeMmuContext *ctx = (FxNativeMmuContext *)(uintptr_t)cfg->mmu_ctx_va;
    memset(ctx, 0, sizeof(*ctx));
    ctx->root = (uintptr_t)RTOS_PT_VA_L1_A;
    ctx->pool = (uintptr_t)RTOS_PT_VA_POOL;
    ctx->pages = RTOS_POOL_PAGES;
    ctx->allocated[0] = 0xffu; /* Pages 0..9 pre-allocated for L2/L3 tables of roots A & B */
    ctx->allocated[1] = 0x03u;
    ctx->physical_root = RTOS_PT_PA_L1_A;
    ctx->physical_pool = RTOS_PT_PA_POOL;
    ctx->private_roots = 1u;
    ctx->roots[0] = (uintptr_t)RTOS_PT_VA_L1_A; /* Core 1 */
    ctx->roots[1] = (uintptr_t)RTOS_PT_VA_L1_B; /* Core 2 distinct root! */
    ctx->roots[2] = (uintptr_t)RTOS_PT_VA_L1_A; /* Core 3 */
    clean_dcache_range((uintptr_t)ctx, sizeof(*ctx));
}

int rtos_run_planted_pa_deref_control(uint32_t core_id, uint64_t unmapped_pa) {
    /* Planted PA == VA dereference negative control (#214):
     * Attempt an actual hardware LDR from `unmapped_pa` (e.g. TTBR0_EL1 PA 0x58000000/0x58001000
     * or non-identity control PA 0x501fd000). MUST fault with ESR_EL1.EC == 0x25 and FAR == unmapped_pa! */
    atomic_store_explicit(&g_caught_esr[core_id], 0u, memory_order_relaxed);
    atomic_store_explicit(&g_caught_far[core_id], 0u, memory_order_relaxed);
    atomic_store_explicit(&g_expect_data_abort[core_id], 1u, memory_order_release);
    uint64_t dummy = 0u;
    __asm__ volatile(
        "ldr %0, [%1]\n"
        : "=r"(dummy)
        : "r"(unmapped_pa)
        : "memory"
    );
    (void)dummy;
    atomic_store_explicit(&g_expect_data_abort[core_id], 0u, memory_order_release);
    uint64_t esr = atomic_load_explicit(&g_caught_esr[core_id], memory_order_acquire);
    uint64_t far = atomic_load_explicit(&g_caught_far[core_id], memory_order_acquire);
    return ((esr >> 26u) == 0x25u) && (far == unmapped_pa);
}

void rtos_mmu_invalidate_all(void) {
    __asm__ volatile(
        "dsb sy\n"
        "tlbi vmalle1is\n"
        "ic ialluis\n"
        "dsb sy\n"
        "isb\n"
        ::: "memory"
    );
}

static uint64_t *table_pa_to_va(const FxNativeMmuContext *view, uint64_t pa) {
    if (!pa || (pa & 0xfffULL)) return NULL;
    if (pa == RTOS_PT_PA_L1_A) return (uint64_t *)(uintptr_t)RTOS_PT_VA_L1_A;
    if (pa == RTOS_PT_PA_L1_B) return (uint64_t *)(uintptr_t)RTOS_PT_VA_L1_B;
    if (view && view->pool && view->physical_pool && pa >= view->physical_pool) {
        uint64_t span = (uint64_t)RTOS_POOL_PAGES * 4096ULL;
        if (pa - view->physical_pool < span)
            return (uint64_t *)(uintptr_t)(view->pool + (pa - view->physical_pool));
    }
    if (pa >= RTOS_PT_PA_POOL && pa < RTOS_PT_PA_POOL + (uint64_t)RTOS_POOL_PAGES * 4096ULL)
        return (uint64_t *)(uintptr_t)(RTOS_PT_VA_POOL + (pa - RTOS_PT_PA_POOL));
    if (pa >= RTOS_DDR_BASE && pa < RTOS_SOLID_DDR_PA)
        return (uint64_t *)(uintptr_t)pa;
    return NULL;
}

static int alloc_pool_page(FxNativeMmuContext *view, uint64_t **va_out, uint64_t *pa_out) {
    uint32_t limit = fx_native_mmu_view_pages(view);
    for (uint32_t i = 0u; i < limit; ++i) {
        uint32_t byte_i = i >> 3u;
        uint8_t mask = (uint8_t)(1u << (i & 7u));
        if (!(view->allocated[byte_i] & mask)) {
            view->allocated[byte_i] = (uint8_t)(view->allocated[byte_i] | mask);
            uint64_t va = (uint64_t)view->pool + (uint64_t)i * 4096ULL;
            uint64_t pa = view->physical_pool + (uint64_t)i * 4096ULL;
            memset((void *)(uintptr_t)va, 0, 4096u);
            clean_dcache_range((uintptr_t)va, 4096u);
            *va_out = (uint64_t *)(uintptr_t)va;
            *pa_out = pa;
            return 0;
        }
    }
    return -12;
}

static int walk_leaf_locked(const FxNativeMmuContext *view, uint64_t va, uint64_t *leaf_out, uint32_t *lvl_out) {
    if (!view || !view->root || (view->root & 0xfffu) || va >= (UINT64_C(1) << 39u))
        return -22;
    uint64_t *l1 = (uint64_t *)(uintptr_t)view->root;
    uint64_t e1 = l1[(va >> 30u) & 511u];
    if ((e1 & 3u) == 0u) return -26;
    if ((e1 & 3u) == 1u) {
        *leaf_out = e1;
        *lvl_out = 1u;
        return 0;
    }
    uint64_t *l2 = table_pa_to_va(view, e1 & PA_MASK);
    if (!l2) return -22;
    uint64_t e2 = l2[(va >> 21u) & 511u];
    if ((e2 & 3u) == 0u) return -26;
    if ((e2 & 3u) == 1u) {
        *leaf_out = e2;
        *lvl_out = 2u;
        return 0;
    }
    uint64_t *l3 = table_pa_to_va(view, e2 & PA_MASK);
    if (!l3) return -22;
    uint64_t e3 = l3[(va >> 12u) & 511u];
    if ((e3 & 3u) != 3u) return -26;
    *leaf_out = e3;
    *lvl_out = 3u;
    return 0;
}

static int ensure_l3_pte_locked(FxNativeMmuContext *view, uint64_t va, int create_missing, uint64_t **pte_out) {
    if (!view || !view->root || (view->root & 0xfffu) || va >= (UINT64_C(1) << 39u))
        return -22;
    uint64_t *l1 = (uint64_t *)(uintptr_t)view->root;
    uint32_t i1 = (uint32_t)((va >> 30u) & 511u);
    uint64_t e1 = l1[i1];
    uint64_t *l2 = NULL;
    if ((e1 & 3u) == 0u) {
        if (!create_missing) return -26;
        uint64_t l2_pa = 0u;
        int rc = alloc_pool_page(view, &l2, &l2_pa);
        if (rc) return rc;
        l1[i1] = (l2_pa & PA_MASK) | UINT64_C(3);
        clean_dcache_line((uintptr_t)&l1[i1]);
        __asm__ volatile("dsb ishst" ::: "memory");
    } else if ((e1 & 3u) == 3u) {
        l2 = table_pa_to_va(view, e1 & PA_MASK);
        if (!l2) return -22;
    } else {
        return -22;
    }

    uint32_t i2 = (uint32_t)((va >> 21u) & 511u);
    uint64_t e2 = l2[i2];
    uint64_t *l3 = NULL;
    if ((e2 & 3u) == 0u) {
        if (!create_missing) return -26;
        uint64_t l3_pa = 0u;
        int rc = alloc_pool_page(view, &l3, &l3_pa);
        if (rc) return rc;
        l2[i2] = (l3_pa & PA_MASK) | UINT64_C(3);
        clean_dcache_line((uintptr_t)&l2[i2]);
        __asm__ volatile("dsb ishst" ::: "memory");
    } else if ((e2 & 3u) == 1u) {
        /* ARMv8 Break-Before-Make split of 2 MiB L2 block into 512 x 4 KiB L3 PTEs */
        uint64_t l3_pa = 0u;
        int rc = alloc_pool_page(view, &l3, &l3_pa);
        if (rc) return rc;
        uint64_t blk_pa = e2 & UINT64_C(0x0000ffffffe00000);
        uint64_t attrs = e2 & ~(PA_MASK | UINT64_C(3) | (UINT64_C(1) << 52u));
        for (uint32_t k = 0u; k < 512u; ++k)
            l3[k] = attrs | (blk_pa + (uint64_t)k * 4096ULL) | UINT64_C(3);
        clean_dcache_range((uintptr_t)l3, 4096u);
        l2[i2] = 0u;
        clean_dcache_line((uintptr_t)&l2[i2]);
        __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory");
        l2[i2] = (l3_pa & PA_MASK) | UINT64_C(3);
        clean_dcache_line((uintptr_t)&l2[i2]);
        __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory");
    } else {
        l3 = table_pa_to_va(view, e2 & PA_MASK);
        if (!l3) return -22;
    }
    *pte_out = &l3[(va >> 12u) & 511u];
    return 0;
}

int32_t rtos_mmu_ctx_attributes(const FxNativeMmuContext *view, uint64_t va, uint32_t *attr_out) {
    if (!attr_out) return -22;
    rtos_spin_lock(&g_pt_lock);
    uint64_t leaf = 0u;
    uint32_t lvl = 0u;
    int rc = walk_leaf_locked(view, va, &leaf, &lvl);
    rtos_spin_unlock(&g_pt_lock);
    if (rc) return rc;
    uint32_t ro = (leaf & (UINT64_C(1) << 7u)) ? 1u : 0u;
    uint32_t ex = (leaf & (UINT64_C(1) << 53u)) ? 0u : 2u;
    uint32_t dev = (((leaf >> 2u) & 7u) == 1u) ? (1u << 30u) : 0x100u;
    *attr_out = dev | ro | ex;
    return 0;
}

int32_t rtos_mmu_ctx_translate(const FxNativeMmuContext *view, uint64_t va, uint64_t *pa_out) {
    if (!pa_out) return -22;
    rtos_spin_lock(&g_pt_lock);
    uint64_t leaf = 0u;
    uint32_t lvl = 0u;
    int rc = walk_leaf_locked(view, va, &leaf, &lvl);
    rtos_spin_unlock(&g_pt_lock);
    if (rc) return rc;
    if (lvl == 1u)
        *pa_out = (leaf & UINT64_C(0x0000ffffc0000000)) | (va & UINT64_C(0x3fffffff));
    else if (lvl == 2u)
        *pa_out = (leaf & UINT64_C(0x0000ffffffe00000)) | (va & UINT64_C(0x1fffff));
    else
        *pa_out = (leaf & PA_MASK) | (va & UINT64_C(0xfff));
    return 0;
}

int32_t rtos_mmu_ctx_map(FxNativeMmuContext *view, uint64_t va, uint64_t len, uint64_t pa, uint32_t mode, uint32_t dev) {
    if (!view || !len || ((va | len | pa) & 0xfffULL)) return -22;
    rtos_spin_lock(&g_pt_lock);
    int32_t rc = 0;
    for (uint64_t off = 0u; off < len; off += 4096ULL) {
        uint64_t *pte = NULL;
        rc = ensure_l3_pte_locked(view, va + off, 1, &pte);
        if (rc) break;
        if ((*pte & 3u) != 0u) {
            rc = -17;
            break;
        }
        *pte = make_pte(pa + off, dev ? 1u : 0u, !(mode & 1u), (mode & 2u) != 0u, 1);
        clean_dcache_line((uintptr_t)pte);
    }
    __asm__ volatile("dsb ishst" ::: "memory");
    rtos_spin_unlock(&g_pt_lock);
    return rc;
}

int32_t rtos_mmu_ctx_unmap(FxNativeMmuContext *view, uint64_t va, uint64_t len, uint32_t flush) {
    if (!view || !len || ((va | len) & 0xfffULL)) return -22;
    rtos_spin_lock(&g_pt_lock);
    int32_t rc = 0;
    for (uint64_t off = 0u; off < len; off += 4096ULL) {
        uint64_t *pte = NULL;
        int er = ensure_l3_pte_locked(view, va + off, 0, &pte);
        if (er == -26) continue;
        if (er) { rc = er; break; }
        *pte = 0u;
        clean_dcache_line((uintptr_t)pte);
    }
    __asm__ volatile("dsb ishst" ::: "memory");
    if (flush)
        __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory");
    rtos_spin_unlock(&g_pt_lock);
    return rc;
}

int32_t rtos_mmu_ctx_protect(FxNativeMmuContext *view, uint64_t va, uint64_t len, uint32_t mode) {
    if (!view || !len || ((va | len) & 0xfffULL)) return -22;
    rtos_spin_lock(&g_pt_lock);
    int32_t rc = 0;
    for (uint64_t off = 0u; off < len; off += 4096ULL) {
        uint64_t *pte = NULL;
        rc = ensure_l3_pte_locked(view, va + off, 0, &pte);
        if (rc) break;
        if ((*pte & 3u) != 3u) { rc = -26; break; }
        uint64_t cur_pa = *pte & PA_MASK;
        uint32_t mair_idx = (uint32_t)((*pte >> 2u) & 7u);
        uint64_t wanted = make_pte(cur_pa, mair_idx, !(mode & 1u), (mode & 2u) != 0u, 1);
        if (*pte != wanted) {
            *pte = 0u;
            clean_dcache_line((uintptr_t)pte);
            __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory");
            *pte = wanted;
            clean_dcache_line((uintptr_t)pte);
        }
    }
    __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory");
    rtos_spin_unlock(&g_pt_lock);
    return rc;
}
