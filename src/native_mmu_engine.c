#include "fenestra_native_mmu.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_memory.h"
#include "native_translation_impl.h"

#if defined(__aarch64__)
static inline void mmu_dsb_sy(void) { __asm__ volatile("dsb sy" ::: "memory"); }
static inline void mmu_dsb_ish(void) { __asm__ volatile("dsb ish" ::: "memory"); }
static inline void mmu_tlbi_all(void) { __asm__ volatile("dsb sy; tlbi vmalle1is; dsb sy; isb" ::: "memory"); }
static inline void mmu_ic_all(void) { __asm__ volatile("ic ialluis; dsb ish; isb" ::: "memory"); }
static inline uint64_t mmu_ctr(void) { uint64_t c; __asm__ volatile("mrs %0, ctr_el0" : "=r"(c)); return c; }
static inline void mmu_dc_cvac(uintptr_t at) { __asm__ volatile("dc cvac, %0" :: "r"(at) : "memory"); }
static inline uint64_t mmu_read_tcr(void) { uint64_t v; __asm__ volatile("mrs %0, tcr_el1" : "=r"(v)); return v; }
static inline uint64_t mmu_read_mmfr0(void) { uint64_t v; __asm__ volatile("mrs %0, id_aa64mmfr0_el1" : "=r"(v)); return v; }
static inline uint64_t mmu_read_mair(void) { uint64_t v; __asm__ volatile("mrs %0, mair_el1" : "=r"(v)); return v; }
#else
static inline void mmu_dsb_sy(void) {}
static inline void mmu_dsb_ish(void) {}
static inline void mmu_tlbi_all(void) {}
static inline void mmu_ic_all(void) {}
static inline uint64_t mmu_ctr(void) { return 0x40000u; }
static inline void mmu_dc_cvac(uintptr_t at) { (void)at; }
static inline uint64_t mmu_read_tcr(void) { return UINT64_C(0x200803519); }
static inline uint64_t mmu_read_mmfr0(void) { return UINT64_C(2); }
static inline uint64_t mmu_read_mair(void) { return UINT64_C(0xff); }
#endif

static void mmu_clean_range(uintptr_t addr, uint32_t bytes) {
    if (!bytes) return;
    uint64_t ctr = mmu_ctr();
    uintptr_t line = (uintptr_t)4u << ((ctr >> 16u) & 15u);
    uintptr_t start = addr & ~(line - 1u);
    uintptr_t end = addr + bytes;
    for (uintptr_t at = start; at < end; at += line)
        mmu_dc_cvac(at);
    mmu_dsb_ish();
}

static void mmu_flush_tlb(void (*invalidate)(void)) {
    if (invalidate) invalidate();
    else mmu_tlbi_all();
}

FxResult fx_native_mmu_geometry_from_regs(uint64_t tcr, uint64_t mmfr0, uint64_t mair,
                                          FxNativeMmuGeometry *out) {
    if (!out) return FX_ARGUMENT;
    memset(out, 0, sizeof(*out));
    uint32_t t0sz = (uint32_t)(tcr & 63u);
    /* Require 4 KiB granule (TG0 == 0), TTBR0 walk enabled (EPD0 == 0),
     * and 3/4-level range supported by our table walker (T0SZ in 16..33). */
    if (t0sz < 16u || t0sz > 33u || ((tcr >> 14u) & 3u) != 0u || (tcr & (UINT64_C(1) << 7u)))
        return FX_CAPABILITY;
    uint32_t va_bits = 64u - t0sz;
    static const uint32_t pa_table[7] = {32u, 36u, 40u, 42u, 44u, 48u, 48u};
    uint32_t parange = (uint32_t)(mmfr0 & 15u);
    uint32_t pa_bits = parange < 7u ? pa_table[parange] : 48u;
    uint32_t wbwa = 8u;
    for (uint32_t i = 0u; i < 8u; ++i) {
        if (((mair >> (i * 8u)) & 0xffu) == 0xffu) {
            wbwa = i;
            break;
        }
    }
    if (wbwa >= 8u) return FX_CAPABILITY;
    out->t0sz = t0sz;
    out->va_bits = va_bits;
    out->pa_bits = pa_bits;
    out->start_level = va_bits > 39u ? 0u : 1u;
    out->wbwa_mair_idx = wbwa;
    out->va_limit = va_bits >= 64u ? UINT64_MAX : (UINT64_C(1) << va_bits);
    out->pa_limit = pa_bits >= 64u ? UINT64_MAX : (UINT64_C(1) << pa_bits);
    return FX_OK;
}

