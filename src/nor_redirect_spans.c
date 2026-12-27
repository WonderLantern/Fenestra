#include "internal/nor_redirect_internal.h"

uint32_t fxi_nor_page_bucket(uint64_t page_va) {
    uint64_t key = (page_va >> 12) * UINT64_C(0x9e3779b97f4a7c15);
    key ^= key >> 32;
    key ^= key >> 16;
    return (uint32_t)key & (FX_NOR_SHADOW_BUCKETS - 1u);
}

FxNorShadowPage *fxi_nor_shadow_find(const FxNorRedirectRegistry *r, uint64_t page_va) {
    for (FxNorShadowPage *sp = atomic_load_explicit(&r->shadow_head[fxi_nor_page_bucket(page_va)],
                                                    memory_order_acquire);
         sp; sp = sp->next)
        if (sp->va == page_va) return sp;
    return NULL;
}

int fxi_nor_range_overlaps(uint64_t a, uint32_t an, uint64_t b, uint32_t bn) {
    return an && bn && a < b + bn && b < a + an;
}

int fxi_nor_is_zero32(const uint8_t buf[32]) {
    uint8_t acc = 0u;
    for (uint32_t i = 0u; i < 32u; ++i) acc |= buf[i];
    return acc == 0u;
}

int fxi_nor_reserve(FxNorRedirectRegistry *r, uint32_t bytes) {
    uint64_t used = atomic_load_explicit(&r->used, memory_order_relaxed);
    do {
        if (used > FX_NOR_REDIRECT_BUDGET || bytes > FX_NOR_REDIRECT_BUDGET - used) return 0;
    } while (!atomic_compare_exchange_weak_explicit(&r->used, &used, used + bytes,
                                                    memory_order_acq_rel, memory_order_relaxed));
    return 1;
}

void *fxi_nor_alloc_budget(FxNorRedirectRegistry *r, void *(*alloc_fn)(uint32_t, uint32_t),
                           void (*free_fn)(void *), uint32_t bytes) {
    if (!bytes || !fxi_nor_reserve(r, bytes)) return NULL;
    void *p = alloc_fn(bytes, 0u);
    if (!p) {
        atomic_fetch_sub_explicit(&r->used, bytes, memory_order_relaxed);
        return NULL;
    }
    if ((uintptr_t)p & 7u) {
        if (free_fn) free_fn(p);
        atomic_fetch_sub_explicit(&r->used, bytes, memory_order_relaxed);
        return NULL;
    }
    return p;
}

void fxi_nor_free_budget(FxNorRedirectRegistry *r, void (*free_fn)(void *), void *p, uint32_t bytes) {
    if (!p) return;
    free_fn(p);
    atomic_fetch_sub_explicit(&r->used, bytes, memory_order_relaxed);
}

FxResult fxi_nor_ensure_resource_table(FxNorRedirectRegistry *r,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *), uint32_t need_cap,
    FxNorResourceTable **out) {
    FxNorResourceTable *cur = atomic_load_explicit(&r->res_table, memory_order_acquire);
    if (cur && cur->capacity >= need_cap) {
        *out = cur;
        return FX_OK;
    }
    if (!need_cap || need_cap > FXI_NOR_MAX_RESOURCES_LIMIT + 1u) return FX_BOUNDS;
    uint32_t cap = need_cap < FX_NOR_MAX_RESOURCES ? FX_NOR_MAX_RESOURCES : need_cap;
    if (cap > (UINT32_MAX - (uint32_t)sizeof(FxNorResourceTable)) / (uint32_t)sizeof(void *))
        return FX_BOUNDS;
    uint32_t bytes = (uint32_t)sizeof(FxNorResourceTable) +
                     cap * (uint32_t)sizeof(_Atomic(FxNorResourceOverride *));
    FxNorResourceTable *tbl = fxi_nor_alloc_budget(r, alloc_fn, free_fn, bytes);
    if (!tbl) return FX_BUDGET;
    memset(tbl, 0, bytes);
    tbl->capacity = cap;
    tbl->alloc_bytes = bytes;
    if (cur) {
        for (uint32_t i = 0u; i < cur->capacity; ++i) {
            FxNorResourceOverride *ov = atomic_load_explicit(&cur->slots[i], memory_order_acquire);
            atomic_store_explicit(&tbl->slots[i], ov, memory_order_relaxed);
        }
    }
    atomic_store_explicit(&r->res_table, tbl, memory_order_release);
    *out = tbl;
    return FX_OK;
}

