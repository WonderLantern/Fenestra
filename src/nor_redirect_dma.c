#include "internal/nor_redirect_internal.h"

typedef struct {
    const uint8_t *data;
    _Atomic uint64_t *hits;
    uint32_t destination, source, bytes;
} DmaCopyPart;

int fxi_nor_dma_linear_desc(const void *desc) {
    if (!desc) return 0;
    uint32_t d[18];
    memcpy(d, desc, sizeof(d));
    return d[5] == 0u && d[6] == 0u && d[9] == 0u && d[10] == 0u && d[11] == 0u &&
           d[12] == 0u && d[13] == 0u && d[14] == 0u && d[15] == 0u && d[16] == 0u && d[17] == 0u;
}

/* Non-linear DMAC descriptor whose source reads [src, src+bytes) forward contiguously
 * (dst may be decrement/fixed or AXI/endian/swap/wait flags may be set in d[13..17]). */
int fxi_nor_dma_forward_src_desc(const void *desc) {
    if (!desc) return 0;
    uint32_t d[18];
    memcpy(d, desc, sizeof(d));
    return d[9] == 0u && d[10] == 0u && d[11] == 0u && d[12] == 0u;
}

int fxi_nor_dma_xlate_contiguous(const FxNorCopySubmitPort *p, uint32_t channel, uint32_t is_dst,
                                 uint64_t addr, uint32_t len) {
    if (!p->xlate || !len) return 1;
    uint32_t lo = p->xlate(channel, is_dst, addr);
    if (!lo) return 0;
    uint32_t hi = p->xlate(channel, is_dst, addr + (len - 1u));
    return hi >= lo && (hi - lo) == (len - 1u);
}

static int xlate_contiguous(const FxNorCopySubmitPort *p, uint32_t channel, uint32_t is_dst,
                            uint64_t addr, uint32_t len) {
    return fxi_nor_dma_xlate_contiguous(p, channel, is_dst, addr, len);
}

void fxi_nor_dma_adjust_beat_alignment(uint32_t local_desc[18], uint64_t d_addr, uint64_t s_addr, uint32_t len) {
    if (local_desc[3] > 0u) {
        uint64_t align = UINT64_C(1) << (local_desc[3] < 4u ? local_desc[3] : 3u);
        if ((d_addr & (align - 1u)) || (len & (align - 1u))) local_desc[3] = 0u;
    }
    if (local_desc[7] > 0u) {
        uint64_t align = UINT64_C(1) << (local_desc[7] < 4u ? local_desc[7] : 3u);
        if ((s_addr & (align - 1u)) || (len & (align - 1u))) local_desc[7] = 0u;
    }
}

static uint32_t dma_span_lower_bound(const FxNorSpanTable *table, uint64_t src) {
    uint32_t lo = 0u, hi = table->count;
    while (lo < hi) {
        uint32_t mid = lo + (hi - lo) / 2u;
        if (table->entries[mid].va + table->entries[mid].bytes <= src) lo = mid + 1u;
        else hi = mid;
    }
    return lo;
}

static uint32_t copy_submit_materialized(FxNorRedirectRegistry *r, const FxNorCopySubmitPort *p,
    const FxNorSpanTable *table, uint32_t lo_idx,
    uint32_t channel, uint64_t dst, uint64_t src, uint32_t bytes, void *desc,
    FxNorDmaCacheOp dc_civac, FxNorDmaCacheOp dc_cvac) {
    if (!fxi_nor_dma_forward_src_desc(desc) || !p->base.allocate || !p->base.release ||
        !p->base.source || !p->base.destination)
        return 3u;
    if (p->base.destination(&p->base, (uintptr_t)dst, bytes) != FX_OK) return 3u;
    if (bytes > FX_NOR_REDIRECT_BUDGET || bytes > UINT32_MAX - 128u) return 3u;
    uint32_t aligned_bytes = (bytes + 63u) & ~63u;
    uint32_t raw_bytes = aligned_bytes + 64u;
    void *raw = fxi_nor_alloc_budget(r, p->base.allocate, p->base.release, raw_bytes);
    if (!raw) return 3u;
    uint8_t *tmp = (uint8_t *)(((uintptr_t)raw + 63u) & ~(uintptr_t)63u);
    uint64_t tmp_pa = 0u;
    uint32_t actual = 0u, res = 3u;
    if (p->base.source(&p->base, (uintptr_t)tmp, bytes, &tmp_pa, &actual) == FX_OK &&
        actual == bytes && tmp_pa <= UINT64_MAX - bytes &&
        xlate_contiguous(p, channel, 1u, tmp_pa, bytes) &&
        xlate_contiguous(p, channel, 0u, tmp_pa, bytes) &&
        xlate_contiguous(p, channel, 1u, dst, bytes) &&
        xlate_contiguous(p, channel, 0u, src, bytes)) {
        uint32_t lin_desc[18];
        memset(lin_desc, 0, sizeof(lin_desc));
        if (dc_civac) dc_civac((uintptr_t)tmp, aligned_bytes);
        res = p->submit(channel, tmp_pa, src, bytes, lin_desc);
        if (res == 0u) {
            if (dc_civac) dc_civac((uintptr_t)tmp, aligned_bytes);
            uint64_t end = src + bytes;
            for (uint32_t idx = lo_idx; idx < table->count && table->entries[idx].va < end; ++idx) {
                FxNorGlobalSpan *sp = table->entries[idx].span;
                uint64_t sva = table->entries[idx].va;
                uint32_t sbytes = table->entries[idx].bytes;
                if (!fxi_nor_range_overlaps(src, bytes, sva, sbytes)) continue;
                uint64_t lo = sva > src ? sva : src;
                uint64_t hi = sva + sbytes < end ? sva + sbytes : end;
                memcpy(tmp + (lo - src), sp->data + (lo - sva), (size_t)(hi - lo));
                atomic_fetch_add_explicit(&sp->hits, 1u, memory_order_relaxed);
            }
            if (dc_cvac) dc_cvac((uintptr_t)tmp, aligned_bytes);
            /* Submit the original unmodified descriptor ONCE with materialized tmp_pa. */
            res = p->submit(channel, dst, tmp_pa, bytes, desc);
        }
    }
    fxi_nor_free_budget(r, p->base.release, raw, raw_bytes);
    return res;
}

