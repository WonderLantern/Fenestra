#include "internal/nor_redirect_internal.h"
#include "fenestra_machine.h"

typedef struct {
    FxNorRedirectRegistry *registry;
    const FxNorRedirectPort *port;
    FxPlatformOwner *owner;
    uint64_t token;
    void *(*allocate)(uint32_t, uint32_t);
    void (*release)(void *);
    FxNorGlobalSpan *global_span;
    FxNorGlobalSpan **batch_spans;
    uint32_t batch_count, batch_cap, batch_mode;
    FxNorRedirectSpec spec;
    FxSha256 upload_hash, original_hash;
    uint32_t phase, uploaded, verified, cleaned;
    FxResult error;
} Session;

static int enter(FxNorRedirectRegistry *r) {
    uint32_t zero = 0u;
    return atomic_compare_exchange_strong_explicit(&r->writer, &zero, 1u,
                                                   memory_order_acquire, memory_order_relaxed);
}

static void leave(FxNorRedirectRegistry *r) {
    atomic_store_explicit(&r->writer, 0u, memory_order_release);
}

uintptr_t fxi_nor_find_function(FxPlatformOwner *o, const char *name) {
    const FxNamedBinding *b = fx_platform_find(o, name);
    return b && b->kind == FX_BIND_FUNCTION && b->abi == FX_CALL_U64_8 ? (uintptr_t)b->address : 0u;
}

static void *session_alloc(Session *s, uint32_t bytes) {
    return fxi_nor_alloc_budget(s->registry, s->allocate, s->release, bytes);
}

static FxResult original_matches(const Session *s, const FxNorRedirectSpec *spec, uint32_t *kind_out) {
    if (!spec->bytes || spec->caller) return FX_ARGUMENT;
    if (!s->port->cpu_port) return FX_CAPABILITY;
    if (spec->resource == FX_NOR_REDIRECT_LIVE_DATA) {
        if (spec->source_offset && spec->source_offset != spec->original_pointer) return FX_ARGUMENT;
        FxResult r = fxi_nor_check_live_data_target(s->port, spec->original_pointer, spec->bytes);
        if (r == FX_OK && kind_out) *kind_out = FXI_NOR_SPAN_LIVE_DATA;
        return r;
    }
    if (spec->resource != FX_NOR_REDIRECT_CODE && spec->resource != FX_NOR_REDIRECT_SNOR_USER)
        return FX_ARGUMENT;
    const FxNorGeometry *g = &s->port->window->geometry;
    if (!g->bytes || g->mapped > UINT64_MAX - g->bytes || g->offset > UINT64_MAX - g->bytes ||
        spec->source_offset < g->offset || spec->source_offset - g->offset > g->bytes ||
        spec->bytes > g->bytes - (spec->source_offset - g->offset) ||
        spec->original_pointer != g->mapped + (spec->source_offset - g->offset))
        return FX_BOUNDS;
    if (spec->resource == FX_NOR_REDIRECT_SNOR_USER &&
        s->port->code_end > s->port->code_begin && spec->original_pointer < s->port->code_end)
        return FX_CAPABILITY;
    FxResult r = fxi_nor_check_span_target(s->port, spec->original_pointer, spec->bytes);
    if (r == FX_OK && kind_out) *kind_out = FXI_NOR_SPAN_NOR;
    return r;
}