FxResult fxi_nor_describe_resource(const FxNorRedirectPort *port, uint32_t resource,
                                   FxNorRedirectDescription *out) {
    FxNorResourceInfo info = {0};
    if (resource > port->max_resource) return FX_ARGUMENT;
    if (!port->describe(resource, &info) || !info.rom || !info.bytes ||
        info.offset > info.group_bytes || info.bytes > info.group_bytes - info.offset ||
        info.rom > UINT64_MAX - info.offset)
        return FX_STALE;
    const FxNorGeometry *g = &port->window->geometry;
    if (!g->bytes || g->mapped > UINT64_MAX - g->bytes || g->offset > UINT64_MAX - g->bytes) return FX_BOUNDS;
    if (info.rom < g->mapped || info.rom - g->mapped > g->bytes ||
        info.offset > g->bytes - (info.rom - g->mapped) ||
        info.bytes > g->bytes - (info.rom - g->mapped) - info.offset)
        return FX_BOUNDS;
    uint64_t ptr = info.cache ? info.cache : (info.rom + info.offset);
    *out = (FxNorRedirectDescription){ptr, g->offset + (info.rom - g->mapped) + info.offset, resource, info.bytes};
    return FX_OK;
}

FxResult fxi_nor_check_live_data_target(const FxNorRedirectPort *port, uint64_t va, uint32_t bytes) {
    if (!bytes) return FX_ARGUMENT;
    if (!port || !port->cpu_port) return FX_CAPABILITY;
    if (va > UINT64_MAX - bytes) return FX_BOUNDS;
    FxNorCpuPort cpu = port->cpu_port(port->cpu_context);
    if (!cpu.roots || !cpu.query || !cpu.read || !cpu.snapshot || !cpu.transaction ||
        !cpu.target_live_data || !cpu.patch_ddr || !cpu.is_ddr_pa)
        return FX_CAPABILITY;
    return cpu.target_live_data(cpu.context, va, bytes) == FX_OK ? FX_OK : FX_CAPABILITY;
}

FxResult fxi_nor_check_span_target(const FxNorRedirectPort *port, uint64_t va, uint32_t bytes) {
    if (!bytes) return FX_ARGUMENT;
    if (!port || !port->window || !port->cpu_port) return FX_CAPABILITY;
    if (va > UINT64_MAX - bytes) return FX_BOUNDS;
    const FxNorGeometry *g = &port->window->geometry;
    if (!g->bytes || g->mapped > UINT64_MAX - g->bytes || va < g->mapped ||
        va - g->mapped > g->bytes || bytes > g->bytes - (va - g->mapped))
        return FX_BOUNDS;
    if (port->code_end <= port->code_begin || va < port->code_begin) return FX_CAPABILITY;
    if (va < port->code_end && bytes > port->code_end - va) return FX_CAPABILITY;
    if (va < port->code_end) {
        FxNorCpuPort cpu = port->cpu_port(port->cpu_context);
        if (!cpu.roots || !cpu.query || !cpu.read || !cpu.physical || !cpu.unmap ||
            !cpu.map || !cpu.sync || !cpu.snapshot || !cpu.transaction || !cpu.target)
            return FX_CAPABILITY;
        if (cpu.patch_ddr && cpu.is_ddr_pa)
            return cpu.target(cpu.context, va, bytes) == FX_OK ? FX_OK : FX_CAPABILITY;
        if (va > UINT64_MAX - bytes - (FX_NOR_CPU_PAGE - 1u)) return FX_BOUNDS;
        uint64_t first = va & ~(uint64_t)(FX_NOR_CPU_PAGE - 1u);
        uint64_t end = (va + bytes + FX_NOR_CPU_PAGE - 1u) & ~(uint64_t)(FX_NOR_CPU_PAGE - 1u);
        if (end - first > UINT32_MAX) return FX_BOUNDS;
        return cpu.target(cpu.context, first, (uint32_t)(end - first)) == FX_OK ? FX_OK : FX_CAPABILITY;
    }
    return FX_OK;
}

int fxi_nor_span_in_list(const FxNorGlobalSpan *target, FxNorGlobalSpan *const *list, uint32_t count) {
    for (uint32_t i = 0u; i < count; ++i)
        if (list[i] == target) return 1;
    return 0;
}

static void span_index_sift(FxNorSpanIndexEntry *items, uint32_t root, uint32_t count) {
    while (root < count / 2u) {
        uint32_t child = root * 2u + 1u;
        if (child + 1u < count && items[child].va < items[child + 1u].va) ++child;
        if (items[root].va >= items[child].va) return;
        FxNorSpanIndexEntry swap = items[root];
        items[root] = items[child];
        items[child] = swap;
        root = child;
    }
}

