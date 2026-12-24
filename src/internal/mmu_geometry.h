#ifndef FENESTRA_INTERNAL_MMU_GEOMETRY_H
#define FENESTRA_INTERNAL_MMU_GEOMETRY_H
#include "fenestra.h"

/* Pure Layer-2 ARMv8-A 4 KiB translation-table geometry, descriptor math,
 * block-split expansion, and root-deduplication helpers (A6b). Zero inline
 * assembly and zero native/port header dependencies. */
#define FXI_MMU_PAGE_BYTES  4096u
#define FXI_MMU_PA_MASK     UINT64_C(0x0000fffffffff000)
#define FXI_MMU_MAX_ROOTS   4u

typedef struct {
    uint32_t t0sz;
    uint32_t va_bits;
    uint32_t pa_bits;
    uint32_t start_level;
    uint32_t wbwa_mair_idx;
    uint64_t va_limit;
    uint64_t pa_limit;
} FxiMmuGeometry;

FxResult fxi_mmu_decode_geometry(uint64_t tcr, uint64_t mmfr0, uint64_t mair,
                                 FxiMmuGeometry *out);
FxResult fxi_mmu_dedup_roots(uint64_t root0, int private_roots,
                             const uint64_t priv[3],
                             uint64_t out[FXI_MMU_MAX_ROOTS],
                             uint32_t *count_out);
FxResult fxi_mmu_decode_leaf_pa(uint64_t entry, uint32_t level, uint64_t va,
                                uint64_t *pa_out);
FxResult fxi_mmu_block_split_entries(uint64_t block_entry, uint32_t level,
                                     uint64_t out_entries[512]);
uint64_t fxi_mmu_make_rw_scratch_pte(uint64_t page_pa, uint32_t wbwa_mair_idx);
uint32_t fxi_mmu_normalize_protect_attr(uint32_t attr);

#endif
