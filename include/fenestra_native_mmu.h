#ifndef FENESTRA_NATIVE_MMU_H
#define FENESTRA_NATIVE_MMU_H
#include "fenestra.h"
#include "fenestra_mmu_context.h"
#include "fenestra_nor_cpu.h"
#include <stdatomic.h>

/* Unified AArch64 EL1 MMU page-table engine shared by NOR v2 (SL-06),
 * rtos.mappings (SL-17), resident/hook/op=9 protection (SL-23), and
 * in-place DDR patching.
 *
 * Design invariants:
 * - All multi-root reads (source->private_roots / source->roots[0..2]) happen
 *   ONLY while holding the unified MMU spinlock (fx_native_mmu_lock_enter).
 * - L3 page-table chunks are pre-allocated from DDR heap OUTSIDE spinlocks and
 *   with IRQs enabled (fx_native_l3_pool_ensure), then popped O(1) inside
 *   IRQ-masked transactions/spinlocks without consuming Nikon's 160-page pool.
 * - Break-Before-Make (BBM) is strictly observed on every block-to-table split. */

#define FX_MMU_PAGE_BYTES 4096u
#define FX_MMU_PA_MASK UINT64_C(0x0000fffffffff000)
#define FX_MMU_L3_CHUNK_TABLES 16u
#define FX_MMU_L3_DEFAULT_MAX_TABLES 4096u

typedef struct {
    uint64_t va;
    uint64_t pa;
    uint32_t in_use;
    uint32_t reserved;
} FxNativeL3Entry;

typedef struct FxNativeL3Chunk FxNativeL3Chunk;
struct FxNativeL3Chunk {
    FxNativeL3Chunk *next;
    void *raw_alloc;
    uint32_t count;
    uint32_t alloc_bytes;
    FxNativeL3Entry entries[FX_MMU_L3_CHUNK_TABLES];
};

typedef struct {
    _Atomic(FxNativeL3Chunk *) chunks;
    /* Packed 64-bit counters: bits [63:32] = total_tables, bits [31:0] = free_tables.
     * Eliminates cross-word tear in fx_native_l3_pool_available(). */
    _Atomic uint64_t counts;
    _Atomic uint32_t max_tables;
    _Atomic uint32_t lock;
} FxNativeL3Pool;

static inline uint32_t fx_native_l3_pool_total(const FxNativeL3Pool *pool) {
    return pool ? (uint32_t)(atomic_load_explicit(&pool->counts, memory_order_acquire) >> 32u) : 0u;
}
static inline uint32_t fx_native_l3_pool_free(const FxNativeL3Pool *pool) {
    return pool ? (uint32_t)(atomic_load_explicit(&pool->counts, memory_order_acquire) & UINT32_MAX) : 0u;
}

typedef struct {
    uint32_t t0sz;
    uint32_t va_bits;
    uint32_t pa_bits;
    uint32_t start_level; /* 0 (4-level, va_bits > 39) or 1 (3-level, va_bits <= 39) */
    uint32_t wbwa_mair_idx;
    uint32_t reserved;
    uint64_t va_limit;
    uint64_t pa_limit;
} FxNativeMmuGeometry;

/* Decode live/synthetic TCR_EL1, ID_AA64MMFR0_EL1, MAIR_EL1 into geometry. */
FxResult fx_native_mmu_geometry_from_regs(uint64_t tcr, uint64_t mmfr0, uint64_t mair,
                                          FxNativeMmuGeometry *out);
FxResult fx_native_mmu_geometry(FxNativeMmuGeometry *out);

/* Self-managed DDR heap L3 page-table pool. */
void fx_native_l3_pool_init(FxNativeL3Pool *pool, uint32_t max_tables);
FxResult fx_native_l3_pool_ensure(FxNativeL3Pool *pool, uint32_t need_free,
                                  void *(*alloc_fn)(uint32_t, uint32_t),
                                  void (*free_fn)(void *),
                                  FxResult (*va_to_pa)(void *, uintptr_t, uint64_t *),
                                  void *ctx);
FxResult fx_native_l3_pool_take_locked(FxNativeL3Pool *pool, uint64_t *va_out, uint64_t *pa_out);
uint64_t fx_native_l3_pool_find_va(const FxNativeL3Pool *pool, uint64_t pa);
uint32_t fx_native_l3_pool_available(const FxNativeL3Pool *pool);

/* Unified locked root collection (must be invoked while holding MMU lock). */
FxResult fx_native_mmu_collect_roots_locked(const FxNativeMmuContext *src,
                                            uint64_t out[FX_NOR_CPU_MAX_ROOTS],
                                            uint32_t *count);

/* Direct 3/4-level AArch64 table walk & BBM block split using FxNativeL3Pool. */
FxResult fx_native_mmu_walk_locked(const FxNativeMmuContext *mmu,
                                   const FxNativeL3Pool *pool,
                                   const FxNativeMmuGeometry *geo,
                                   uint64_t root_va,
                                   uint64_t va,
                                   uint64_t (*pa_to_va)(void *, uint64_t),
                                   void *pa_ctx,
                                   uint64_t **pte_ptr_out,
                                   uint64_t *pa_out,
                                   uint32_t *level_out);

FxResult fx_native_mmu_ensure_l3_locked(const FxNativeMmuContext *mmu,
                                        FxNativeL3Pool *pool,
                                        const FxNativeMmuGeometry *geo,
                                        uint64_t root_va,
                                        uint64_t va,
                                        int create_missing,
                                        uint64_t (*pa_to_va)(void *, uint64_t),
                                        void *pa_ctx,
                                        void (*invalidate)(void),
                                        uint64_t **pte_ptr_out);

/* Write one L3 PTE with D-cache clean + DSB ISHST. */
void fx_native_mmu_write_pte_locked(uint64_t *pte_ptr, uint64_t value);

/* Patch bytes directly into a DDR-backed physical page under stop-the-world /
 * MMU lock without splitting 2 MiB blocks or creating shadow pages (SL-06).
 * Uses direct writable PA identity mapping when verified, or a temporary RW
 * scratch alias mapped through FxNativeL3Pool as fallback. */
FxResult fx_native_mmu_patch_ddr_in_place(const FxNativeMmuContext *mmu,
                                          FxNativeL3Pool *pool,
                                          const FxNativeMmuGeometry *geo,
                                          uint64_t target_va,
                                          uint64_t target_pa,
                                          const void *src_bytes,
                                          uint32_t len,
                                          uint64_t (*pa_to_va)(void *, uint64_t),
                                          void *pa_ctx,
                                          void (*invalidate)(void));

/* Locked multi-root page protection helper shared by op=9 / resident / hook
 * paths so private_roots and roots[0..2] are NEVER read outside MMU lock (SL-23). */
int32_t fx_native_mmu_protect_all_roots(FxNativeMmuContext *src,
                                        int32_t (*spin_try)(void *),
                                        int32_t (*spin_unlock)(void *),
                                        int32_t (*ctx_protect)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t),
                                        uint64_t va,
                                        uint64_t bytes,
                                        uint32_t attr);

/* Locked attributes query helper for op=9 (SL-23). */
int32_t fx_native_mmu_query_attr_locked(FxNativeMmuContext *src,
                                        int32_t (*spin_try)(void *),
                                        int32_t (*spin_unlock)(void *),
                                        int32_t (*ctx_attributes)(void *, uint64_t, uint32_t *, int32_t),
                                        uint64_t va,
                                        uint32_t *attr_out);

#endif