FxResult fx_native_mmu_geometry(FxNativeMmuGeometry *out) {
    return fx_native_mmu_geometry_from_regs(mmu_read_tcr(), mmu_read_mmfr0(), mmu_read_mair(), out);
}

void fx_native_l3_pool_init(FxNativeL3Pool *pool, uint32_t max_tables) {
    if (!pool) return;
    atomic_store_explicit(&pool->chunks, NULL, memory_order_relaxed);
    atomic_store_explicit(&pool->counts, 0u, memory_order_relaxed);
    atomic_store_explicit(&pool->max_tables, max_tables ? max_tables : FX_MMU_L3_DEFAULT_MAX_TABLES, memory_order_release);
    atomic_store_explicit(&pool->lock, 0u, memory_order_release);
}

uint32_t fx_native_l3_pool_available(const FxNativeL3Pool *pool) {
    if (!pool) return 0u;
    uint32_t max_t = atomic_load_explicit(&pool->max_tables, memory_order_acquire);
    if (!max_t) max_t = FX_MMU_L3_DEFAULT_MAX_TABLES;
    uint64_t counts = atomic_load_explicit(&pool->counts, memory_order_acquire);
    uint32_t total = (uint32_t)(counts >> 32u);
    uint32_t free_t = (uint32_t)(counts & UINT32_MAX);
    uint32_t growth = total < max_t ? (max_t - total) : 0u;
    return free_t + growth;
}

static void l3_pool_lock(FxNativeL3Pool *pool) {
    while (atomic_exchange_explicit(&pool->lock, 1u, memory_order_acquire)) {
#if defined(__aarch64__)
        __asm__ volatile("yield" ::: "memory");
#endif
    }
}
static void l3_pool_unlock(FxNativeL3Pool *pool) {
    atomic_store_explicit(&pool->lock, 0u, memory_order_release);
}