void fxi_nor_span_index_sort(FxNorSpanIndexEntry *items, uint32_t count) {
    for (uint32_t i = count / 2u; i > 0u; --i) span_index_sift(items, i - 1u, count);
    for (uint32_t i = count; i > 1u; --i) {
        FxNorSpanIndexEntry swap = items[0];
        items[0] = items[i - 1u];
        items[i - 1u] = swap;
        span_index_sift(items, 0u, i - 1u);
    }
}

FxResult fxi_nor_build_span_table(FxNorRedirectRegistry *r,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit, FxNorSpanTable **out) {
    *out = NULL;
    uint32_t total = 0u;
    if (is_commit) {
        for (uint32_t k = 0u; k < span_count; ++k)
            if (spans[k]->kind == FXI_NOR_SPAN_NOR) ++total;
    }
    for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
         es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
        if (es->kind != FXI_NOR_SPAN_NOR ||
            atomic_load_explicit(&es->enabled, memory_order_acquire) != FXI_SPAN_LIVE ||
            fxi_nor_span_in_list(es, spans, span_count))
            continue;
        if (total == UINT32_MAX) return FX_BOUNDS;
        ++total;
    }
    if (!total) return FX_OK;
    if (total > (UINT32_MAX - (uint32_t)sizeof(FxNorSpanTable)) / (uint32_t)sizeof(FxNorSpanIndexEntry))
        return FX_BOUNDS;
    uint32_t bytes = (uint32_t)sizeof(FxNorSpanTable) + total * (uint32_t)sizeof(FxNorSpanIndexEntry);
    FxNorSpanTable *tbl = fxi_nor_alloc_budget(r, alloc_fn, free_fn, bytes);
    if (!tbl) return FX_BUDGET;
    tbl->retired = (FxNorRetired){NULL, free_fn, bytes, 0u};
    uint32_t idx = 0u;
    for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
         es && idx < total; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
        if (es->kind != FXI_NOR_SPAN_NOR ||
            atomic_load_explicit(&es->enabled, memory_order_acquire) != FXI_SPAN_LIVE ||
            fxi_nor_span_in_list(es, spans, span_count))
            continue;
        tbl->entries[idx++] = (FxNorSpanIndexEntry){es->va, es->bytes, 0u, es};
    }
    if (is_commit) {
        for (uint32_t k = 0u; k < span_count && idx < total; ++k) {
            if (spans[k]->kind != FXI_NOR_SPAN_NOR) continue;
            tbl->entries[idx++] = (FxNorSpanIndexEntry){spans[k]->va, spans[k]->bytes, 0u, spans[k]};
        }
    }
    tbl->count = idx;
    fxi_nor_span_index_sort(tbl->entries, tbl->count);
    for (uint32_t i = 1u; i < tbl->count; ++i) {
        if (tbl->entries[i].va < tbl->entries[i - 1u].va + tbl->entries[i - 1u].bytes) {
            fxi_nor_free_budget(r, free_fn, tbl, bytes);
            return FX_ARGUMENT;
        }
    }
    *out = tbl;
    return FX_OK;
}

int fxi_nor_overlay_span_into(uint64_t dst_va, uint8_t *dst, uint32_t dst_bytes, const FxNorGlobalSpan *sp) {
    if (sp->kind != FXI_NOR_SPAN_NOR || !fxi_nor_range_overlaps(dst_va, dst_bytes, sp->va, sp->bytes))
        return 0;
    uint64_t lo = sp->va > dst_va ? sp->va : dst_va;
    uint64_t hi = sp->va + sp->bytes < dst_va + dst_bytes ? sp->va + sp->bytes : dst_va + dst_bytes;
    memcpy(dst + (lo - dst_va), sp->data + (lo - sp->va), (size_t)(hi - lo));
    return 1;
}

int fxi_nor_resource_touched(const FxNorRedirectPort *port, uint32_t id,
    FxNorGlobalSpan *const *spans, uint32_t span_count, FxNorResourceInfo *info, uint64_t *rom_va) {
    memset(info, 0, sizeof(*info));
    if (!port->describe(id, info) || !info->rom || !info->bytes ||
        info->offset > info->group_bytes || info->bytes > info->group_bytes - info->offset ||
        info->rom > UINT64_MAX - info->offset)
        return 0;
    const FxNorGeometry *g = &port->window->geometry;
    uint64_t va = info->rom + info->offset;
    if (!g->bytes || g->mapped > UINT64_MAX - g->bytes ||
        va < port->code_begin || va < g->mapped ||
        va - g->mapped > g->bytes || info->bytes > g->bytes - (va - g->mapped))
        return 0;
    for (uint32_t k = 0u; k < span_count; ++k) {
        if (spans[k]->kind != FXI_NOR_SPAN_NOR) continue;
        if (fxi_nor_range_overlaps(va, info->bytes, spans[k]->va, spans[k]->bytes)) {
            *rom_va = va;
            return 1;
        }
    }
    return 0;
}

