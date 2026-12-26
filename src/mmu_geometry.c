#include "internal/mmu_geometry.h"
#include "fenestra_memory.h"

FxResult fxi_mmu_decode_geometry(uint64_t tcr, uint64_t mmfr0, uint64_t mair,
                                 FxiMmuGeometry *out) {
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

FxResult fxi_mmu_dedup_roots(uint64_t root0, int private_roots,
                             const uint64_t priv[3],
                             uint64_t out[FXI_MMU_MAX_ROOTS],
                             uint32_t *count_out) {
    if (!out || !count_out) return FX_ARGUMENT;
    *count_out = 0u;
    if (!root0 || (root0 & (FXI_MMU_PAGE_BYTES - 1u))) return FX_STATE;
    out[0] = root0;
    uint32_t n = 1u;
    if (private_roots) {
        if (!priv) return FX_ARGUMENT;
        for (uint32_t i = 0u; i < 3u; ++i) {
            uint64_t r = priv[i];
            if (!r || (r & (FXI_MMU_PAGE_BYTES - 1u))) return FX_STATE;
            int seen = 0;
            for (uint32_t j = 0u; j < n; ++j)
                if (out[j] == r) { seen = 1; break; }
            if (!seen) {
                if (n >= FXI_MMU_MAX_ROOTS) return FX_BOUNDS;
                out[n++] = r;
            }
        }
    }
    *count_out = n;
    return FX_OK;
}

FxResult fxi_mmu_decode_leaf_pa(uint64_t entry, uint32_t level, uint64_t va,
                                uint64_t *pa_out) {
    if (level > 3u) return FX_ARGUMENT;
    uint32_t kind = (uint32_t)(entry & 3u);
    if (kind == 0u || kind == 2u) return FX_EMPTY;
    if (level == 3u) {
        if (kind != 3u) return FX_EMPTY;
        if (pa_out) *pa_out = (entry & FXI_MMU_PA_MASK) | (va & 4095u);
        return FX_OK;
    }
    if (kind == 1u) {
        if (level == 0u) return FX_INTEGRITY; /* L0 blocks invalid for 4 KiB granule */
        uint32_t shift = 39u - level * 9u;
        uint64_t block_size = UINT64_C(1) << shift;
        uint64_t block_mask = ~(block_size - 1u) & FXI_MMU_PA_MASK;
        if (pa_out) *pa_out = (entry & block_mask) | (va & (block_size - 1u));
        return FX_OK;
    }
    return FX_STATE; /* Caller handles valid table descriptor (kind == 3) */
}

FxResult fxi_mmu_block_split_entries(uint64_t block_entry, uint32_t level,
                                     uint64_t out_entries[512]) {
    if (!out_entries) return FX_ARGUMENT;
    if ((level != 1u && level != 2u) || (block_entry & 3u) != 1u)
        return FX_INTEGRITY;
    uint32_t shift = 39u - level * 9u;
    uint64_t block_size = UINT64_C(1) << shift;
    uint64_t child_step = UINT64_C(1) << (shift - 9u);
    uint64_t block_base_pa = block_entry & ~(block_size - 1u) & FXI_MMU_PA_MASK;
    /* Clear ARMv8 Contiguous hint (bit 52) so individual L3 PTEs can remap safely. */
    uint64_t attrs = block_entry & ~(FXI_MMU_PA_MASK | UINT64_C(3) | (UINT64_C(1) << 52u));
    uint64_t child_type = (level == 2u) ? UINT64_C(3) : UINT64_C(1);
    for (uint32_t i = 0u; i < 512u; ++i)
        out_entries[i] = attrs | (block_base_pa + (uint64_t)i * child_step) | child_type;
    return FX_OK;
}

uint64_t fxi_mmu_make_rw_scratch_pte(uint64_t page_pa, uint32_t wbwa_mair_idx) {
    return (page_pa & FXI_MMU_PA_MASK) |
           ((uint64_t)(wbwa_mair_idx & 7u) << 2u) |
           (UINT64_C(3) << 8u) |  /* Inner Shareable */
           (UINT64_C(1) << 10u) | /* Access Flag */
           (UINT64_C(3) << 53u) | /* UXN | PXN */
           UINT64_C(3);
}

uint32_t fxi_mmu_normalize_protect_attr(uint32_t attr) {
    uint32_t wanted = attr & UINT32_C(0x9fffffff);
    if (wanted & 0x20u) {
        if (wanted & 4u) wanted &= ~0x20u;
        else if (wanted & 8u) wanted &= ~8u;
    }
    return wanted;
}