FxResult fx_native_l3_pool_ensure(FxNativeL3Pool *pool, uint32_t need_free,
                                  void *(*alloc_fn)(uint32_t, uint32_t),
                                  void (*free_fn)(void *),
                                  FxResult (*va_to_pa)(void *, uintptr_t, uint64_t *),
                                  void *ctx) {
    if (!pool || !alloc_fn || !free_fn || !va_to_pa) return FX_ARGUMENT;
    l3_pool_lock(pool);
    uint32_t max_t = atomic_load_explicit(&pool->max_tables, memory_order_relaxed);
    if (!max_t) {
        max_t = FX_MMU_L3_DEFAULT_MAX_TABLES;
        atomic_store_explicit(&pool->max_tables, max_t, memory_order_relaxed);
    }
    if (need_free > max_t) { l3_pool_unlock(pool); return FX_BUDGET; }
    while (fx_native_l3_pool_free(pool) < need_free) {
        uint32_t total_t = fx_native_l3_pool_total(pool);
        if (total_t >= max_t) { l3_pool_unlock(pool); return FX_BUDGET; }
        uint32_t take = max_t - total_t;
        if (take > FX_MMU_L3_CHUNK_TABLES) take = FX_MMU_L3_CHUNK_TABLES;
        l3_pool_unlock(pool);
        uint32_t raw_bytes = take * FX_MMU_PAGE_BYTES + (FX_MMU_PAGE_BYTES - 1u);
        FxNativeL3Chunk *chunk = alloc_fn((uint32_t)sizeof(*chunk), 0u);
        if (!chunk) return FX_BUDGET;
        memset(chunk, 0, sizeof(*chunk));
        void *raw = alloc_fn(raw_bytes, 0u);
        if (!raw) {
            free_fn(chunk);
            return FX_BUDGET;
        }
        uintptr_t aligned = ((uintptr_t)raw + (FX_MMU_PAGE_BYTES - 1u)) & ~(uintptr_t)(FX_MMU_PAGE_BYTES - 1u);
        memset((void *)aligned, 0, (size_t)take * FX_MMU_PAGE_BYTES);
        FxResult tr = FX_OK;
        for (uint32_t i = 0u; i < take; ++i) {
            uintptr_t page_va = aligned + (uintptr_t)i * FX_MMU_PAGE_BYTES;
            uint64_t page_pa = 0u;
            tr = va_to_pa(ctx, page_va, &page_pa);
            if (tr != FX_OK || (page_pa & (FX_MMU_PAGE_BYTES - 1u))) {
                tr = (tr == FX_OK) ? FX_INTEGRITY : tr;
                break;
            }
            mmu_clean_range(page_va, FX_MMU_PAGE_BYTES);
            chunk->entries[i].va = (uint64_t)page_va;
            chunk->entries[i].pa = page_pa;
            chunk->entries[i].in_use = 0u;
        }
        if (tr != FX_OK) {
            free_fn(raw);
            free_fn(chunk);
            return tr;
        }
        chunk->raw_alloc = raw;
        chunk->count = take;
        chunk->alloc_bytes = raw_bytes;
        l3_pool_lock(pool);
        uint64_t cur_counts = atomic_load_explicit(&pool->counts, memory_order_acquire);
        uint32_t cur_total_t = (uint32_t)(cur_counts >> 32u);
        uint32_t free_t = (uint32_t)(cur_counts & UINT32_MAX);
        if (free_t >= need_free || cur_total_t >= max_t || take > max_t - cur_total_t) {
            l3_pool_unlock(pool);
            free_fn(raw);
            free_fn(chunk);
            l3_pool_lock(pool);
            continue;
        }
        chunk->next = atomic_load_explicit(&pool->chunks, memory_order_relaxed);
        mmu_dsb_ish();
        atomic_store_explicit(&pool->chunks, chunk, memory_order_release);
        /* Publish total_tables and free_tables together in one 64-bit atomic RMW (H-06). */
        atomic_fetch_add_explicit(&pool->counts, ((uint64_t)take << 32u) | (uint64_t)take, memory_order_acq_rel);
    }
    l3_pool_unlock(pool);
    return FX_OK;
}

FxResult fx_native_l3_pool_take_locked(FxNativeL3Pool *pool, uint64_t *va_out, uint64_t *pa_out) {
    if (!pool || !va_out || !pa_out) return FX_ARGUMENT;
    *va_out = 0u;
    *pa_out = 0u;
    if (!fx_native_l3_pool_free(pool)) return FX_BUDGET;
    for (FxNativeL3Chunk *c = atomic_load_explicit(&pool->chunks, memory_order_acquire); c; c = c->next) {
        for (uint32_t i = 0u; i < c->count; ++i) {
            if (!c->entries[i].in_use) {
                uint64_t cur = atomic_load_explicit(&pool->counts, memory_order_acquire);
                while ((uint32_t)(cur & UINT32_MAX) > 0u) {
                    if (atomic_compare_exchange_weak_explicit(&pool->counts, &cur, cur - 1u,
                            memory_order_acq_rel, memory_order_acquire)) {
                        c->entries[i].in_use = 1u;
                        *va_out = c->entries[i].va;
                        *pa_out = c->entries[i].pa;
                        return FX_OK;
                    }
                }
                return FX_BUDGET;
            }
        }
    }
    return FX_BUDGET;
}