int fxi_nor_block_already_split(const FxNorRedirectRegistry *r, uint64_t code_begin, uint64_t va) {
    if (va >= code_begin) {
        uint64_t idx = (va - code_begin) >> 21u;
        if (idx < 256u && (r->split_blocks[idx >> 6u] & (UINT64_C(1) << (idx & 63u))))
            return 1;
    }
    uint64_t block_id = va >> 21u;
    for (uint32_t b = 0u; b < FX_NOR_SHADOW_BUCKETS; ++b) {
        for (FxNorShadowPage *sp = atomic_load_explicit(&r->shadow_head[b], memory_order_acquire);
             sp; sp = sp->next) {
            if ((sp->va >> 21u) == block_id &&
                atomic_load_explicit(&sp->mapped, memory_order_acquire) == FXI_PAGE_SHADOW)
                return 1;
        }
    }
    return 0;
}

void fxi_nor_mark_block_split(FxNorRedirectRegistry *r, uint64_t code_begin, uint64_t va) {
    if (va >= code_begin) {
        uint64_t idx = (va - code_begin) >> 21u;
        if (idx < 256u) r->split_blocks[idx >> 6u] |= (UINT64_C(1) << (idx & 63u));
    }
}

void fxi_nor_reader_enter(FxNorRedirectRegistry *r) {
    atomic_fetch_add_explicit(&r->active_copiers, 1u, memory_order_seq_cst);
}

void fxi_nor_reader_leave(FxNorRedirectRegistry *r) {
    atomic_fetch_sub_explicit(&r->active_copiers, 1u, memory_order_seq_cst);
}

FxResult fx_nor_redirect_describe_overlay(FxNorRedirectRegistry *r, FxNorRedirectOverlayInfo *out) {
    if (!r || !out) return FX_ARGUMENT;
    uint32_t live = 0u, ddr = 0u, shadows = 0u;
    fxi_nor_reader_enter(r);
    for (FxNorGlobalSpan *sp = atomic_load_explicit(&r->global_spans, memory_order_seq_cst);
         sp; sp = atomic_load_explicit(&sp->next, memory_order_seq_cst)) {
        if (atomic_load_explicit(&sp->enabled, memory_order_seq_cst) != FXI_SPAN_LIVE) continue;
        ++live;
        if (atomic_load_explicit(&sp->ddr_meta, memory_order_seq_cst)) ++ddr;
    }
    fxi_nor_reader_leave(r);
    for (uint32_t b = 0u; b < FX_NOR_SHADOW_BUCKETS; ++b) {
        for (FxNorShadowPage *sp = atomic_load_explicit(&r->shadow_head[b], memory_order_acquire);
             sp; sp = sp->next) {
            if (atomic_load_explicit(&sp->mapped, memory_order_acquire) == FXI_PAGE_SHADOW)
                ++shadows;
        }
    }
    *out = (FxNorRedirectOverlayInfo){
        .abi = 1u, .bytes = (uint32_t)sizeof(*out), .live_spans = live, .ddr_spans = ddr,
        .shadow_pages = shadows,
        .resource_overrides = atomic_load_explicit(&r->override_count, memory_order_acquire),
        .revision = atomic_load_explicit(&r->revision, memory_order_acquire),
        .used_bytes = atomic_load_explicit(&r->used, memory_order_acquire),
        .budget_bytes = FX_NOR_REDIRECT_BUDGET,
    };
    return FX_OK;
}

uintptr_t fx_nor_redirect_resolve(const FxNorRedirectRegistry *r, uint32_t resource, uintptr_t original) {
    if (!r || !original || !atomic_load_explicit(&r->override_count, memory_order_relaxed))
        return original;
    FxNorResourceTable *tbl = atomic_load_explicit(&r->res_table, memory_order_acquire);
    if (!tbl || resource >= tbl->capacity) return original;
    FxNorResourceOverride *ov = atomic_load_explicit(&tbl->slots[resource], memory_order_acquire);
    if (ov && (original == ov->original_rom || (ov->original_cache && original == ov->original_cache)))
        return (uintptr_t)ov->data;
    return original;
}