static FxResult batch_validate_spans(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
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

static FxResult batch_verify_ddr_sha(FxNorRedirectRegistry *r, void (*free_fn)(void *),
                                     const FxNorGlobalSpan *sp, FxNorDdrMeta *meta) {
    if (!sp->has_orig_sha) return FX_OK;
    uint8_t snap_digest[32];
    fx_sha256(meta->orig_bytes, sp->bytes, snap_digest);
    if (memcmp(snap_digest, sp->orig_sha256, 32u) != 0) {
        fxi_nor_free_budget(r, free_fn, meta, meta->retired.alloc_bytes);
        return FX_INTEGRITY;
    }
    return FX_OK;
}

static FxResult batch_classify_spans(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    FxNorCpuPort *cpu, void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit,
    FxNorDdrPlan *ddr_plans, uint32_t *ddr_count_out, FxNorPagePlan *plans, uint32_t *page_count_out) {
    uint32_t ddr_count = 0u, page_count = 0u;
    FxResult result = FX_OK;
    for (uint32_t k = 0u; k < span_count && result == FX_OK; ++k) {
        FxNorGlobalSpan *sp = spans[k];
        if (!is_commit) {
            FxNorDdrMeta *existing = atomic_load_explicit(&sp->ddr_meta, memory_order_acquire);
            if (existing) { ddr_plans[ddr_count++] = (FxNorDdrPlan){sp, existing, 0u}; continue; }
            if (sp->kind == FXI_NOR_SPAN_LIVE_DATA) { result = FX_STATE; break; }
            if (sp->va >= port->code_end) continue;
        } else if (sp->kind == FXI_NOR_SPAN_LIVE_DATA) {
            FxNorDdrMeta *meta = NULL; int is_ddr = 0;
            result = fxi_nor_ddr_snapshot_span(r, cpu, alloc_fn, free_fn, sp, &meta, &is_ddr);
            if (result == FX_OK && !is_ddr) result = FX_CAPABILITY;
            if (result == FX_OK) result = batch_verify_ddr_sha(r, free_fn, sp, meta);
            if (result == FX_OK) ddr_plans[ddr_count++] = (FxNorDdrPlan){sp, meta, 0u};
            continue;
        } else {
            if (sp->va >= port->code_end) continue;
            if (cpu->is_ddr_pa && cpu->patch_ddr) {
                FxNorDdrMeta *meta = NULL; int is_ddr = 0;
                result = fxi_nor_ddr_snapshot_span(r, cpu, alloc_fn, free_fn, sp, &meta, &is_ddr);
                if (result != FX_OK) break;
                if (is_ddr) {
                    result = batch_verify_ddr_sha(r, free_fn, sp, meta);
                    if (result == FX_OK) ddr_plans[ddr_count++] = (FxNorDdrPlan){sp, meta, 0u};
                    continue;
                }
            }
        }
        uint64_t first = sp->va & ~UINT64_C(4095), end = (sp->va + sp->bytes + 4095u) & ~UINT64_C(4095);
        for (uint64_t pva = first; pva < end; pva += FX_NOR_CPU_PAGE) {
            int exists = 0;
            for (uint32_t i = 0u; i < page_count; ++i)
                if (plans[i].sp->va == pva) { exists = 1; break; }
            if (exists) continue;
            FxNorShadowPage *sh = NULL;
            result = fxi_nor_shadow_ensure(r, cpu, alloc_fn, free_fn, pva, &sh);
            if (result != FX_OK) break;
            if (atomic_load_explicit(&sh->mapped, memory_order_acquire) == FXI_PAGE_UNCERTAIN) {
                result = is_commit ? FX_BUSY : FX_CLOSE;
                break;
            }
            plans[page_count++].sp = sh;
        }
    }
    *ddr_count_out = ddr_count;
    *page_count_out = page_count;
    return result;
}

static FxResult batch_prepare_shadow_and_l3(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    FxNorCpuPort *cpu, void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit,
    FxNorPagePlan *plans, uint32_t page_count) {
    uint32_t shadow_alloc_size = FX_NOR_CPU_PAGE + (FX_NOR_CPU_PAGE - 1u);
    FxResult result = FX_OK;
    for (uint32_t i = 0u; i < page_count && result == FX_OK; ++i) {
        FxNorShadowPage *sp = plans[i].sp;
        int has_live = is_commit;
        if (!has_live) {
            for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
                 es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
                if (es->kind != FXI_NOR_SPAN_NOR ||
                    atomic_load_explicit(&es->enabled, memory_order_acquire) != FXI_SPAN_LIVE ||
                    atomic_load_explicit(&es->ddr_meta, memory_order_acquire) ||
                    fxi_nor_span_in_list(es, spans, span_count))
                    continue;
                if (fxi_nor_range_overlaps(sp->va, FX_NOR_CPU_PAGE, es->va, es->bytes)) { has_live = 1; break; }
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
    if (result == FX_OK && page_count && cpu->prepare_tables) {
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
        if (new_blocks) {
            uint64_t need = new_blocks * (uint64_t)max_roots * 2u;
            result = need > UINT32_MAX ? FX_BUDGET
                                       : cpu->prepare_tables(cpu->context, (uint32_t)need, alloc_fn, free_fn);
        }
    }
    return result;
}

static FxResult batch_prepare_res_plans(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxResult (*cache_fn)(void *, uint64_t, uint32_t, uint32_t), void *cache_ctx,
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit,
    FxNorResourceTable **res_tbl_out, FxNorResPlan **res_plans_out,
    uint32_t *res_count_out, uint32_t *res_plans_bytes_out) {
    if (!port->describe) return FX_OK;
    uint32_t limit = port->max_resource < FXI_NOR_MAX_RESOURCES_LIMIT
        ? port->max_resource + 1u : FXI_NOR_MAX_RESOURCES_LIMIT + 1u;
    uint32_t res_cap = 0u;
    for (uint32_t id = 0u; id < limit; ++id) {
        FxNorResourceInfo info; uint64_t rom_va = 0u;
        if (fxi_nor_resource_touched(port, id, spans, span_count, &info, &rom_va)) ++res_cap;
    }
    if (!res_cap) return FX_OK;
    FxResult result = fxi_nor_ensure_resource_table(r, alloc_fn, free_fn, limit, res_tbl_out);
    if (result != FX_OK) return result;
    uint32_t bytes = res_cap * (uint32_t)sizeof(FxNorResPlan);
    FxNorResPlan *res_plans = fxi_nor_alloc_budget(r, alloc_fn, free_fn, bytes);
    if (!res_plans) return FX_BUDGET;
    memset(res_plans, 0, bytes);
    *res_plans_out = res_plans;
    *res_plans_bytes_out = bytes;
    uint32_t res_count = 0u;
    for (uint32_t id = 0u; id < limit && result == FX_OK; ++id) {
        FxNorResourceInfo info; uint64_t rom_va = 0u;
        if (!fxi_nor_resource_touched(port, id, spans, span_count, &info, &rom_va)) continue;
        int post_live = is_commit;
        if (!post_live) {
            for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
                 es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
                if (es->kind == FXI_NOR_SPAN_NOR &&
                    atomic_load_explicit(&es->enabled, memory_order_acquire) == FXI_SPAN_LIVE &&
                    !fxi_nor_span_in_list(es, spans, span_count) &&
                    fxi_nor_range_overlaps(rom_va, info.bytes, es->va, es->bytes)) {
                    post_live = 1;
                    break;
                }
            }
        }
        if (!post_live) {
            res_plans[res_count++] = (FxNorResPlan){id, 0u, (uintptr_t)info.cache, (uintptr_t)rom_va, NULL};
            continue;
        }
        if (info.bytes > UINT32_MAX - (uint32_t)sizeof(FxNorResourceOverride) - 63u) { result = FX_BOUNDS; break; }
        uint32_t obytes = (uint32_t)sizeof(FxNorResourceOverride) + 63u + info.bytes;
        FxNorResourceOverride *ov = fxi_nor_alloc_budget(r, alloc_fn, free_fn, obytes);
        if (!ov) { result = FX_BUDGET; break; }
        ov->original_cache = info.cache; ov->original_rom = rom_va; ov->latched_prev = 0u;
        ov->data = (uint8_t *)(((uintptr_t)(ov + 1) + 63u) & ~(uintptr_t)63u);
        ov->bytes = info.bytes; ov->alloc_bytes = obytes;
        result = fxi_nor_read_unmodified_va_retry(r, port, rom_va, ov->data, info.bytes, FXI_NOR_SPAN_NOR);
        if (result == FX_OK) {
            for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
                 es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
                if (atomic_load_explicit(&es->enabled, memory_order_acquire) != FXI_SPAN_LIVE) continue;
                if (!is_commit && fxi_nor_span_in_list(es, spans, span_count)) continue;
                (void)fxi_nor_overlay_span_into(rom_va, ov->data, info.bytes, es);
            }
            if (is_commit)
                for (uint32_t k = 0u; k < span_count; ++k)
                    (void)fxi_nor_overlay_span_into(rom_va, ov->data, info.bytes, spans[k]);
            result = fxi_nor_clean_buffer_all(cache_fn, cache_ctx, ov->data, info.bytes);
        }
        res_plans[res_count++] = (FxNorResPlan){id, obytes, (uintptr_t)info.cache, (uintptr_t)rom_va, ov};
    }
    *res_count_out = res_count;
    return result;
}

static void batch_sync_latched_slots(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
                                     const FxNorResPlan *rp, FxNorResourceOverride *prev_ov,
                                     FxNorResourceOverride *next_ov) {
    if (!port->latched_slots) return;
    for (uint32_t s = 0u; s < port->latched_count; ++s) {
        if (port->latched_slots[s].resource != rp->resource_id || !port->latched_slots[s].slot_address)
            continue;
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

static void batch_publish_success(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    void (*free_fn)(void *), FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit,
    FxNorPagePlan *plans, uint32_t page_count, FxNorDdrPlan *ddr_plans, uint32_t ddr_count,
    FxNorResourceTable *res_tbl, const FxNorResPlan *res_plans, uint32_t res_count,
    FxNorSpanTable *next_span_table) {
    uint32_t shadow_alloc_size = FX_NOR_CPU_PAGE + (FX_NOR_CPU_PAGE - 1u);
    for (uint32_t i = 0u; i < page_count; ++i) {
        FxNorShadowPage *sp = plans[i].sp;
        uint8_t *old_raw = sp->active_raw;
        void (*old_raw_free)(void *) = sp->active_raw_free;
        sp->active_pa = plans[i].target_pa;
        sp->active_raw = plans[i].raw_alloc;
        sp->active_raw_free = plans[i].raw_alloc ? free_fn : NULL;
        sp->active_image = plans[i].aligned_img;
        atomic_store_explicit(&sp->mapped, plans[i].target_mapped, memory_order_release);
        if (old_raw && old_raw != plans[i].raw_alloc)
            fxi_nor_free_budget(r, old_raw_free, old_raw, shadow_alloc_size);
    }
    if (is_commit) {
        for (uint32_t d = 0u; d < ddr_count; ++d)
            atomic_store_explicit(&ddr_plans[d].sp->ddr_meta, ddr_plans[d].meta, memory_order_release);
        for (uint32_t k = 0u; k < span_count; ++k) {
            FxNorGlobalSpan *sp = spans[k];
            atomic_store_explicit(&sp->enabled, FXI_SPAN_LIVE, memory_order_release);
            atomic_fetch_add_explicit(&sp->hits, 1u, memory_order_relaxed);
            if (!sp->linked) {
                atomic_store_explicit(&sp->next, atomic_load_explicit(&r->global_spans, memory_order_relaxed),
                                      memory_order_relaxed);
                atomic_store_explicit(&r->global_spans, sp, memory_order_release);
                sp->linked = 1u;
            }
        }
    }
    FxNorSpanTable *prev_table = atomic_exchange_explicit(&r->span_table, next_span_table, memory_order_seq_cst);
    if (!is_commit) {
        /* Publish SPAN_OFF and NULL ddr_meta with seq_cst BEFORE reading active_copiers (H-09). */
        for (uint32_t k = 0u; k < span_count; ++k) {
            atomic_store_explicit(&spans[k]->enabled, FXI_SPAN_OFF, memory_order_seq_cst);
            FxNorDdrMeta *old_meta = atomic_exchange_explicit(&spans[k]->ddr_meta, NULL, memory_order_seq_cst);
            if (old_meta) fxi_nor_retire_push(r, &old_meta->retired);
        }
    }
    if (prev_table) fxi_nor_retire_push(r, &prev_table->retired);
    for (uint32_t i = 0u; i < res_count && res_tbl; ++i) {
        uint32_t rid = res_plans[i].resource_id;
        if (rid >= res_tbl->capacity) continue;
        FxNorResourceOverride *next_ov = res_plans[i].ov;
        FxNorResourceOverride *prev_ov = atomic_exchange_explicit(&res_tbl->slots[rid], next_ov, memory_order_acq_rel);
        if (!prev_ov && next_ov) atomic_fetch_add_explicit(&r->override_count, 1u, memory_order_release);
        else if (prev_ov && !next_ov) atomic_fetch_sub_explicit(&r->override_count, 1u, memory_order_release);
        batch_sync_latched_slots(r, port, &res_plans[i], prev_ov, next_ov);
    }
    atomic_fetch_add_explicit(&r->revision, 1u, memory_order_release);
    fxi_nor_retire_drain_if_quiesced(r);
}

static void batch_cleanup_failure(FxNorRedirectRegistry *r, void (*free_fn)(void *), FxResult result,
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

FxResult fxi_nor_global_apply_batch(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxResult (*cache_fn)(void *, uint64_t, uint32_t, uint32_t), void *cache_ctx,
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit) {
    if (!r || !port || !port->cpu_port || !spans || !span_count) return FX_ARGUMENT;
    if (!enter(r)) return FX_BUSY;
    FxNorCpuPort cpu = port->cpu_port(port->cpu_context);
    uint32_t max_pages = 0u;
    FxResult result = batch_validate_spans(r, port, spans, span_count, is_commit, &max_pages);
    if (result != FX_OK) { leave(r); return result; }
    if (max_pages > UINT32_MAX / (uint32_t)sizeof(FxNorPagePlan) ||
        span_count > UINT32_MAX / (uint32_t)sizeof(FxNorDdrPlan)) {
        leave(r);
        return FX_BOUNDS;
    }
    uint32_t ddr_plans_bytes = span_count * (uint32_t)sizeof(FxNorDdrPlan);
    FxNorDdrPlan *ddr_plans = fxi_nor_alloc_budget(r, alloc_fn, free_fn, ddr_plans_bytes);
    if (!ddr_plans) { leave(r); return FX_BUDGET; }
    memset(ddr_plans, 0, ddr_plans_bytes);

    FxNorPagePlan *plans = NULL;
    uint32_t plans_bytes = max_pages * (uint32_t)sizeof(FxNorPagePlan);
    if (max_pages) {
        plans = fxi_nor_alloc_budget(r, alloc_fn, free_fn, plans_bytes);
        if (!plans) { fxi_nor_free_budget(r, free_fn, ddr_plans, ddr_plans_bytes); leave(r); return FX_BUDGET; }
        memset(plans, 0, plans_bytes);
    }

    uint32_t ddr_count = 0u, page_count = 0u;
    FxNorResourceTable *res_tbl = NULL;
    FxNorResPlan *res_plans = NULL;
    uint32_t res_count = 0u, res_plans_bytes = 0u;
    FxNorSpanTable *next_span_table = NULL;

    result = batch_classify_spans(r, port, &cpu, alloc_fn, free_fn, spans, span_count, is_commit,
                                  ddr_plans, &ddr_count, plans, &page_count);
    if (result == FX_OK)
        result = batch_prepare_shadow_and_l3(r, port, &cpu, alloc_fn, free_fn, spans, span_count,
                                             is_commit, plans, page_count);
    if (result == FX_OK)
        result = batch_prepare_res_plans(r, port, alloc_fn, free_fn, cache_fn, cache_ctx, spans, span_count,
                                         is_commit, &res_tbl, &res_plans, &res_count, &res_plans_bytes);
    if (result == FX_OK)
        result = fxi_nor_build_span_table(r, alloc_fn, free_fn, spans, span_count, is_commit, &next_span_table);
    if (result == FX_OK && (page_count || ddr_count)) {
        FxNorBatchTxCtx tx = {r, &cpu, plans, page_count, ddr_plans, ddr_count, is_commit, port->code_begin};
        result = cpu.transaction(cpu.context, fxi_nor_batch_tx_body, &tx);
    }
    if (result == FX_OK)
        batch_publish_success(r, port, free_fn, spans, span_count, is_commit, plans, page_count,
                              ddr_plans, ddr_count, res_tbl, res_plans, res_count, next_span_table);
    else
        batch_cleanup_failure(r, free_fn, result, spans, span_count, is_commit, plans, page_count,
                              ddr_plans, ddr_count, res_plans, res_count, next_span_table);

    if (res_plans) fxi_nor_free_budget(r, free_fn, res_plans, res_plans_bytes);
    if (plans) fxi_nor_free_budget(r, free_fn, plans, plans_bytes);
    fxi_nor_free_budget(r, free_fn, ddr_plans, ddr_plans_bytes);
    leave(r);
    return result;
}

int fxi_nor_unlink_and_free_span(FxNorRedirectRegistry *r, void (*free_fn)(void *), FxNorGlobalSpan *sp) {
    if (!r || !free_fn || !sp) return 1;
    if (!sp->linked) {
        FxNorDdrMeta *meta = atomic_exchange_explicit(&sp->ddr_meta, NULL, memory_order_seq_cst);
        if (meta) fxi_nor_free_budget(r, meta->retired.free_fn, meta, meta->retired.alloc_bytes);
        fxi_nor_free_budget(r, sp->retired.free_fn, sp, sp->retired.alloc_bytes);
        return 1;
    }
    if (!enter(r)) return 0;
    int unlinked = 0;
    if (atomic_load_explicit(&sp->enabled, memory_order_acquire) == FXI_SPAN_OFF) {
        FxNorGlobalSpan *prev = NULL;
        FxNorGlobalSpan *cur = atomic_load_explicit(&r->global_spans, memory_order_acquire);
        while (cur) {
            FxNorGlobalSpan *next = atomic_load_explicit(&cur->next, memory_order_acquire);
            if (cur == sp) {
                if (prev) atomic_store_explicit(&prev->next, next, memory_order_seq_cst);
                else atomic_store_explicit(&r->global_spans, next, memory_order_seq_cst);
                sp->linked = 0u;
                unlinked = 1;
                break;
            }
            prev = cur;
            cur = next;
        }
        if (unlinked) {
            FxNorDdrMeta *meta = atomic_exchange_explicit(&sp->ddr_meta, NULL, memory_order_seq_cst);
            if (meta) fxi_nor_retire_push(r, &meta->retired);
            fxi_nor_retire_push(r, &sp->retired);
        }
    }
    fxi_nor_retire_drain_if_quiesced(r);
    leave(r);
    return unlinked;
}

static int discard(Session *s) {
    if (s->phase == FX_NOR_REDIRECT_UNCERTAIN) return 0;
    int all_freed = 1;
    if (s->phase != FX_NOR_REDIRECT_PUBLISHED) {
        if (s->global_span) {
            if (fxi_nor_unlink_and_free_span(s->registry, s->release, s->global_span)) s->global_span = NULL;
            else all_freed = 0;
        }
        if (s->batch_spans) {
            for (uint32_t i = 0u; i < s->batch_count; ++i) {
                if (s->batch_spans[i]) {
                    if (fxi_nor_unlink_and_free_span(s->registry, s->release, s->batch_spans[i]))
                        s->batch_spans[i] = NULL;
                    else
                        all_freed = 0;
                }
            }
        }
    }
    if (!all_freed) return 0;
    if (s->batch_spans) {
        fxi_nor_free_budget(s->registry, s->release, s->batch_spans,
                            s->batch_cap * (uint32_t)sizeof(FxNorGlobalSpan *));
        s->batch_spans = NULL;
    }
    s->batch_count = s->batch_cap = s->batch_mode = 0u;
    s->global_span = NULL;
    s->phase = FX_NOR_REDIRECT_IDLE;
    s->uploaded = s->verified = s->cleaned = 0u;
    s->error = FX_OK;
    return 1;
}

static FxResult begin_span(Session *s, const FxServiceRequest *q, int is_batch_add) {
    if (q->bytes != sizeof(FxNorRedirectSpec)) return FX_ARGUMENT;
    if (is_batch_add) {
        if (!s->batch_mode || s->phase != FX_NOR_REDIRECT_STAGING || s->global_span) return FX_STATE;
    } else {
        if (s->batch_mode || s->phase != FX_NOR_REDIRECT_IDLE || s->global_span) return FX_STATE;
    }
    FxNorRedirectSpec spec;
    memcpy(&spec, q->data, sizeof(spec));
    if (spec.bytes > UINT32_MAX - (uint32_t)sizeof(FxNorGlobalSpan)) return FX_BOUNDS;
    uint32_t kind = FXI_NOR_SPAN_NOR;
    FxResult result = original_matches(s, &spec, &kind);
    if (result != FX_OK) return result;
    if (is_batch_add) {
        for (uint32_t i = 0u; i < s->batch_count; ++i)
            if (fxi_nor_range_overlaps(spec.original_pointer, spec.bytes,
                                       s->batch_spans[i]->va, s->batch_spans[i]->bytes))
                return FX_ARGUMENT;
    }
    FxNorGlobalSpan *sp = session_alloc(s, (uint32_t)sizeof(*sp) + spec.bytes);
    if (!sp) return FX_BUDGET;
    memset(sp, 0, sizeof(*sp));
    sp->owner = s->owner; sp->va = spec.original_pointer; sp->bytes = spec.bytes;
    sp->kind = kind; sp->has_orig_sha = 1u;
    memcpy(sp->orig_sha256, spec.original_sha256, 32u);
    sp->retired.free_fn = s->release;
    sp->retired.alloc_bytes = (uint32_t)sizeof(*sp) + spec.bytes;
    s->global_span = sp; s->spec = spec;
    s->uploaded = s->verified = s->cleaned = 0u;
    s->phase = FX_NOR_REDIRECT_UPLOADING;
    fx_sha256_init(&s->upload_hash);
    fx_sha256_init(&s->original_hash);
    return FX_OK;
}

static FxResult begin_batch(Session *s) {
    if (s->phase != FX_NOR_REDIRECT_IDLE || s->global_span || s->batch_mode) return FX_STATE;
    s->batch_mode = 1u;
    s->batch_count = 0u;
    s->phase = FX_NOR_REDIRECT_STAGING;
    return FX_OK;
}

static FxResult batch_append(Session *s, FxNorGlobalSpan *sp) {
    if (s->batch_count == s->batch_cap) {
        uint32_t next_cap = s->batch_cap ? s->batch_cap * 2u : 8u;
        if (next_cap < s->batch_cap || next_cap > UINT32_MAX / (uint32_t)sizeof(FxNorGlobalSpan *))
            return FX_BOUNDS;
        uint32_t next_bytes = next_cap * (uint32_t)sizeof(FxNorGlobalSpan *);
        FxNorGlobalSpan **grown = session_alloc(s, next_bytes);
        if (!grown) return FX_BUDGET;
        if (s->batch_spans) {
            memcpy(grown, s->batch_spans, s->batch_count * sizeof(FxNorGlobalSpan *));
            fxi_nor_free_budget(s->registry, s->release, s->batch_spans,
                                s->batch_cap * (uint32_t)sizeof(FxNorGlobalSpan *));
        }
        s->batch_spans = grown;
        s->batch_cap = next_cap;
    }
    s->batch_spans[s->batch_count++] = sp;
    return FX_OK;
}

static FxResult feed(Session *s, const FxServiceRequest *q) {
    if (s->phase != FX_NOR_REDIRECT_UPLOADING || q->bytes < sizeof(FxNorRedirectFeed)) return FX_STATE;
    FxNorRedirectFeed f;
    memcpy(&f, q->data, sizeof(f));
    if (!f.bytes || f.bytes != q->bytes - sizeof(f) || f.offset != s->uploaded ||
        f.bytes > s->spec.bytes - s->uploaded)
        return FX_BOUNDS;
    memcpy(s->global_span->data + s->uploaded, q->data + sizeof(f), f.bytes);
    fx_sha256_update(&s->upload_hash, q->data + sizeof(f), f.bytes);
    s->uploaded += f.bytes;
    if (s->uploaded == s->spec.bytes) {
        uint8_t digest[32];
        fx_sha256_final(&s->upload_hash, digest);
        if (memcmp(digest, s->spec.replacement_sha256, 32u)) return FX_INTEGRITY;
        s->phase = FX_NOR_REDIRECT_VERIFYING;
    }
    return FX_OK;
}

static FxResult clean(Session *s) {
    if (s->cleaned == s->verified) return FX_OK;
    const FxPlatformIO *io = &s->owner->platform->io;
    FxResult result = io->cache(io->context, (uintptr_t)(s->global_span->data + s->cleaned),
                                s->verified - s->cleaned, FX_MACHINE_CLEAN);
    if (result == FX_OK) s->cleaned = s->verified;
    return result;
}

static FxResult verify(Session *s) {
    if (s->phase != FX_NOR_REDIRECT_VERIFYING) return FX_STATE;
    uint32_t pending = s->verified - s->cleaned;
    FxResult cleaned = clean(s);
    if (cleaned != FX_OK) return cleaned;
    uint8_t scratch[FXI_NOR_SCRATCH_BYTES];
    uint32_t budget = FXI_NOR_VERIFY_STEP - pending;
    FxResult result = FX_OK;
    while (s->verified < s->spec.bytes && budget) {
        uint32_t take = s->spec.bytes - s->verified;
        if (take > sizeof(scratch)) take = sizeof(scratch);
        if (take > budget) take = budget;
        result = (s->global_span->kind == FXI_NOR_SPAN_LIVE_DATA)
            ? fxi_nor_read_live_data_va(s->registry, s->port, s->spec.original_pointer + s->verified, scratch, take)
            : fxi_nor_read_unmodified_va(s->registry, s->port, s->spec.original_pointer + s->verified, scratch, take);
        if (result != FX_OK) break;
        fx_sha256_update(&s->original_hash, scratch, take);
        s->verified += take;
        budget -= take;
    }
    if (result != FX_OK && result != FX_BUSY) return result;
    cleaned = clean(s);
    if (cleaned != FX_OK) return cleaned;
    if (result != FX_OK) return result;
    if (s->verified != s->spec.bytes) return FX_BUSY;
    uint8_t digest[32];
    fx_sha256_final(&s->original_hash, digest);
    if (memcmp(digest, s->spec.original_sha256, 32u)) return FX_INTEGRITY;
    if (s->batch_mode) {
        FxResult ar = batch_append(s, s->global_span);
        if (ar != FX_OK) return ar;
        s->global_span = NULL;
        s->uploaded = s->verified = s->cleaned = 0u;
        s->phase = FX_NOR_REDIRECT_STAGING;
        return FX_OK;
    }
    s->phase = FX_NOR_REDIRECT_READY;
    return FX_OK;
}

static FxResult commit(Session *s) {
    if (s->batch_mode || s->phase != FX_NOR_REDIRECT_READY) return FX_STATE;
    FxResult result = original_matches(s, &s->spec, NULL);
    if (result != FX_OK) return result;
    const FxPlatformIO *io = &s->owner->platform->io;
    FxNorGlobalSpan *one[1] = {s->global_span};
    result = fxi_nor_global_apply_batch(s->registry, s->port, s->allocate, s->release,
                                        io->cache, io->context, one, 1u, 1);
    if (result == FX_OK) s->phase = FX_NOR_REDIRECT_PUBLISHED;
    else if (result == FX_CLOSE) { s->phase = FX_NOR_REDIRECT_UNCERTAIN; s->error = FX_CLOSE; }
    return result;
}

static FxResult commit_batch(Session *s) {
    if (!s->batch_mode || s->phase != FX_NOR_REDIRECT_STAGING || !s->batch_count) return FX_STATE;
    const FxPlatformIO *io = &s->owner->platform->io;
    FxResult result = fxi_nor_global_apply_batch(s->registry, s->port, s->allocate, s->release,
                                                 io->cache, io->context, s->batch_spans, s->batch_count, 1);
    if (result == FX_OK) s->phase = FX_NOR_REDIRECT_PUBLISHED;
    else if (result == FX_CLOSE) { s->phase = FX_NOR_REDIRECT_UNCERTAIN; s->error = FX_CLOSE; }
    return result;
}

static FxResult restore(Session *s) {
    if (s->phase == FX_NOR_REDIRECT_UNCERTAIN) return FX_CLOSE;
    if (s->phase == FX_NOR_REDIRECT_PUBLISHED) {
        const FxPlatformIO *io = &s->owner->platform->io;
        FxNorGlobalSpan *one[1] = {s->global_span};
        FxNorGlobalSpan *const *list = s->batch_mode ? s->batch_spans : one;
        uint32_t count = s->batch_mode ? s->batch_count : 1u;
        FxResult result = fxi_nor_global_apply_batch(s->registry, s->port, s->allocate, s->release,
                                                     io->cache, io->context, list, count, 0);
        if (result == FX_OK) s->phase = FX_NOR_REDIRECT_RESTORED;
        else if (result == FX_CLOSE) { s->phase = FX_NOR_REDIRECT_UNCERTAIN; s->error = FX_CLOSE; }
        else s->error = result;
        return result;
    }
    return FX_OK;
}

static FxResult session_query_call(Session *s, uint64_t command, const FxServiceRequest *q, FxServiceReply *a) {
    if (command == FX_NOR_REDIRECT_QUERY) {
        uint32_t ops = s->port->cpu_port ? 0x3fffu : 0x21ffu;
        FxNorRedirectInfo info = {1u, sizeof(info), ops,
            FX_SERVICE_BYTES - (uint32_t)sizeof(FxNorRedirectFeed),
            FX_NOR_REDIRECT_BUDGET, atomic_load_explicit(&s->registry->used, memory_order_relaxed)};
        memcpy(a->data, &info, sizeof(info)); a->bytes = sizeof(info); return FX_OK;
    }
    if (command == FX_NOR_REDIRECT_CODE_INFO) {
        if (!s->port->cpu_port) return FX_CAPABILITY;
        FxNorCpuPort cpu = s->port->cpu_port(s->port->cpu_context);
        uint32_t cflags = FX_NOR_CODE_FLAG_BATCH;
        if (cpu.patch_ddr && cpu.is_ddr_pa) cflags |= FX_NOR_CODE_FLAG_IN_PLACE_DDR;
        if (cpu.patch_ddr && cpu.is_ddr_pa && cpu.target_live_data) cflags |= FX_NOR_CODE_FLAG_LIVE_DATA;
        FxNorRedirectCodeInfo info = {s->port->code_begin, s->port->code_end, FX_NOR_CPU_PAGE, cflags};
        memcpy(a->data, &info, sizeof(info)); a->bytes = sizeof(info); return FX_OK;
    }
    if (command == FX_NOR_REDIRECT_DESCRIBE_OVERLAY) {
        FxNorRedirectOverlayInfo info;
        FxResult r = fx_nor_redirect_describe_overlay(s->registry, &info);
        if (r != FX_OK) return r;
        memcpy(a->data, &info, sizeof(info)); a->bytes = sizeof(info); return FX_OK;
    }
    if (command == FX_NOR_REDIRECT_DESCRIBE) {
        if (q->bytes != sizeof(FxNorRedirectIndex)) return FX_ARGUMENT;
        FxNorRedirectIndex index;
        memcpy(&index, q->data, sizeof(index));
        if (index.reserved) return FX_ARGUMENT;
        FxNorRedirectDescription description;
        FxResult r = fxi_nor_describe_resource(s->port, index.value, &description);
        if (r != FX_OK) return r;
        memcpy(a->data, &description, sizeof(description)); a->bytes = sizeof(description); return FX_OK;
    }
    uint64_t hits = 0u;
    if (s->batch_mode && s->batch_spans) {
        for (uint32_t i = 0u; i < s->batch_count; ++i)
            hits += atomic_load_explicit(&s->batch_spans[i]->hits, memory_order_relaxed);
    } else if (s->global_span) {
        hits = atomic_load_explicit(&s->global_span->hits, memory_order_relaxed);
    }
    FxNorRedirectStatus status = {1u, sizeof(status), s->phase, s->uploaded, s->verified, (uint32_t)s->error, hits};
    memcpy(a->data, &status, sizeof(status)); a->bytes = sizeof(status); return FX_OK;
}

FxResult fx_nor_redirect_resource(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    uint32_t op, FxPlatformOwner *owner, uint64_t token, uint64_t *cookie,
    const FxServiceRequest *q, FxServiceReply *a) {
    if (!registry || !port || !port->window || !port->describe || !owner || !cookie) return FX_ARGUMENT;
    if (op == FX_RESOURCE_AUTO_APPLY) return fxi_nor_auto_apply_module(registry, port, owner, cookie);
    if (op == FX_RESOURCE_AUTO_RESTORE) return fxi_nor_auto_restore_module(registry, port, owner, cookie);
    if (op == FX_RESOURCE_ATTACH) {
        uintptr_t alloc = fxi_nor_find_function(owner, "rtos.memory.allocate");
        uintptr_t free_fn = fxi_nor_find_function(owner, "rtos.memory.release");
        if (!alloc || !free_fn || !owner->platform || !owner->platform->io.cache) return FX_CAPABILITY;
        Session setup = {.registry = registry, .allocate = (void *(*)(uint32_t, uint32_t))alloc,
                         .release = (void (*)(void *))free_fn};
        Session *s = session_alloc(&setup, (uint32_t)sizeof(*s));
        if (!s) return FX_BUDGET;
        memset(s, 0, sizeof(*s)); s->registry = registry; s->port = port; s->owner = owner; s->token = token;
        s->allocate = setup.allocate; s->release = (void (*)(void *))free_fn;
        *cookie = (uintptr_t)s; return FX_OK;
    }
    Session *s = (void *)(uintptr_t)*cookie;
    if (!s || s->registry != registry || s->port != port || s->owner != owner || s->token != token) return FX_STALE;
    if (op == FX_RESOURCE_PANIC) return FX_OK;
    if (op == FX_RESOURCE_DETACH) {
        FxResult restored = restore(s);
        if (restored != FX_OK) return restored;
        if (!discard(s)) return FX_BUSY;
        fxi_nor_free_budget(registry, s->release, s, (uint32_t)sizeof(*s));
        *cookie = 0u;
        return FX_OK;
    }
    if (op != FX_RESOURCE_CALL || !q || !a || q->arg[3] || q->bytes > FX_SERVICE_BYTES) return FX_ARGUMENT;
    a->bytes = 0u; uint64_t command = q->arg[2]; FxResult result;
    if (command != FX_NOR_REDIRECT_BEGIN && command != FX_NOR_REDIRECT_FEED &&
        command != FX_NOR_REDIRECT_DESCRIBE && command != FX_NOR_REDIRECT_ADD_SPAN && q->bytes)
        return FX_ARGUMENT;
    if (command == FX_NOR_REDIRECT_QUERY || command == FX_NOR_REDIRECT_CODE_INFO ||
        command == FX_NOR_REDIRECT_DESCRIBE_OVERLAY || command == FX_NOR_REDIRECT_DESCRIBE ||
        command == FX_NOR_REDIRECT_STATUS)
        return session_query_call(s, command, q, a);
    if (command == FX_NOR_REDIRECT_RESTORE) return restore(s);
    if (command == FX_NOR_REDIRECT_CANCEL) {
        if (s->phase == FX_NOR_REDIRECT_UNCERTAIN) return FX_CLOSE;
        if (s->phase == FX_NOR_REDIRECT_PUBLISHED) return FX_BUSY;
        return discard(s) ? FX_OK : FX_BUSY;
    }
    if (s->phase == FX_NOR_REDIRECT_UNCERTAIN) return FX_CLOSE;
    if (atomic_load_explicit(&owner->phase, memory_order_acquire) != FX_OWNER_RUNNING) return FX_STATE;
    if (command == FX_NOR_REDIRECT_BEGIN) result = begin_span(s, q, 0);
    else if (command == FX_NOR_REDIRECT_BEGIN_BATCH) result = begin_batch(s);
    else if (command == FX_NOR_REDIRECT_ADD_SPAN) result = begin_span(s, q, 1);
    else if (command == FX_NOR_REDIRECT_FEED) result = feed(s, q);
    else if (command == FX_NOR_REDIRECT_VERIFY) result = verify(s);
    else if (command == FX_NOR_REDIRECT_COMMIT) result = commit(s);
    else if (command == FX_NOR_REDIRECT_COMMIT_BATCH) result = commit_batch(s);
    else return FX_CAPABILITY;
    if (result == FX_INTEGRITY || result == FX_IO || result == FX_CLOSE ||
        (command == FX_NOR_REDIRECT_VERIFY && result != FX_OK && result != FX_BUSY)) {
        s->error = result;
        if (s->phase != FX_NOR_REDIRECT_UNCERTAIN)
            s->phase = (result == FX_CLOSE) ? FX_NOR_REDIRECT_UNCERTAIN : FX_NOR_REDIRECT_FAILED;
    }
    return result;
}