uint64_t fx_native_l3_pool_find_va(const FxNativeL3Pool *pool, uint64_t pa) {
    if (!pool || (pa & (FX_MMU_PAGE_BYTES - 1u))) return 0u;
    for (const FxNativeL3Chunk *c = atomic_load_explicit(&pool->chunks, memory_order_acquire); c; c = c->next) {
        for (uint32_t i = 0u; i < c->count; ++i) {
            if (c->entries[i].pa == pa) return c->entries[i].va;
        }
    }
    return 0u;
}

FxResult fx_native_mmu_collect_roots_locked(const FxNativeMmuContext *src,
                                            uint64_t out[FX_NOR_CPU_MAX_ROOTS],
                                            uint32_t *count) {
    if (!src || !out || !count) return FX_ARGUMENT;
    *count = 0u;
    uint64_t root0 = (uint64_t)src->root;
    if (!root0 || (root0 & (FX_MMU_PAGE_BYTES - 1u))) return FX_STATE;
    out[0] = root0;
    uint32_t n = 1u;
    if (src->private_roots) {
        for (uint32_t i = 0u; i < 3u; ++i) {
            uint64_t r = (uint64_t)src->roots[i];
            if (!r || (r & (FX_MMU_PAGE_BYTES - 1u))) return FX_STATE;
            int seen = 0;
            for (uint32_t j = 0u; j < n; ++j)
                if (out[j] == r) { seen = 1; break; }
            if (!seen) {
                if (n >= FX_NOR_CPU_MAX_ROOTS) return FX_BOUNDS;
                out[n++] = r;
            }
        }
    }
    *count = n;
    return FX_OK;
}

static uint64_t *resolve_table_va(const FxNativeMmuContext *mmu, const FxNativeL3Pool *pool,
                                  uint64_t table_pa, uint64_t (*pa_to_va)(void *, uint64_t), void *pa_ctx) {
    if (table_pa & (FX_MMU_PAGE_BYTES - 1u)) return NULL;
    if (mmu) {
        if (mmu->physical_root && table_pa == mmu->physical_root && mmu->root && !(mmu->root & 4095u))
            return (uint64_t *)(uintptr_t)mmu->root;
        if (mmu->pool && mmu->physical_pool && table_pa >= mmu->physical_pool) {
            uint64_t span = (uint64_t)(mmu->pages ? mmu->pages : 160u) * FX_MMU_PAGE_BYTES;
            if (table_pa - mmu->physical_pool < span)
                return (uint64_t *)(uintptr_t)(mmu->pool + (table_pa - mmu->physical_pool));
        }
    }
    uint64_t from_pool = fx_native_l3_pool_find_va(pool, table_pa);
    if (from_pool) return (uint64_t *)(uintptr_t)from_pool;
    if (pa_to_va) {
        uint64_t v = pa_to_va(pa_ctx, table_pa);
        if (v && !(v & 4095u)) return (uint64_t *)(uintptr_t)v;
    }
#if defined(__aarch64__)
    {
        uint64_t par = fx_translation_probe((uintptr_t)table_pa, FX_TRANSLATE_EL1_READ);
        if (!(par & 1u) && (par & FX_MMU_PA_MASK) == table_pa)
            return (uint64_t *)(uintptr_t)table_pa;
    }
#endif
    return NULL;
}