FxResult fxi_nor_original_matches(const FxNorRedirectPort *port, const FxNorRedirectSpec *spec, uint32_t *kind_out) {
    if (!spec->bytes || spec->caller) return FX_ARGUMENT;
    if (!port->cpu_port) return FX_CAPABILITY;
    if (spec->resource == FX_NOR_REDIRECT_LIVE_DATA) {
        if (spec->source_offset && spec->source_offset != spec->original_pointer) return FX_ARGUMENT;
        FxResult r = fxi_nor_check_live_data_target(port, spec->original_pointer, spec->bytes);
        if (r == FX_OK && kind_out) *kind_out = FXI_NOR_SPAN_LIVE_DATA;
        return r;
    }
    if (spec->resource != FX_NOR_REDIRECT_CODE && spec->resource != FX_NOR_REDIRECT_SNOR_USER) return FX_ARGUMENT;
    const FxNorGeometry *g = &port->window->geometry;
    if (!g->bytes || g->mapped > UINT64_MAX - g->bytes || g->offset > UINT64_MAX - g->bytes ||
        spec->source_offset < g->offset || spec->source_offset - g->offset > g->bytes ||
        spec->bytes > g->bytes - (spec->source_offset - g->offset) ||
        spec->original_pointer != g->mapped + (spec->source_offset - g->offset))
        return FX_BOUNDS;
    if (spec->resource == FX_NOR_REDIRECT_SNOR_USER &&
        port->code_end > port->code_begin && spec->original_pointer < port->code_end)
        return FX_CAPABILITY;
    FxResult r = fxi_nor_check_span_target(port, spec->original_pointer, spec->bytes);
    if (r == FX_OK && kind_out) *kind_out = FXI_NOR_SPAN_NOR;
    return r;
}

FxResult fxi_nor_batch_validate_spans(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit, uint32_t *max_pages_out) {
    uint32_t max_pages = 0u;
    for (uint32_t k = 0u; k < span_count; ++k) {
        const FxNorGlobalSpan *ns = spans[k];
        if (is_commit) {
            FxResult result = (ns->kind == FXI_NOR_SPAN_LIVE_DATA)
                ? fxi_nor_check_live_data_target(port, ns->va, ns->bytes)
                : fxi_nor_check_span_target(port, ns->va, ns->bytes);
            if (result != FX_OK) return result;
            for (uint32_t j = 0u; j < k; ++j)
                if (fxi_nor_range_overlaps(ns->va, ns->bytes, spans[j]->va, spans[j]->bytes))
                    return FX_ARGUMENT;
            for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
                 es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
                uint32_t st = atomic_load_explicit(&es->enabled, memory_order_acquire);
                if (st == FXI_SPAN_UNCERTAIN) {
                    if (es->kind == FXI_NOR_SPAN_NOR && ns->kind == FXI_NOR_SPAN_NOR &&
                        es->va < port->code_end && ns->va < port->code_end &&
                        !atomic_load_explicit(&es->ddr_meta, memory_order_acquire)) {
                        uint64_t ef = es->va & ~UINT64_C(4095), ee = (es->va + es->bytes + 4095u) & ~UINT64_C(4095);
                        uint64_t nf = ns->va & ~UINT64_C(4095), ne = (ns->va + ns->bytes + 4095u) & ~UINT64_C(4095);
                        if (ef < ne && nf < ee) return FX_BUSY;
                    } else if (fxi_nor_range_overlaps(ns->va, ns->bytes, es->va, es->bytes)) {
                        return FX_BUSY;
                    }
                } else if (st == FXI_SPAN_LIVE && fxi_nor_range_overlaps(ns->va, ns->bytes, es->va, es->bytes)) {
                    return FX_BUSY;
                }
            }
        }
        if (ns->kind == FXI_NOR_SPAN_NOR && ns->va < port->code_end) {
            uint64_t first = ns->va & ~UINT64_C(4095), end = (ns->va + ns->bytes + 4095u) & ~UINT64_C(4095);
            uint64_t pcount = (end - first) / FX_NOR_CPU_PAGE;
            if (pcount > UINT32_MAX - max_pages) return FX_BOUNDS;
            max_pages += (uint32_t)pcount;
        }
    }
    *max_pages_out = max_pages;
    return FX_OK;
}