static int dma_preflight_parts(const FxNorCopySubmitPort *p, uint32_t channel, uint64_t src,
                               uint32_t bytes, const DmaCopyPart *parts, uint32_t count) {
    /* Phase A: preflight ALL segments before submitting chunk 0 so dst is never half-written. */
    uint32_t pre_off = 0u;
    for (uint32_t i = 0u; i < count; ++i) {
        const DmaCopyPart *part = parts + i;
        if (part->destination < pre_off || part->destination > bytes || part->bytes > bytes - part->destination)
            return 0;
        if (part->destination > pre_off &&
            !xlate_contiguous(p, channel, 0u, src + pre_off, part->destination - pre_off))
            return 0;
        pre_off = part->destination;
        for (uint32_t used = 0u; used < part->bytes;) {
            uint64_t ram_pa = 0u;
            uint32_t actual = 0u;
            if (p->base.source(&p->base, (uintptr_t)(part->data + part->source + used),
                               part->bytes - used, &ram_pa, &actual) != FX_OK ||
                !actual || actual > part->bytes - used || ram_pa > UINT64_MAX - actual ||
                !xlate_contiguous(p, channel, 0u, ram_pa, actual))
                return 0;
            used += actual;
            pre_off += actual;
        }
    }
    if (pre_off < bytes && !xlate_contiguous(p, channel, 0u, src + pre_off, bytes - pre_off))
        return 0;
    return 1;
}

static uint32_t dma_execute_parts(const FxNorCopySubmitPort *p, uint32_t channel, uint64_t dst, uint64_t src,
                                  uint32_t bytes, const void *desc, const DmaCopyPart *parts, uint32_t count) {
    /* Phase B: execute preflighted DMA segments. */
    uint32_t template_desc[18], local_desc[18];
    memcpy(template_desc, desc, sizeof(template_desc));
    uint32_t offset = 0u, result = 0u;
    for (uint32_t i = 0u; i < count && !result; ++i) {
        const DmaCopyPart *part = parts + i;
        if (part->destination > offset) {
            uint32_t gap = part->destination - offset;
            memcpy(local_desc, template_desc, sizeof(local_desc));
            fxi_nor_dma_adjust_beat_alignment(local_desc, dst + offset, src + offset, gap);
            result = p->submit(channel, dst + offset, src + offset, gap, local_desc);
        }
        if (result) break;
        offset = part->destination;
        for (uint32_t used = 0u; used < part->bytes;) {
            uint64_t ram_pa = 0u;
            uint32_t actual = 0u;
            if (p->base.source(&p->base, (uintptr_t)(part->data + part->source + used),
                               part->bytes - used, &ram_pa, &actual) != FX_OK ||
                !actual || actual > part->bytes - used || ram_pa > UINT64_MAX - actual) {
                result = 3u;
                break;
            }
            memcpy(local_desc, template_desc, sizeof(local_desc));
            fxi_nor_dma_adjust_beat_alignment(local_desc, dst + offset, ram_pa, actual);
            result = p->submit(channel, dst + offset, ram_pa, actual, local_desc);
            if (result) break;
            used += actual;
            offset += actual;
        }
        if (!result) atomic_fetch_add_explicit(part->hits, 1u, memory_order_relaxed);
    }
    if (!result && offset < bytes) {
        uint32_t tail = bytes - offset;
        memcpy(local_desc, template_desc, sizeof(local_desc));
        fxi_nor_dma_adjust_beat_alignment(local_desc, dst + offset, src + offset, tail);
        result = p->submit(channel, dst + offset, src + offset, tail, local_desc);
    }
    return result;
}