FxResult fx_native_mmu_walk_locked(const FxNativeMmuContext *mmu,
                                   const FxNativeL3Pool *pool,
                                   const FxNativeMmuGeometry *geo,
                                   uint64_t root_va,
                                   uint64_t va,
                                   uint64_t (*pa_to_va)(void *, uint64_t),
                                   void *pa_ctx,
                                   uint64_t **pte_ptr_out,
                                   uint64_t *pa_out,
                                   uint32_t *level_out) {
    if (!geo || !root_va || (root_va & 4095u) || va >= geo->va_limit) return FX_ARGUMENT;
    if (pte_ptr_out) *pte_ptr_out = NULL;
    if (pa_out) *pa_out = 0u;
    if (level_out) *level_out = 0u;

    uint64_t *table = (uint64_t *)(uintptr_t)root_va;
    for (uint32_t level = geo->start_level; level <= 3u; ++level) {
        uint32_t shift = 39u - level * 9u;
        uint32_t idx = (uint32_t)((va >> shift) & 511u);
        uint64_t *entry_ptr = table + idx;
        uint64_t entry = *entry_ptr;
        uint32_t kind = (uint32_t)(entry & 3u);
        if (kind == 0u || kind == 2u) return FX_EMPTY;
        if (level == 3u) {
            if (kind != 3u) return FX_EMPTY;
            if (pte_ptr_out) *pte_ptr_out = entry_ptr;
            if (pa_out) *pa_out = (entry & FX_MMU_PA_MASK) | (va & 4095u);
            if (level_out) *level_out = 3u;
            return FX_OK;
        }
        if (kind == 1u) {
            if (level == 0u) return FX_INTEGRITY; /* L0 blocks are architecturally invalid for 4 KiB granule. */
            uint64_t block_size = UINT64_C(1) << shift;
            uint64_t block_mask = ~(block_size - 1u) & FX_MMU_PA_MASK;
            if (pte_ptr_out) *pte_ptr_out = entry_ptr;
            if (pa_out) *pa_out = (entry & block_mask) | (va & (block_size - 1u));
            if (level_out) *level_out = level;
            return FX_OK;
        }
        /* Valid table descriptor (kind == 3) at level 0/1/2. */
        table = resolve_table_va(mmu, pool, entry & FX_MMU_PA_MASK, pa_to_va, pa_ctx);
        if (!table) return FX_CAPABILITY;
    }
    return FX_STATE;
}

void fx_native_mmu_write_pte_locked(uint64_t *pte_ptr, uint64_t value) {
    if (!pte_ptr) return;
    *(volatile uint64_t *)pte_ptr = value;
    mmu_clean_range((uintptr_t)pte_ptr, (uint32_t)sizeof(*pte_ptr));
}