static FxResult batch_prepare_l3_tables(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    FxNorCpuPort *cpu, void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    int is_commit, const FxNorPagePlan *plans, uint32_t page_count,
    const FxNorDdrPlan *ddr_plans, uint32_t ddr_count) {
    if ((!page_count && !ddr_count) || !cpu->prepare_tables) return FX_OK;
    uint64_t new_blocks = 0u;
    uint32_t max_roots = 1u;
    for (uint32_t i = 0u; i < page_count; ++i) {
        FxNorShadowPage *sp = plans[i].sp;
        if (sp->root_count > max_roots) max_roots = sp->root_count;
        if (plans[i].target_mapped != FXI_PAGE_SHADOW ||
            atomic_load_explicit(&sp->mapped, memory_order_relaxed) == FXI_PAGE_SHADOW)
            continue;
        uint64_t blk = sp->va >> 21u;
        int dup = 0;
        for (uint32_t j = 0u; j < i; ++j)
            if (plans[j].target_mapped == FXI_PAGE_SHADOW &&
                atomic_load_explicit(&plans[j].sp->mapped, memory_order_relaxed) != FXI_PAGE_SHADOW &&
                (plans[j].sp->va >> 21u) == blk) { dup = 1; break; }
        if (!dup && !fxi_nor_block_already_split(r, port->code_begin, sp->va)) ++new_blocks;
    }
    for (uint32_t d = 0u; d < ddr_count; ++d) {
        if (ddr_plans[d].meta && ddr_plans[d].meta->root_count > max_roots)
            max_roots = ddr_plans[d].meta->root_count;
    }
    /* DDR in-place fallback path 2 may allocate up to 3 page-table levels per active root
     * for its temporary RW scratch VA. Reserve max_roots * 3 tables strictly on commit so
     * every root is covered; on revoke, keep any shadow-block reserve strict and top up
     * DDR scratch reserve best-effort so 100%-OOM shutdown revoke still succeeds from the
     * commit-time reserve. */
    uint64_t need = new_blocks * (uint64_t)max_roots * 2u;
    if (is_commit && ddr_count)
        need += (uint64_t)max_roots * 3u;
    if (need) {
        FxResult tr = need > UINT32_MAX ? FX_BUDGET
            : cpu->prepare_tables(cpu->context, (uint32_t)need, alloc_fn, free_fn);
        if (tr != FX_OK) return tr;
    }
    if (!is_commit && ddr_count)
        (void)cpu->prepare_tables(cpu->context, 3u, alloc_fn, free_fn);
    return FX_OK;
}

FxResult fxi_nor_batch_prepare_shadow_and_l3(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    FxNorCpuPort *cpu, void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit,
    FxNorPagePlan *plans, uint32_t page_count,
    const FxNorDdrPlan *ddr_plans, uint32_t ddr_count) {
    uint32_t shadow_alloc_size = FX_NOR_CPU_PAGE + (FX_NOR_CPU_PAGE - 1u);
    FxResult result = FX_OK;
    for (uint32_t i = 0u; i < page_count && result == FX_OK; ++i) {
        FxNorShadowPage *sp = plans[i].sp;
        int has_live = is_commit;
        if (!has_live) {
            for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
                 es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
                if (es->kind == FXI_NOR_SPAN_NOR &&
                    atomic_load_explicit(&es->enabled, memory_order_acquire) == FXI_SPAN_LIVE &&
                    !atomic_load_explicit(&es->ddr_meta, memory_order_acquire) &&
                    !fxi_nor_span_in_list(es, spans, span_count) &&
                    fxi_nor_range_overlaps(sp->va, FX_NOR_CPU_PAGE, es->va, es->bytes)) {
                    has_live = 1; break;
                }
            }
        }
        if (!has_live) {
            plans[i].target_mapped = FXI_PAGE_ORIGINAL;
            plans[i].target_pa = sp->orig_pa[0];
            continue;
        }
        uint8_t *raw = fxi_nor_alloc_budget(r, alloc_fn, free_fn, shadow_alloc_size);
        if (!raw) return FX_BUDGET;
        uint8_t *img = (uint8_t *)(((uintptr_t)raw + (FX_NOR_CPU_PAGE - 1u)) & ~(uintptr_t)(FX_NOR_CPU_PAGE - 1u));
        memcpy(img, sp->orig_page, FX_NOR_CPU_PAGE);
        for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
             es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
            if (atomic_load_explicit(&es->enabled, memory_order_acquire) != FXI_SPAN_LIVE) continue;
            if (!is_commit && fxi_nor_span_in_list(es, spans, span_count)) continue;
            (void)fxi_nor_overlay_span_into(sp->va, img, FX_NOR_CPU_PAGE, es);
        }
        if (is_commit)
            for (uint32_t k = 0u; k < span_count; ++k)
                (void)fxi_nor_overlay_span_into(sp->va, img, FX_NOR_CPU_PAGE, spans[k]);
        result = cpu->sync(cpu->context, (uintptr_t)img, FX_NOR_CPU_PAGE, 0u);
        uint64_t new_pa = 0u;
        if (result == FX_OK) result = cpu->physical(cpu->context, (uintptr_t)img, &new_pa);
        if (result == FX_OK && (new_pa & 4095u)) result = FX_INTEGRITY;
        plans[i].raw_alloc = raw; plans[i].aligned_img = img;
        plans[i].target_pa = new_pa; plans[i].target_mapped = FXI_PAGE_SHADOW;
    }
    if (result == FX_OK)
        result = batch_prepare_l3_tables(r, port, cpu, alloc_fn, free_fn, is_commit,
                                         plans, page_count, ddr_plans, ddr_count);
    return result;
}