static uint32_t copy_submit_linear(FxNorRedirectRegistry *r, const FxNorCopySubmitPort *p,
    const FxNorSpanTable *table, uint32_t lo_idx, uint32_t capacity,
    uint32_t channel, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
    if (!p->base.source || !p->base.destination) return 3u;
    if (p->base.destination(&p->base, (uintptr_t)dst, bytes) != FX_OK) return 3u;
    if (!xlate_contiguous(p, channel, 1u, dst, bytes)) return 3u;
    DmaCopyPart stack_parts[8];
    DmaCopyPart *parts = stack_parts;
    uint32_t heap_bytes = 0u;
    if (capacity > 8u) {
        if (!p->base.allocate || !p->base.release) return 3u;
        heap_bytes = capacity * (uint32_t)sizeof(DmaCopyPart);
        parts = fxi_nor_alloc_budget(r, p->base.allocate, p->base.release, heap_bytes);
        if (!parts) return 3u;
    }
    uint64_t end = src + bytes;
    uint32_t count = 0u;
    for (uint32_t idx = lo_idx; idx < table->count && table->entries[idx].va < end && count < capacity; ++idx) {
        FxNorGlobalSpan *sp = table->entries[idx].span;
        uint64_t sva = table->entries[idx].va;
        uint32_t sbytes = table->entries[idx].bytes;
        if (!fxi_nor_range_overlaps(src, bytes, sva, sbytes)) continue;
        uint64_t lo = sva > src ? sva : src;
        uint64_t hi = sva + sbytes < end ? sva + sbytes : end;
        parts[count++] = (DmaCopyPart){
            sp->data, &sp->hits, (uint32_t)(lo - src), (uint32_t)(lo - sva), (uint32_t)(hi - lo),
        };
    }
    uint32_t result = 3u;
    if (dma_preflight_parts(p, channel, src, bytes, parts, count))
        result = dma_execute_parts(p, channel, dst, src, bytes, desc, parts, count);
    if (heap_bytes) fxi_nor_free_budget(r, p->base.release, parts, heap_bytes);
    return result;
}

uint32_t fxi_nor_dma_copy_submit(FxNorRedirectRegistry *r, const FxNorCopySubmitPort *p,
    uint32_t channel, uint64_t dst, uint64_t src, uint32_t bytes, void *desc,
    FxNorDmaCacheOp dc_civac, FxNorDmaCacheOp dc_cvac) {
    if (!p || !p->submit) return 3u;
    if (!r || !bytes || src > UINT64_MAX - bytes || dst > UINT64_MAX - bytes ||
        p->solid_end <= p->solid_begin || src + bytes <= p->solid_begin || src >= p->solid_end)
        return p->submit(channel, dst, src, bytes, desc);
    /* Fast path: zero atomic RMW when no NOR overrides are active. */
    if (!atomic_load_explicit(&r->span_table, memory_order_acquire))
        return p->submit(channel, dst, src, bytes, desc);
    uint64_t end = src + bytes;
    /* Wait-free Dekker seq_cst pin: guarantees `table` cannot be freed until
     * active_copiers is decremented, with zero spinning or priority inversion (P0-13). */
    atomic_fetch_add_explicit(&r->active_copiers, 1u, memory_order_seq_cst);
    uint32_t final_res = 3u;
    const FxNorSpanTable *table = atomic_load_explicit(&r->span_table, memory_order_seq_cst);
    if (!table || !table->count) {
        final_res = p->submit(channel, dst, src, bytes, desc);
        goto copy_done;
    }
    uint32_t lo_idx = dma_span_lower_bound(table, src);
    uint32_t capacity = 0u;
    for (uint32_t idx = lo_idx; idx < table->count && table->entries[idx].va < end; ++idx) {
        if (capacity == UINT32_MAX / (uint32_t)sizeof(DmaCopyPart)) { final_res = 3u; goto copy_done; }
        ++capacity;
    }
    if (!capacity) {
        final_res = p->submit(channel, dst, src, bytes, desc);
    } else if (!fxi_nor_dma_linear_desc(desc)) {
        final_res = copy_submit_materialized(r, p, table, lo_idx, channel, dst, src, bytes, desc,
                                             dc_civac, dc_cvac);
    } else {
        final_res = copy_submit_linear(r, p, table, lo_idx, capacity, channel, dst, src, bytes, desc);
    }
copy_done:
    atomic_fetch_sub_explicit(&r->active_copiers, 1u, memory_order_seq_cst);
    return final_res;
}