FxResult fx_native_mmu_ensure_l3_locked(const FxNativeMmuContext *mmu,
                                        FxNativeL3Pool *pool,
                                        const FxNativeMmuGeometry *geo,
                                        uint64_t root_va,
                                        uint64_t va,
                                        int create_missing,
                                        uint64_t (*pa_to_va)(void *, uint64_t),
                                        void *pa_ctx,
                                        void (*invalidate)(void),
                                        uint64_t **pte_ptr_out) {
    if (!pool || !geo || !root_va || (root_va & 4095u) || va >= geo->va_limit || !pte_ptr_out)
        return FX_ARGUMENT;
    *pte_ptr_out = NULL;
    uint64_t *table = (uint64_t *)(uintptr_t)root_va;

    for (uint32_t level = geo->start_level; level < 3u; ++level) {
        uint32_t shift = 39u - level * 9u;
        uint32_t idx = (uint32_t)((va >> shift) & 511u);
        uint64_t *entry_ptr = table + idx;
        uint64_t entry = *entry_ptr;
        uint32_t kind = (uint32_t)(entry & 3u);

        if (kind == 3u) {
            table = resolve_table_va(mmu, pool, entry & FX_MMU_PA_MASK, pa_to_va, pa_ctx);
            if (!table) return FX_CAPABILITY;
            continue;
        }
        if (kind == 0u || kind == 2u) {
            if (!create_missing) return FX_EMPTY;
            uint64_t child_va = 0u, child_pa = 0u;
            FxResult tr = fx_native_l3_pool_take_locked(pool, &child_va, &child_pa);
            if (tr != FX_OK) return tr;
            memset((void *)(uintptr_t)child_va, 0, FX_MMU_PAGE_BYTES);
            mmu_clean_range((uintptr_t)child_va, FX_MMU_PAGE_BYTES);
            fx_native_mmu_write_pte_locked(entry_ptr, (child_pa & FX_MMU_PA_MASK) | 3u);
            mmu_dsb_sy();
            table = (uint64_t *)(uintptr_t)child_va;
            continue;
        }
        /* kind == 1u: 1 GiB (level 1) or 2 MiB (level 2) block -> BBM split via L3 pool. */
        if (level == 0u) return FX_INTEGRITY;
        uint64_t child_va = 0u, child_pa = 0u;
        FxResult tr = fx_native_l3_pool_take_locked(pool, &child_va, &child_pa);
        if (tr != FX_OK) return tr;

        uint64_t block_size = UINT64_C(1) << shift;
        uint64_t child_step = UINT64_C(1) << (shift - 9u);
        uint64_t block_base_pa = entry & ~(block_size - 1u) & FX_MMU_PA_MASK;
        /* Clear ARMv8 Contiguous hint (bit 52) so individual 4 KiB L3 PTEs can be remapped safely. */
        uint64_t attrs = entry & ~(FX_MMU_PA_MASK | UINT64_C(3) | (UINT64_C(1) << 52u));
        uint64_t child_type = (level == 2u) ? UINT64_C(3) : UINT64_C(1);

        uint64_t *child_tbl = (uint64_t *)(uintptr_t)child_va;
        for (uint32_t i = 0u; i < 512u; ++i)
            child_tbl[i] = attrs | (block_base_pa + (uint64_t)i * child_step) | child_type;
        mmu_clean_range((uintptr_t)child_tbl, FX_MMU_PAGE_BYTES);

        /* ARMv8 Break-Before-Make: clear old block -> TLBI -> publish table descriptor -> TLBI. */
        fx_native_mmu_write_pte_locked(entry_ptr, 0u);
        mmu_flush_tlb(invalidate);
        fx_native_mmu_write_pte_locked(entry_ptr, (child_pa & FX_MMU_PA_MASK) | 3u);
        mmu_dsb_sy();
        mmu_flush_tlb(invalidate);

        table = child_tbl;
    }

    uint32_t l3_idx = (uint32_t)((va >> 12u) & 511u);
    *pte_ptr_out = table + l3_idx;
    return FX_OK;
}

