#include "internal/nor_redirect_internal.h"
#include "fenestra_machine.h"

#if defined(__aarch64__)
static inline uint64_t nor_ctr(void) { uint64_t c; __asm__ volatile("mrs %0, ctr_el0" : "=r"(c)); return c; }
void fxi_nor_yield(void) { __asm__ volatile("yield" ::: "memory"); }
void fxi_nor_dc_cvac_range(uintptr_t addr, uint32_t bytes) {
    if (!bytes) return;
    uintptr_t line = (uintptr_t)4u << ((nor_ctr() >> 16u) & 15u);
    for (uintptr_t at = addr & ~(line - 1u); at < addr + bytes; at += line)
        __asm__ volatile("dc cvac, %0" :: "r"(at) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}
void fxi_nor_dc_civac_range(uintptr_t addr, uint32_t bytes) {
    if (!bytes) return;
    uintptr_t line = (uintptr_t)4u << ((nor_ctr() >> 16u) & 15u);
    for (uintptr_t at = addr & ~(line - 1u); at < addr + bytes; at += line)
        __asm__ volatile("dc civac, %0" :: "r"(at) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}
#else
void fxi_nor_yield(void) {}
void fxi_nor_dc_cvac_range(uintptr_t addr, uint32_t bytes) { (void)addr; (void)bytes; }
void fxi_nor_dc_civac_range(uintptr_t addr, uint32_t bytes) { (void)addr; (void)bytes; }
#endif

void fxi_nor_retire_push(FxNorRedirectRegistry *r, FxNorRetired *node) {
    node->retired_next = r->retired;
    r->retired = node;
}

void fxi_nor_retire_drain_if_quiesced(FxNorRedirectRegistry *r) {
    if (atomic_load_explicit(&r->active_copiers, memory_order_seq_cst) != 0u) return;
    FxNorRetired *rt = r->retired;
    r->retired = NULL;
    while (rt) {
        FxNorRetired *next = rt->retired_next;
        fxi_nor_free_budget(r, rt->free_fn, rt, rt->alloc_bytes);
        rt = next;
    }
}

uint32_t fx_nor_redirect_copy_submit(FxNorRedirectRegistry *r, const FxNorCopySubmitPort *p,
    uint32_t channel, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
    return fxi_nor_dma_copy_submit(r, p, channel, dst, src, bytes, desc,
                                   fxi_nor_dc_civac_range, fxi_nor_dc_cvac_range);
}

static FxResult read_ddr_original_byte_range(FxNorRedirectRegistry *r, uint64_t va,
    uint64_t expected_pa, uint8_t *out, uint32_t bytes) {
    uint32_t done = 0u;
    while (done < bytes) {
        uint64_t at = va + done;
        FxNorGlobalSpan *hit = NULL;
        FxNorDdrMeta *meta = NULL;
        FxResult status = FX_OK;
        fxi_nor_reader_enter(r);
        for (FxNorGlobalSpan *sp = atomic_load_explicit(&r->global_spans, memory_order_seq_cst);
             sp; sp = atomic_load_explicit(&sp->next, memory_order_seq_cst)) {
            uint32_t st = atomic_load_explicit(&sp->enabled, memory_order_seq_cst);
            if (st == FXI_SPAN_UNCERTAIN && fxi_nor_range_overlaps(at, bytes - done, sp->va, sp->bytes)) {
                status = FX_STATE;
                break;
            }
            if (st != FXI_SPAN_LIVE || at < sp->va || at >= sp->va + sp->bytes) continue;
            FxNorDdrMeta *m = atomic_load_explicit(&sp->ddr_meta, memory_order_seq_cst);
            if (m && m->orig_bytes && m->page_count) { hit = sp; meta = m; break; }
        }
        uint32_t step = 0u;
        if (status == FX_OK && (!hit || !meta)) status = FX_STATE;
        if (status == FX_OK) {
            uint64_t span_first_page = hit->va & ~(uint64_t)(FX_NOR_CPU_PAGE - 1u);
            uint64_t cur_page = at & ~(uint64_t)(FX_NOR_CPU_PAGE - 1u);
            uint64_t page_idx = (cur_page - span_first_page) / FX_NOR_CPU_PAGE;
            uint64_t exp_page_pa = (expected_pa + done) & ~(uint64_t)(FX_NOR_CPU_PAGE - 1u);
            if (page_idx >= meta->page_count || meta->page_pa[page_idx] != exp_page_pa) {
                status = FX_STATE;
            } else {
                uint32_t off_in_span = (uint32_t)(at - hit->va);
                step = hit->bytes - off_in_span;
                uint32_t page_rem = FX_NOR_CPU_PAGE - (uint32_t)(at - cur_page);
                if (step > page_rem) step = page_rem;
                if (step > bytes - done) step = bytes - done;
                memcpy(out + done, meta->orig_bytes + off_in_span, step);
            }
        }
        fxi_nor_reader_leave(r);
        if (status != FX_OK) return status;
        done += step;
    }
    return FX_OK;
}

FxResult fx_nor_redirect_read_original(FxNorRedirectRegistry *r, uint64_t va,
    uint64_t expected_pa, void *out, uint32_t bytes) {
    if (!r || !out || !bytes || va > UINT64_MAX - bytes || expected_pa > UINT64_MAX - bytes)
        return FX_ARGUMENT;
    uint32_t done = 0u;
    while (done < bytes) {
        uint64_t at = va + done, page_va = at & ~(uint64_t)(FX_NOR_CPU_PAGE - 1u);
        uint32_t page_off = (uint32_t)(at - page_va);
        uint32_t step = FX_NOR_CPU_PAGE - page_off;
        if (step > bytes - done) step = bytes - done;
        uint64_t exp_page_pa = (expected_pa + done) & ~(uint64_t)(FX_NOR_CPU_PAGE - 1u);
        FxNorShadowPage *sp = fxi_nor_shadow_find(r, page_va);
        if (sp) {
            if (atomic_load_explicit(&sp->mapped, memory_order_acquire) == FXI_PAGE_UNCERTAIN ||
                !sp->root_count || sp->orig_pa[0] != exp_page_pa)
                return FX_STATE;
            memcpy((uint8_t *)out + done, sp->orig_page + page_off, step);
        } else {
            FxResult dr = read_ddr_original_byte_range(r, at, expected_pa + done,
                                                       (uint8_t *)out + done, step);
            if (dr != FX_OK) return dr;
        }
        done += step;
    }
    return FX_OK;
}

typedef struct {
    FxNorCpuPort *cpu;
    uint64_t va;
    void *dst;
    uint32_t bytes;
} SnapshotReadCtx;

static FxResult snapshot_read_body(void *ctx) {
    SnapshotReadCtx *c = ctx;
    return c->cpu->read(c->cpu->context, c->va, c->dst, c->bytes);
}

static int try_read_ddr_orig(FxNorRedirectRegistry *r, uint64_t at, uint8_t *dst, uint32_t *step_io) {
    /* Pin active_copiers ONLY across the global_spans scan + orig_bytes copy,
     * never across blocking cpu.snapshot calls (H-09). */
    int copied = 0;
    uint32_t step = *step_io;
    fxi_nor_reader_enter(r);
    for (FxNorGlobalSpan *gs = atomic_load_explicit(&r->global_spans, memory_order_seq_cst);
         gs; gs = atomic_load_explicit(&gs->next, memory_order_seq_cst)) {
        if (atomic_load_explicit(&gs->enabled, memory_order_seq_cst) != FXI_SPAN_LIVE) continue;
        FxNorDdrMeta *m = atomic_load_explicit(&gs->ddr_meta, memory_order_seq_cst);
        if (!m || !m->orig_bytes) continue;
        if (at >= gs->va && at < gs->va + gs->bytes) {
            uint32_t off = (uint32_t)(at - gs->va);
            uint32_t take = gs->bytes - off;
            if (take > step) take = step;
            memcpy(dst, m->orig_bytes + off, take);
            step = take;
            copied = 1;
            break;
        }
        if (gs->va > at && gs->va - at < step) step = (uint32_t)(gs->va - at);
    }
    fxi_nor_reader_leave(r);
    *step_io = step;
    return copied;
}

FxResult fxi_nor_read_live_data_va(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    uint64_t va, void *dst, uint32_t bytes) {
    if (!port || !port->cpu_port || !bytes || va > UINT64_MAX - bytes) return FX_ARGUMENT;
    FxNorCpuPort cpu = port->cpu_port(port->cpu_context);
    if (!cpu.snapshot || !cpu.read) return FX_CAPABILITY;
    uint32_t done = 0u;
    while (done < bytes) {
        uint64_t at = va + done;
        uint32_t step = bytes - done;
        if (step > FX_NOR_CPU_PAGE) step = FX_NOR_CPU_PAGE;
        if (!try_read_ddr_orig(r, at, (uint8_t *)dst + done, &step)) {
            SnapshotReadCtx ctx = {&cpu, at, (uint8_t *)dst + done, step};
            FxResult sr = cpu.snapshot(cpu.context, snapshot_read_body, &ctx);
            if (sr != FX_OK) return sr;
        }
        done += step;
    }
    return FX_OK;
}

FxResult fxi_nor_read_unmodified_va(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    uint64_t va, void *dst, uint32_t bytes) {
    uint32_t done = 0u;
    FxNorCpuPort cpu = {0};
    int has_cpu = port->cpu_port != NULL;
    if (has_cpu) cpu = port->cpu_port(port->cpu_context);
    const FxNorGeometry *g = &port->window->geometry;
    while (done < bytes) {
        uint64_t at = va + done;
        if (port->bulk_read && (!has_cpu || (port->code_end > port->code_begin && at >= port->code_end))) {
            uint32_t bulk_step = bytes - done;
            if (bulk_step > FXI_NOR_VERIFY_STEP) bulk_step = FXI_NOR_VERIFY_STEP;
            if (at < g->mapped || at - g->mapped > g->bytes || bulk_step > g->bytes - (at - g->mapped))
                return FX_BOUNDS;
            uint32_t got = 0u;
            FxResult br = port->bulk_read(port->bulk_context, g->offset + (at - g->mapped),
                                          (uint8_t *)dst + done, bulk_step, &got);
            if (br != FX_OK) return br;
            if (!got) return FX_IO;
            done += got;
            continue;
        }
        uint64_t page_va = at & ~(uint64_t)(FX_NOR_CPU_PAGE - 1u);
        uint32_t page_off = (uint32_t)(at - page_va);
        uint32_t step = FX_NOR_CPU_PAGE - page_off;
        if (step > bytes - done) step = bytes - done;
        FxNorShadowPage *sp = fxi_nor_shadow_find(r, page_va);
        if (sp) {
            memcpy((uint8_t *)dst + done, sp->orig_page + page_off, step);
        } else if (!try_read_ddr_orig(r, at, (uint8_t *)dst + done, &step)) {
            if (has_cpu && port->code_end > port->code_begin &&
                at >= port->code_begin && at < port->code_end && step <= port->code_end - at) {
                SnapshotReadCtx ctx = {&cpu, at, (uint8_t *)dst + done, step};
                FxResult sr = cpu.snapshot(cpu.context, snapshot_read_body, &ctx);
                if (sr != FX_OK) return sr;
            } else {
                if (at < g->mapped || at - g->mapped > g->bytes || step > g->bytes - (at - g->mapped))
                    return FX_BOUNDS;
                uint32_t got = 0u;
                FxResult wr = fx_nor_window_read((void *)port->window, g->offset + (at - g->mapped),
                                                 (uint8_t *)dst + done, step, &got);
                if (wr != FX_OK) return wr;
                if (!got) return FX_IO;
                step = got;
            }
        }
        done += step;
    }
    return FX_OK;
}

FxResult fxi_nor_read_unmodified_va_retry(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    uint64_t va, void *dst, uint32_t bytes, uint32_t kind) {
    uint32_t done = 0u;
    while (done < bytes) {
        uint32_t step = bytes - done;
        if (step > FXI_NOR_VERIFY_STEP) step = FXI_NOR_VERIFY_STEP;
        FxResult sr = FX_BUSY;
        for (uint32_t tries = 0u; tries < 256u && sr == FX_BUSY; ++tries) {
            if (tries) fxi_nor_yield();
            sr = (kind == FXI_NOR_SPAN_LIVE_DATA)
                ? fxi_nor_read_live_data_va(r, port, va + done, (uint8_t *)dst + done, step)
                : fxi_nor_read_unmodified_va(r, port, va + done, (uint8_t *)dst + done, step);
        }
        if (sr != FX_OK) return sr;
        done += step;
    }
    return FX_OK;
}

typedef struct { FxNorCpuPort *cpu; FxNorShadowPage *sp; } ShadowSnapCtx;

static FxResult shadow_snap_body(void *ctx) {
    ShadowSnapCtx *c = ctx;
    FxNorCpuPort *cpu = c->cpu;
    FxNorShadowPage *sp = c->sp;
    uint32_t count = 0u;
    FxResult r = cpu->roots(cpu->context, sp->roots, FX_NOR_CPU_MAX_ROOTS, &count);
    if (r != FX_OK || !count || count > FX_NOR_CPU_MAX_ROOTS) return r == FX_OK ? FX_STATE : r;
    sp->root_count = count;
    sp->has_orig_pte = 1u;
    for (uint32_t i = 0u; i < count; ++i) {
        r = cpu->query(cpu->context, sp->roots[i], sp->va, &sp->orig_pa[i], &sp->orig_attr[i]);
        if (r != FX_OK) return r;
        if (sp->orig_pa[i] & 4095u) return FX_INTEGRITY;
        if (i && sp->orig_pa[i] != sp->orig_pa[0]) return FX_STALE;
        uint64_t pte = 0u;
        if (cpu->query_pte && cpu->query_pte(cpu->context, sp->roots[i], sp->va, &pte) == FX_OK)
            sp->orig_pte[i] = pte;
        else
            sp->has_orig_pte = 0u;
    }
    return cpu->read(cpu->context, sp->va, sp->orig_page, FX_NOR_CPU_PAGE);
}

FxResult fxi_nor_shadow_ensure(FxNorRedirectRegistry *r, FxNorCpuPort *cpu,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    uint64_t page_va, FxNorShadowPage **out) {
    FxNorShadowPage *sp = fxi_nor_shadow_find(r, page_va);
    if (sp) {
        if (atomic_load_explicit(&sp->mapped, memory_order_acquire) == FXI_PAGE_UNCERTAIN) return FX_CLOSE;
        *out = sp;
        return FX_OK;
    }
    sp = fxi_nor_alloc_budget(r, alloc_fn, free_fn, (uint32_t)sizeof(*sp));
    if (!sp) return FX_BUDGET;
    memset(sp, 0, sizeof(*sp));
    sp->va = page_va;
    ShadowSnapCtx ctx = {cpu, sp};
    FxResult sr = cpu->snapshot(cpu->context, shadow_snap_body, &ctx);
    if (sr != FX_OK) { fxi_nor_free_budget(r, free_fn, sp, (uint32_t)sizeof(*sp)); return sr; }
    sp->active_pa = sp->orig_pa[0];
    atomic_store_explicit(&sp->mapped, FXI_PAGE_ORIGINAL, memory_order_relaxed);
    uint32_t b = fxi_nor_page_bucket(page_va);
    sp->next = atomic_load_explicit(&r->shadow_head[b], memory_order_relaxed);
    atomic_store_explicit(&r->shadow_head[b], sp, memory_order_release);
    *out = sp;
    return FX_OK;
}

typedef struct {
    FxNorCpuPort *cpu;
    uint64_t va;
    uint32_t bytes;
    FxNorDdrMeta *meta;
    int all_ddr;
} DdrSnapCtx;

static FxResult ddr_snap_body(void *ctx) {
    DdrSnapCtx *c = ctx;
    FxNorCpuPort *cpu = c->cpu;
    FxNorDdrMeta *m = c->meta;
    c->all_ddr = 0;
    uint32_t count = 0u;
    FxResult r = cpu->roots(cpu->context, m->roots, FX_NOR_CPU_MAX_ROOTS, &count);
    if (r != FX_OK || !count || count > FX_NOR_CPU_MAX_ROOTS) return r == FX_OK ? FX_STATE : r;
    m->root_count = count;
    uint64_t first = c->va & ~UINT64_C(4095);
    for (uint32_t p = 0u; p < m->page_count; ++p) {
        uint64_t pva = first + (uint64_t)p * FX_NOR_CPU_PAGE, base_pa = 0u;
        for (uint32_t rt = 0u; rt < count; ++rt) {
            uint64_t pa = 0u; uint32_t attr = 0u;
            r = cpu->query(cpu->context, m->roots[rt], pva, &pa, &attr);
            if (r != FX_OK) return r;
            if (pa & 4095u) return FX_INTEGRITY;
            if (rt == 0u) base_pa = pa;
            else if (pa != base_pa) return FX_STALE;
        }
        if (!cpu->is_ddr_pa(cpu->context, base_pa, FX_NOR_CPU_PAGE)) { c->all_ddr = 0; return FX_OK; }
        m->page_pa[p] = base_pa;
    }
    r = cpu->read(cpu->context, c->va, m->orig_bytes, c->bytes);
    if (r != FX_OK) return r;
    c->all_ddr = 1;
    return FX_OK;
}

FxResult fxi_nor_ddr_snapshot_span(FxNorRedirectRegistry *r, FxNorCpuPort *cpu,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    const FxNorGlobalSpan *sp, FxNorDdrMeta **meta_out, int *is_ddr_out) {
    *meta_out = NULL;
    *is_ddr_out = 0;
    if (!cpu->is_ddr_pa || !cpu->patch_ddr) return FX_OK;
    if (sp->va > UINT64_MAX - sp->bytes - (FX_NOR_CPU_PAGE - 1u)) return FX_BOUNDS;
    uint64_t first = sp->va & ~UINT64_C(4095);
    uint64_t end = (sp->va + sp->bytes + (FX_NOR_CPU_PAGE - 1u)) & ~UINT64_C(4095);
    uint64_t pcount64 = (end - first) / FX_NOR_CPU_PAGE;
    if (!pcount64 || pcount64 > (UINT32_MAX - (uint32_t)sizeof(FxNorDdrMeta)) / (uint32_t)sizeof(uint64_t))
        return FX_BOUNDS;
    uint32_t pcount = (uint32_t)pcount64;
    uint32_t header_bytes = (uint32_t)sizeof(FxNorDdrMeta) + pcount * (uint32_t)sizeof(uint64_t);
    if (sp->bytes > UINT32_MAX - header_bytes) return FX_BOUNDS;
    uint32_t total = header_bytes + sp->bytes;
    FxNorDdrMeta *meta = fxi_nor_alloc_budget(r, alloc_fn, free_fn, total);
    if (!meta) return FX_BUDGET;
    memset(meta, 0, header_bytes);
    meta->page_count = pcount;
    meta->bytes = sp->bytes;
    meta->retired.free_fn = free_fn;
    meta->retired.alloc_bytes = total;
    meta->orig_bytes = (uint8_t *)meta + header_bytes;
    DdrSnapCtx ctx = {cpu, sp->va, sp->bytes, meta, 0};
    FxResult sr = cpu->snapshot(cpu->context, ddr_snap_body, &ctx);
    if (sr != FX_OK || !ctx.all_ddr) { fxi_nor_free_budget(r, free_fn, meta, total); return sr; }
    *meta_out = meta;
    *is_ddr_out = 1;
    return FX_OK;
}

FxResult fxi_nor_clean_buffer_all(FxResult (*cache_fn)(void *, uint64_t, uint32_t, uint32_t),
    void *cache_ctx, const void *ptr, uint32_t bytes) {
    uint32_t off = 0u;
    while (off < bytes) {
        uint32_t chunk = bytes - off;
        if (chunk > FXI_NOR_CLEAN_STEP) chunk = FXI_NOR_CLEAN_STEP;
        FxResult r = FX_BUSY;
        for (uint32_t tries = 0u; tries < 256u && r == FX_BUSY; ++tries) {
            if (tries) fxi_nor_yield();
            r = cache_fn(cache_ctx, (uintptr_t)((const uint8_t *)ptr + off), chunk, FX_MACHINE_CLEAN);
        }
        if (r != FX_OK) return r;
        off += chunk;
    }
    return FX_OK;
}

static FxResult batch_map_one(FxNorCpuPort *cpu, uint64_t root, const FxNorShadowPage *sp,
                              uint32_t rt, uint64_t wanted) {
    if (cpu->map_pte && sp->has_orig_pte)
        return cpu->map_pte(cpu->context, root, sp->va, wanted, sp->orig_pte[rt]);
    return cpu->map(cpu->context, root, sp->va, wanted, sp->orig_attr[rt]);
}

static FxResult batch_rollback_entry(FxNorCpuPort *cpu, uint64_t root, const FxNorShadowPage *sp,
                                     uint32_t rt, uint64_t wanted) {
    uint64_t pa = 0u; uint32_t cur_attr = 0u;
    FxResult q = cpu->query(cpu->context, root, sp->va, &pa, &cur_attr);
    if (q == FX_OK) {
        if (pa == wanted && cur_attr == sp->orig_attr[rt]) return FX_OK;
        FxResult r = cpu->unmap(cpu->context, root, sp->va);
        if (r != FX_OK) return r;
        r = cpu->sync(cpu->context, 0u, 0u, 0u);
        return r == FX_OK ? batch_map_one(cpu, root, sp, rt, wanted) : r;
    }
    if (q == FX_EMPTY) {
        FxResult s = cpu->sync(cpu->context, 0u, 0u, 0u);
        return s == FX_OK ? batch_map_one(cpu, root, sp, rt, wanted) : s;
    }
    return q;
}

static FxResult verify_ddr_span_unchanged(FxNorCpuPort *cpu, uint64_t va,
                                          const uint8_t *expected, uint32_t bytes) {
    uint8_t chunk[256];
    uint32_t done = 0u;
    while (done < bytes) {
        uint32_t step = bytes - done;
        if (step > (uint32_t)sizeof(chunk)) step = (uint32_t)sizeof(chunk);
        FxResult r = cpu->read(cpu->context, va + done, chunk, step);
        if (r != FX_OK) return r;
        if (memcmp(chunk, expected + done, step) != 0) return FX_INTEGRITY;
        done += step;
    }
    return FX_OK;
}

static FxResult patch_ddr_span(FxNorCpuPort *cpu, uint64_t va, const FxNorDdrMeta *meta,
                               const uint8_t *src, uint32_t bytes, uint32_t *done_out) {
    uint64_t first = va & ~UINT64_C(4095);
    uint32_t done = 0u;
    while (done < bytes) {
        uint64_t at = va + done, page_va = at & ~UINT64_C(4095);
        uint32_t page_off = (uint32_t)(at - page_va);
        uint64_t pidx = (page_va - first) / FX_NOR_CPU_PAGE;
        if (pidx >= meta->page_count) { if (done_out) *done_out = done; return FX_BOUNDS; }
        uint32_t step = FX_NOR_CPU_PAGE - page_off;
        if (step > bytes - done) step = bytes - done;
        FxResult pr = cpu->patch_ddr(cpu->context, at, meta->page_pa[pidx] + page_off, src + done, step);
        if (pr != FX_OK) { if (done_out) *done_out = done; return pr; }
        done += step;
    }
    if (done_out) *done_out = done;
    return FX_OK;
}

static FxResult batch_tx_verify_roots(FxNorBatchTxCtx *c, uint64_t live_roots[FX_NOR_CPU_MAX_ROOTS],
                                      uint32_t *live_count_out) {
    FxNorCpuPort *cpu = c->cpu;
    uint32_t live_count = 0u;
    FxResult r = cpu->roots(cpu->context, live_roots, FX_NOR_CPU_MAX_ROOTS, &live_count);
    if (r != FX_OK || !live_count || live_count > FX_NOR_CPU_MAX_ROOTS) return r == FX_BUSY ? FX_BUSY : FX_STALE;
    for (uint32_t i = 0u; i < c->count; ++i) {
        FxNorShadowPage *sp = c->plans[i].sp;
        if (sp->root_count != live_count) return FX_STALE;
        for (uint32_t rt = 0u; rt < live_count; ++rt)
            if (sp->roots[rt] != live_roots[rt]) return FX_STALE;
        c->plans[i].touched_mask = 0u;
    }
    for (uint32_t d = 0u; d < c->ddr_count; ++d) {
        FxNorDdrMeta *m = c->ddr_plans[d].meta;
        if (!m || m->root_count != live_count) return FX_STALE;
        for (uint32_t rt = 0u; rt < live_count; ++rt)
            if (m->roots[rt] != live_roots[rt]) return FX_STALE;
        uint64_t first = c->ddr_plans[d].sp->va & ~UINT64_C(4095);
        for (uint32_t p = 0u; p < m->page_count; ++p) {
            uint64_t pva = first + (uint64_t)p * FX_NOR_CPU_PAGE;
            for (uint32_t rt = 0u; rt < live_count; ++rt) {
                uint64_t pa = 0u; uint32_t attr = 0u;
                r = cpu->query(cpu->context, live_roots[rt], pva, &pa, &attr);
                if (r != FX_OK || pa != m->page_pa[p]) return FX_STALE;
            }
        }
        c->ddr_plans[d].patched_bytes = 0u;
    }
    *live_count_out = live_count;
    return FX_OK;
}

static FxResult batch_tx_preflight(FxNorBatchTxCtx *c, const uint64_t *live_roots,
                                   uint32_t live_count, uint32_t *need_any_out) {
    FxNorCpuPort *cpu = c->cpu;
    if (c->count && cpu->free_tables) {
        uint64_t new_blocks = 0u;
        for (uint32_t i = 0u; i < c->count; ++i) {
            FxNorShadowPage *sp = c->plans[i].sp;
            if (c->plans[i].target_mapped != FXI_PAGE_SHADOW ||
                atomic_load_explicit(&sp->mapped, memory_order_relaxed) == FXI_PAGE_SHADOW)
                continue;
            uint64_t blk = sp->va >> 21u;
            int dup = 0;
            for (uint32_t j = 0u; j < i; ++j)
                if (c->plans[j].target_mapped == FXI_PAGE_SHADOW &&
                    atomic_load_explicit(&c->plans[j].sp->mapped, memory_order_relaxed) != FXI_PAGE_SHADOW &&
                    (c->plans[j].sp->va >> 21u) == blk) { dup = 1; break; }
            if (!dup && !fxi_nor_block_already_split(c->registry, c->code_begin, sp->va)) ++new_blocks;
        }
        if (new_blocks && (uint64_t)cpu->free_tables(cpu->context) < new_blocks * (uint64_t)live_count)
            return FX_BUDGET;
    }
    uint32_t need_any = 0u;
    for (uint32_t rt = 0u; rt < live_count; ++rt) {
        for (uint32_t i = 0u; i < c->count; ++i) {
            FxNorShadowPage *sp = c->plans[i].sp;
            uint64_t expected_pa = atomic_load_explicit(&sp->mapped, memory_order_relaxed) == FXI_PAGE_SHADOW
                ? sp->active_pa : sp->orig_pa[rt];
            uint64_t pa = 0u; uint32_t attr = 0u;
            FxResult r = cpu->query(cpu->context, live_roots[rt], sp->va, &pa, &attr);
            if (r != FX_OK || pa != expected_pa || attr != sp->orig_attr[rt]) return FX_STALE;
            uint64_t wanted = c->plans[i].target_mapped == FXI_PAGE_SHADOW ? c->plans[i].target_pa : sp->orig_pa[rt];
            if (pa != wanted || attr != sp->orig_attr[rt]) need_any = 1u;
        }
    }
    if (c->is_commit) {
        for (uint32_t d = 0u; d < c->ddr_count; ++d) {
            FxNorGlobalSpan *sp = c->ddr_plans[d].sp;
            if (!sp->has_orig_sha) continue;
            FxResult r = verify_ddr_span_unchanged(cpu, sp->va, c->ddr_plans[d].meta->orig_bytes, sp->bytes);
            if (r != FX_OK) return r;
        }
    }
    *need_any_out = need_any;
    return FX_OK;
}

static FxResult batch_tx_apply_shadow(FxNorBatchTxCtx *c, const uint64_t *live_roots, uint32_t live_count) {
    FxNorCpuPort *cpu = c->cpu;
    FxResult r = FX_OK;
    for (uint32_t rt = 0u; rt < live_count && r == FX_OK; ++rt) {
        for (uint32_t i = 0u; i < c->count; ++i) {
            FxNorShadowPage *sp = c->plans[i].sp;
            uint64_t wanted = c->plans[i].target_mapped == FXI_PAGE_SHADOW ? c->plans[i].target_pa : sp->orig_pa[rt];
            uint64_t pa = 0u; uint32_t attr = 0u;
            FxResult q = cpu->query(cpu->context, live_roots[rt], sp->va, &pa, &attr);
            if (q == FX_EMPTY) { c->plans[i].touched_mask |= (1u << rt); continue; }
            if (q != FX_OK) { r = q; break; }
            if (pa == wanted && attr == sp->orig_attr[rt]) continue;
            c->plans[i].touched_mask |= (1u << rt);
            r = cpu->unmap(cpu->context, live_roots[rt], sp->va);
            if (r != FX_OK) break;
        }
    }
    if (r == FX_OK) r = cpu->sync(cpu->context, 0u, 0u, 0u);
    for (uint32_t rt = 0u; rt < live_count && r == FX_OK; ++rt) {
        for (uint32_t i = 0u; i < c->count; ++i) {
            if (!(c->plans[i].touched_mask & (1u << rt))) continue;
            FxNorShadowPage *sp = c->plans[i].sp;
            uint64_t wanted = c->plans[i].target_mapped == FXI_PAGE_SHADOW ? c->plans[i].target_pa : sp->orig_pa[rt];
            uint64_t pa = 0u; uint32_t attr = 0u;
            FxResult q = cpu->query(cpu->context, live_roots[rt], sp->va, &pa, &attr);
            if (q == FX_OK && pa == wanted && attr == sp->orig_attr[rt]) continue;
            if (q != FX_EMPTY) { r = q == FX_OK ? FX_STALE : q; break; }
            r = batch_map_one(cpu, live_roots[rt], sp, rt, wanted);
            if (r != FX_OK) break;
        }
    }
    return r;
}

static FxResult batch_tx_rollback(FxNorBatchTxCtx *c, const uint64_t *live_roots, uint32_t live_count) {
    FxNorCpuPort *cpu = c->cpu;
    FxResult rb_err = FX_OK;
    for (uint32_t d = c->ddr_count; d > 0u; --d) {
        FxNorDdrPlan *dp = &c->ddr_plans[d - 1u];
        if (!dp->patched_bytes) continue;
        const uint8_t *prev = c->is_commit ? dp->meta->orig_bytes : dp->sp->data;
        FxResult drb = patch_ddr_span(cpu, dp->sp->va, dp->meta, prev, dp->patched_bytes, NULL);
        if (drb != FX_OK && rb_err == FX_OK) rb_err = drb;
    }
    for (uint32_t rt = live_count; rt > 0u; --rt) {
        for (uint32_t i = c->count; i > 0u; --i) {
            FxNorPagePlan *pl = &c->plans[i - 1u];
            if (!(pl->touched_mask & (1u << (rt - 1u)))) continue;
            FxNorShadowPage *sp = pl->sp;
            uint64_t prev_pa = atomic_load_explicit(&sp->mapped, memory_order_relaxed) == FXI_PAGE_SHADOW
                ? sp->active_pa : sp->orig_pa[rt - 1u];
            FxResult rb = batch_rollback_entry(cpu, live_roots[rt - 1u], sp, rt - 1u, prev_pa);
            if (rb != FX_OK && rb_err == FX_OK) rb_err = rb;
        }
    }
    FxResult sy = cpu->sync(cpu->context, 0u, 0u, 1u);
    if (sy != FX_OK && rb_err == FX_OK) rb_err = sy;
    return rb_err;
}

FxResult fxi_nor_batch_tx_body(void *ctx) {
    FxNorBatchTxCtx *c = ctx;
    if (!c->count && !c->ddr_count) return FX_OK;
    uint64_t live_roots[FX_NOR_CPU_MAX_ROOTS];
    uint32_t live_count = 0u, need_any = 0u;
    FxResult r = batch_tx_verify_roots(c, live_roots, &live_count);
    if (r != FX_OK) return r;
    r = batch_tx_preflight(c, live_roots, live_count, &need_any);
    if (r != FX_OK) return r;
    if (need_any) r = batch_tx_apply_shadow(c, live_roots, live_count);
    for (uint32_t d = 0u; d < c->ddr_count && r == FX_OK; ++d) {
        FxNorGlobalSpan *sp = c->ddr_plans[d].sp;
        const FxNorDdrMeta *m = c->ddr_plans[d].meta;
        const uint8_t *src = c->is_commit ? sp->data : m->orig_bytes;
        r = patch_ddr_span(c->cpu, sp->va, m, src, sp->bytes, &c->ddr_plans[d].patched_bytes);
    }
    if (r == FX_OK) r = c->cpu->sync(c->cpu->context, 0u, 0u, 1u);
    if (r == FX_OK) {
        for (uint32_t i = 0u; i < c->count; ++i)
            if (c->plans[i].target_mapped == FXI_PAGE_SHADOW)
                fxi_nor_mark_block_split(c->registry, c->code_begin, c->plans[i].sp->va);
        return FX_OK;
    }
    return batch_tx_rollback(c, live_roots, live_count) != FX_OK ? FX_CLOSE : r;
}