void fxi_nor_batch_sync_latched_slots(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    const FxNorResPlan *rp, FxNorResourceOverride *prev_ov, FxNorResourceOverride *next_ov) {
    if (!port->latched_slots) return;
    for (uint32_t s = 0u; s < port->latched_count; ++s) {
        if (port->latched_slots[s].resource != rp->resource_id || !port->latched_slots[s].slot_address) continue;
        _Atomic uintptr_t *slot_ptr = (_Atomic uintptr_t *)port->latched_slots[s].slot_address;
        uintptr_t cur = atomic_load_explicit(slot_ptr, memory_order_acquire);
        if (next_ov) {
            uintptr_t prev_data = prev_ov ? (uintptr_t)prev_ov->data : 0u;
            if (cur && (cur == prev_data || cur == rp->original_cache || cur == rp->original_rom)) {
                if (s < FX_NOR_MAX_LATCHED && !r->latched_prev[s])
                    r->latched_prev[s] = (prev_ov && prev_ov->latched_prev) ? prev_ov->latched_prev : cur;
                next_ov->latched_prev = (s < FX_NOR_MAX_LATCHED && r->latched_prev[s]) ? r->latched_prev[s] : cur;
                (void)atomic_compare_exchange_strong_explicit(
                    slot_ptr, &cur, (uintptr_t)next_ov->data, memory_order_acq_rel, memory_order_relaxed);
            }
        } else if (prev_ov) {
            uintptr_t saved_slot = s < FX_NOR_MAX_LATCHED ? r->latched_prev[s] : 0u;
            uintptr_t restore_ptr = saved_slot ? saved_slot
                : (prev_ov->latched_prev ? prev_ov->latched_prev
                   : (rp->original_cache ? rp->original_cache : rp->original_rom));
            if (restore_ptr && cur == (uintptr_t)prev_ov->data)
                (void)atomic_compare_exchange_strong_explicit(
                    slot_ptr, &cur, restore_ptr, memory_order_acq_rel, memory_order_relaxed);
            if (s < FX_NOR_MAX_LATCHED) r->latched_prev[s] = 0u;
        }
    }
}

void fxi_nor_batch_cleanup_failure(FxNorRedirectRegistry *r, void (*free_fn)(void *), FxResult result,
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit,
    FxNorPagePlan *plans, uint32_t page_count, FxNorDdrPlan *ddr_plans, uint32_t ddr_count,
    const FxNorResPlan *res_plans, uint32_t res_count, FxNorSpanTable *next_span_table) {
    uint32_t shadow_alloc_size = FX_NOR_CPU_PAGE + (FX_NOR_CPU_PAGE - 1u);
    if (next_span_table)
        fxi_nor_free_budget(r, free_fn, next_span_table, next_span_table->retired.alloc_bytes);
    if (result == FX_CLOSE) {
        for (uint32_t i = 0u; i < page_count; ++i)
            atomic_store_explicit(&plans[i].sp->mapped, FXI_PAGE_UNCERTAIN, memory_order_release);
        for (uint32_t k = 0u; k < span_count; ++k) {
            FxNorGlobalSpan *sp = spans[k];
            atomic_store_explicit(&sp->enabled, FXI_SPAN_UNCERTAIN, memory_order_release);
            if (!sp->linked) {
                atomic_store_explicit(&sp->next, atomic_load_explicit(&r->global_spans, memory_order_relaxed),
                                      memory_order_relaxed);
                atomic_store_explicit(&r->global_spans, sp, memory_order_release);
                sp->linked = 1u;
            }
        }
    } else {
        for (uint32_t i = 0u; i < page_count; ++i)
            if (plans[i].raw_alloc) fxi_nor_free_budget(r, free_fn, plans[i].raw_alloc, shadow_alloc_size);
    }
    if (is_commit) {
        for (uint32_t d = 0u; d < ddr_count; ++d)
            if (ddr_plans[d].meta)
                fxi_nor_free_budget(r, free_fn, ddr_plans[d].meta, ddr_plans[d].meta->retired.alloc_bytes);
    }
    for (uint32_t i = 0u; i < res_count; ++i)
        if (res_plans[i].ov) fxi_nor_free_budget(r, free_fn, res_plans[i].ov, res_plans[i].alloc_bytes);
}