FxResult fx_native_mmu_patch_ddr_in_place(const FxNativeMmuContext *mmu,
                                          FxNativeL3Pool *pool,
                                          const FxNativeMmuGeometry *geo,
                                          uint64_t target_va,
                                          uint64_t target_pa,
                                          const void *src_bytes,
                                          uint32_t len,
                                          uint64_t (*pa_to_va)(void *, uint64_t),
                                          void *pa_ctx,
                                          void (*invalidate)(void)) {
    if (!src_bytes || !len) return FX_ARGUMENT;
    uint32_t page_off = (uint32_t)(target_va & (FX_MMU_PAGE_BYTES - 1u));
    if (len > FX_MMU_PAGE_BYTES - page_off) return FX_BOUNDS;
    if ((target_pa & (FX_MMU_PAGE_BYTES - 1u)) != page_off) return FX_INTEGRITY;

    uint64_t page_pa = target_pa & ~(uint64_t)(FX_MMU_PAGE_BYTES - 1u);
    uint8_t *write_ptr = NULL;

    /* Fast path 1: host/test PA->VA callback or direct writable identity mapping (EXPEED 7 DDR). */
    if (pa_to_va) {
        uint64_t mapped = pa_to_va(pa_ctx, page_pa);
        if (mapped && !(mapped & 4095u))
            write_ptr = (uint8_t *)(uintptr_t)mapped + page_off;
    }
#if defined(__aarch64__)
    if (!write_ptr) {
        /* Fast path 0: target_va itself is already RW (e.g. live .data in DDR). */
        uint64_t par_va = fx_translation_probe((uintptr_t)target_va, FX_TRANSLATE_EL1_WRITE);
        if (!(par_va & 1u) && (par_va & FX_MMU_PA_MASK) == page_pa)
            write_ptr = (uint8_t *)(uintptr_t)target_va;
    }
    if (!write_ptr) {
        /* Fast path 1: physical DDR address is identity-mapped RW (EXPEED 7 DDR). */
        uint64_t par = fx_translation_probe((uintptr_t)target_pa, FX_TRANSLATE_EL1_WRITE);
        if (!(par & 1u) && (par & FX_MMU_PA_MASK) == page_pa)
            write_ptr = (uint8_t *)(uintptr_t)target_pa;
    }
#endif
    if (write_ptr) {
        const uint8_t *src = (const uint8_t *)src_bytes;
        volatile uint8_t *dst = (volatile uint8_t *)write_ptr;
        for (uint32_t i = 0u; i < len; ++i) dst[i] = src[i];
        mmu_clean_range((uintptr_t)write_ptr, len);
        mmu_clean_range((uintptr_t)target_va, len);
        mmu_dsb_sy();
        mmu_ic_all();
        return FX_OK;
    }

    /* Fallback path 2: temporarily map one unmapped RW/XN scratch VA through FxNativeL3Pool. */
    if (!mmu || !pool || !geo || !mmu->root || (mmu->root & 4095u)) return FX_CAPABILITY;
    uint64_t active_root = (uint64_t)mmu->root;
#if defined(__aarch64__)
    if (mmu->private_roots) {
        uint64_t live_ttbr0 = 0u;
        __asm__ volatile("mrs %0, ttbr0_el1" : "=r"(live_ttbr0));
        if (!live_ttbr0 || (live_ttbr0 & 4094u)) return FX_STATE;
        uint64_t live_pa = live_ttbr0 & FX_MMU_PA_MASK;
        if (!live_pa) return FX_STATE;
        uint64_t *live_va = resolve_table_va(mmu, pool, live_pa, pa_to_va, pa_ctx);
        if (!live_va) return FX_STATE;
        active_root = (uint64_t)(uintptr_t)live_va;
    }
#endif
    static const uint64_t candidates[] = {
        UINT64_C(0x70000000), UINT64_C(0x70010000), UINT64_C(0x70100000),
        UINT64_C(0x74000000), UINT64_C(0x78000000), UINT64_C(0x7c000000),
    };
    uint64_t scratch_va = 0u;
    for (uint32_t i = 0u; i < (uint32_t)(sizeof(candidates) / sizeof(candidates[0])); ++i) {
        if (candidates[i] >= geo->va_limit) continue;
        FxResult qr = fx_native_mmu_walk_locked(mmu, pool, geo, active_root,
                                                candidates[i], pa_to_va, pa_ctx, NULL, NULL, NULL);
        if (qr == FX_EMPTY) {
            scratch_va = candidates[i];
            break;
        }
    }
    if (!scratch_va) return FX_BUSY;

    uint64_t *pte = NULL;
    FxResult er = fx_native_mmu_ensure_l3_locked(mmu, pool, geo, active_root, scratch_va,
                                                 1, pa_to_va, pa_ctx, invalidate, &pte);
    if (er != FX_OK) return er;

    uint64_t rw_pte = (page_pa & FX_MMU_PA_MASK) |
                      ((uint64_t)geo->wbwa_mair_idx << 2u) |
                      (UINT64_C(3) << 8u) |  /* Inner Shareable */
                      (UINT64_C(1) << 10u) | /* Access Flag */
                      (UINT64_C(3) << 53u) | /* UXN | PXN */
                      UINT64_C(3);
    fx_native_mmu_write_pte_locked(pte, rw_pte);
    mmu_dsb_sy();
    mmu_flush_tlb(invalidate);

    const uint8_t *src = (const uint8_t *)src_bytes;
    volatile uint8_t *dst = (volatile uint8_t *)(uintptr_t)(scratch_va + page_off);
    for (uint32_t i = 0u; i < len; ++i) dst[i] = src[i];
    mmu_clean_range((uintptr_t)(scratch_va + page_off), len);
    mmu_clean_range((uintptr_t)target_va, len);
    mmu_dsb_sy();

    fx_native_mmu_write_pte_locked(pte, 0u);
    mmu_dsb_sy();
    mmu_flush_tlb(invalidate);
    mmu_ic_all();
    return FX_OK;
}