FxResult fxi_nor_span_list_append(FxNorRedirectRegistry *r, void *(*alloc_fn)(uint32_t, uint32_t),
    void (*free_fn)(void *), FxNorGlobalSpan ***spans_io, uint32_t *count_io, uint32_t *cap_io,
    FxNorGlobalSpan *sp) {
    if (*count_io == *cap_io) {
        uint32_t next_cap = *cap_io ? (*cap_io) * 2u : 8u;
        if (next_cap < *cap_io || next_cap > UINT32_MAX / (uint32_t)sizeof(FxNorGlobalSpan *))
            return FX_BOUNDS;
        uint32_t next_bytes = next_cap * (uint32_t)sizeof(FxNorGlobalSpan *);
        FxNorGlobalSpan **grown = fxi_nor_alloc_budget(r, alloc_fn, free_fn, next_bytes);
        if (!grown) return FX_BUDGET;
        if (*spans_io) {
            memcpy(grown, *spans_io, (*count_io) * sizeof(FxNorGlobalSpan *));
            fxi_nor_free_budget(r, free_fn, *spans_io, (*cap_io) * (uint32_t)sizeof(FxNorGlobalSpan *));
        }
        *spans_io = grown;
        *cap_io = next_cap;
    }
    (*spans_io)[(*count_io)++] = sp;
    return FX_OK;
}

FxResult fxi_nor_query_common_info(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    uint64_t command, const FxServiceRequest *q, FxServiceReply *a) {
    if (command == FX_NOR_REDIRECT_QUERY) {
        uint32_t ops = port->cpu_port ? 0x3fffu : 0x21ffu;
        FxNorRedirectInfo info = {1u, sizeof(info), ops,
            FX_SERVICE_BYTES - (uint32_t)sizeof(FxNorRedirectFeed),
            FX_NOR_REDIRECT_BUDGET, atomic_load_explicit(&r->used, memory_order_relaxed)};
        memcpy(a->data, &info, sizeof(info)); a->bytes = sizeof(info); return FX_OK;
    }
    if (command == FX_NOR_REDIRECT_CODE_INFO) {
        if (!port->cpu_port) return FX_CAPABILITY;
        FxNorCpuPort cpu = port->cpu_port(port->cpu_context);
        uint32_t cflags = FX_NOR_CODE_FLAG_BATCH;
        if (cpu.patch_ddr && cpu.is_ddr_pa) cflags |= FX_NOR_CODE_FLAG_IN_PLACE_DDR;
        if (cpu.patch_ddr && cpu.is_ddr_pa && cpu.target_live_data) cflags |= FX_NOR_CODE_FLAG_LIVE_DATA;
        FxNorRedirectCodeInfo info = {port->code_begin, port->code_end, FX_NOR_CPU_PAGE, cflags};
        memcpy(a->data, &info, sizeof(info)); a->bytes = sizeof(info); return FX_OK;
    }
    if (command == FX_NOR_REDIRECT_DESCRIBE_OVERLAY) {
        FxNorRedirectOverlayInfo info;
        FxResult res = fx_nor_redirect_describe_overlay(r, &info);
        if (res != FX_OK) return res;
        memcpy(a->data, &info, sizeof(info)); a->bytes = sizeof(info); return FX_OK;
    }
    if (q->bytes != sizeof(FxNorRedirectIndex)) return FX_ARGUMENT;
    FxNorRedirectIndex index;
    memcpy(&index, q->data, sizeof(index));
    if (index.reserved) return FX_ARGUMENT;
    FxNorRedirectDescription description;
    FxResult res = fxi_nor_describe_resource(port, index.value, &description);
    if (res != FX_OK) return res;
    memcpy(a->data, &description, sizeof(description)); a->bytes = sizeof(description); return FX_OK;
}