int32_t fx_native_mmu_protect_all_roots(FxNativeMmuContext *src,
                                        int32_t (*spin_try)(void *),
                                        int32_t (*spin_unlock)(void *),
                                        int32_t (*ctx_protect)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t),
                                        uint64_t va,
                                        uint64_t bytes,
                                        uint32_t attr) {
    if (!src || !ctx_protect) return -1;
    FxNativeMmuContext view = *src;
    uint64_t tok = 0u;
    if (spin_try && spin_unlock) {
        tok = fx_native_mmu_lock_enter(spin_try, src, &view);
        if (tok >> 63) return (int32_t)(int64_t)tok;
    }
    view = *src;
    uint8_t before_alloc[sizeof(src->allocated)];
    memcpy(before_alloc, view.allocated, sizeof(before_alloc));
    /* Collect all active roots INSIDE the unified MMU lock (SL-23). */
    uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
    uint32_t count = 0u;
    FxResult cr = fx_native_mmu_collect_roots_locked(src, roots, &count);
    int32_t status = (cr == FX_OK) ? 0 : -1;
    uint32_t wanted = attr & UINT32_C(0x9fffffff);
    if (wanted & 0x20u) {
        if (wanted & 4u) wanted &= ~0x20u;
        else if (wanted & 8u) wanted &= ~8u;
    }
    for (uint32_t i = 0u; i < count && !status; ++i) {
        view.root = (uintptr_t)roots[i];
        view.private_roots = 0u;
        view.pages = fx_native_mmu_view_pages(src);
        status = ctx_protect(&view, va, bytes, wanted, 0u, -1);
    }
    if (tok && spin_unlock) {
        int64_t ur = fx_native_mmu_lock_leave(tok, spin_unlock, src, &view);
        if (!status && ur) status = (int32_t)ur;
    } else if (!tok) {
        for (uint32_t w = 0u; w < (uint32_t)(sizeof(src->allocated) / sizeof(src->allocated[0])); ++w) {
            uint8_t added = (uint8_t)(view.allocated[w] & ~before_alloc[w]);
            if (added)
                __atomic_fetch_or(&src->allocated[w], added, __ATOMIC_RELEASE);
        }
    }
    return status;
}

int32_t fx_native_mmu_query_attr_locked(FxNativeMmuContext *src,
                                        int32_t (*spin_try)(void *),
                                        int32_t (*spin_unlock)(void *),
                                        int32_t (*ctx_attributes)(void *, uint64_t, uint32_t *, int32_t),
                                        uint64_t va,
                                        uint32_t *attr_out) {
    if (!src || !ctx_attributes || !attr_out) return -1;
    FxNativeMmuContext view = *src;
    uint64_t tok = 0u;
    if (spin_try && spin_unlock) {
        tok = fx_native_mmu_lock_enter(spin_try, src, &view);
        if (tok >> 63) return (int32_t)(int64_t)tok;
    }
    view = *src;
    uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
    uint32_t count = 0u;
    FxResult cr = fx_native_mmu_collect_roots_locked(src, roots, &count);
    int32_t status = (cr == FX_OK) ? 0 : -1;
    if (!status) {
        view.root = (uintptr_t)roots[0];
        view.private_roots = 0u;
        view.pages = fx_native_mmu_view_pages(src);
        status = ctx_attributes(&view, va, attr_out, -1);
    }
    if (tok && spin_unlock) {
        int64_t ur = fx_native_mmu_lock_leave(tok, spin_unlock, src, &view);
        if (!status && ur) status = (int32_t)ur;
    }
    return status;
}
