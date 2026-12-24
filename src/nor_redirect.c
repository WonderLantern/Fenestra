#include "fenestra_nor_redirect.h"
#include "fenestra_capacity.h"
#include "fenestra_memory.h"
#include "fenestra_machine.h"
#include "fenestra_port_card_shim.h"

enum { SPAN_OFF = 0u, SPAN_LIVE = 1u, SPAN_UNCERTAIN = 2u };
enum { FX_NOR_SPAN_NOR = 0u, FX_NOR_SPAN_LIVE_DATA = 1u };
enum { PAGE_ORIGINAL = 0u, PAGE_SHADOW = 1u, PAGE_UNCERTAIN = 2u };
enum { NOR_SCRATCH_BYTES = 1024u, NOR_CLEAN_STEP = 65536u, NOR_VERIFY_STEP = 65536u };
enum { NOR_MAX_RESOURCES_LIMIT = 65535u };

#if defined(__aarch64__)
static inline void nor_yield(void) { __asm__ volatile("yield" ::: "memory"); }
static inline uint64_t nor_ctr(void) { uint64_t c; __asm__ volatile("mrs %0, ctr_el0" : "=r"(c)); return c; }
static inline void nor_dc_cvac_range(uintptr_t addr, uint32_t bytes) {
    if (!bytes) return;
    uintptr_t line = (uintptr_t)4u << ((nor_ctr() >> 16u) & 15u);
    for (uintptr_t at = addr & ~(line - 1u); at < addr + bytes; at += line)
        __asm__ volatile("dc cvac, %0" :: "r"(at) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}
static inline void nor_dc_civac_range(uintptr_t addr, uint32_t bytes) {
    if (!bytes) return;
    uintptr_t line = (uintptr_t)4u << ((nor_ctr() >> 16u) & 15u);
    for (uintptr_t at = addr & ~(line - 1u); at < addr + bytes; at += line)
        __asm__ volatile("dc civac, %0" :: "r"(at) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}
#else
static inline void nor_yield(void) {}
static inline void nor_dc_cvac_range(uintptr_t addr, uint32_t bytes) { (void)addr; (void)bytes; }
static inline void nor_dc_civac_range(uintptr_t addr, uint32_t bytes) { (void)addr; (void)bytes; }
#endif

struct FxNorRetired {
    FxNorRetired *retired_next;
    void (*free_fn)(void *);
    uint32_t alloc_bytes, reserved;
};

typedef struct FxNorDdrMeta {
    FxNorRetired retired;
    uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
    uint32_t root_count, page_count, bytes, reserved;
    uint8_t *orig_bytes;
    uint64_t page_pa[];
} FxNorDdrMeta;

struct FxNorGlobalSpan {
    FxNorRetired retired;
    _Atomic(FxNorGlobalSpan *) next;
    FxPlatformOwner *owner;
    uint64_t va;
    uint32_t bytes, linked;
    _Atomic uint32_t enabled;
    uint32_t kind;
    _Atomic uint64_t hits;
    _Atomic(FxNorDdrMeta *) ddr_meta;
    uint32_t has_orig_sha, orig_pad;
    uint8_t orig_sha256[32];
    /* Cache-line relative alignment for data[] while keeping _Alignof == 8u. */
    uint8_t pad[8];
    uint8_t data[];
};
_Static_assert(offsetof(FxNorDdrMeta, retired) == 0u, "FxNorDdrMeta retired header offset");
_Static_assert(offsetof(FxNorGlobalSpan, retired) == 0u, "FxNorGlobalSpan retired header offset");
_Static_assert(_Alignof(FxNorGlobalSpan) == 8u, "FxNorGlobalSpan matches 8-byte allocator");
_Static_assert(_Alignof(FxNorDdrMeta) == 8u, "FxNorDdrMeta matches 8-byte allocator");
_Static_assert((offsetof(FxNorGlobalSpan, data) & 63u) == 0u, "FxNorGlobalSpan data relative 64-byte offset");

struct FxNorShadowPage {
    FxNorShadowPage *next;
    uint64_t va;
    uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
    uint64_t orig_pa[FX_NOR_CPU_MAX_ROOTS];
    uint64_t orig_pte[FX_NOR_CPU_MAX_ROOTS];
    uint32_t orig_attr[FX_NOR_CPU_MAX_ROOTS];
    uint32_t root_count, has_orig_pte;
    _Atomic uint32_t mapped;
    uint64_t active_pa;
    uint8_t *active_raw;
    void (*active_raw_free)(void *);
    uint8_t *active_image;
    uint8_t orig_page[FX_NOR_CPU_PAGE];
};
struct FxNorResourceOverride {
    uint64_t original_cache;
    uint64_t original_rom;
    uintptr_t latched_prev;
    uint8_t *data;
    uint32_t bytes, alloc_bytes;
};
struct FxNorResourceTable {
    uint32_t capacity, alloc_bytes;
    _Atomic(FxNorResourceOverride *) slots[];
};
typedef struct {
    uint64_t va;
    uint32_t bytes, reserved;
    FxNorGlobalSpan *span;
} SpanIndexEntry;
struct FxNorSpanTable {
    FxNorRetired retired;
    uint32_t count, reserved;
    SpanIndexEntry entries[];
};
_Static_assert(offsetof(FxNorSpanTable, retired) == 0u, "FxNorSpanTable retired header offset");
_Static_assert(_Alignof(FxNorSpanTable) == 8u, "FxNorSpanTable matches 8-byte allocator");
typedef struct {
    FxNorRedirectRegistry *registry;
    const FxNorRedirectPort *port;
    FxPlatformOwner *owner;
    void *(*allocate)(uint32_t, uint32_t);
    void (*release)(void *);
    uint32_t span_count, unapplied, restored, uncertain;
    FxNorGlobalSpan *spans[];
} AutoBundle;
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

static uint32_t page_bucket(uint64_t page_va) {
    uint64_t key = (page_va >> 12) * UINT64_C(0x9e3779b97f4a7c15);
    key ^= key >> 32;
    key ^= key >> 16;
    return (uint32_t)key & (FX_NOR_SHADOW_BUCKETS - 1u);
}
static FxNorShadowPage *shadow_find(const FxNorRedirectRegistry *r, uint64_t page_va) {
    for (FxNorShadowPage *sp = atomic_load_explicit(&r->shadow_head[page_bucket(page_va)], memory_order_acquire);
         sp; sp = sp->next)
        if (sp->va == page_va) return sp;
    return NULL;
}
static int range_overlaps(uint64_t a, uint32_t an, uint64_t b, uint32_t bn) {
    return an && bn && a < b + bn && b < a + an;
}
static void nor_reader_enter(FxNorRedirectRegistry *r) {
    atomic_fetch_add_explicit(&r->active_copiers, 1u, memory_order_seq_cst);
}
static void nor_reader_leave(FxNorRedirectRegistry *r) {
    atomic_fetch_sub_explicit(&r->active_copiers, 1u, memory_order_seq_cst);
}
static FxResult read_ddr_original_byte_range(FxNorRedirectRegistry *r, uint64_t va,
    uint64_t expected_pa, uint8_t *out, uint32_t bytes) {
    uint32_t done = 0u;
    while (done < bytes) {
        uint64_t at = va + done;
        FxNorGlobalSpan *hit = NULL;
        FxNorDdrMeta *meta = NULL;
        FxResult status = FX_OK;
        nor_reader_enter(r);
        for (FxNorGlobalSpan *sp = atomic_load_explicit(&r->global_spans, memory_order_seq_cst);
             sp; sp = atomic_load_explicit(&sp->next, memory_order_seq_cst)) {
            uint32_t st = atomic_load_explicit(&sp->enabled, memory_order_seq_cst);
            if (st == SPAN_UNCERTAIN && range_overlaps(at, bytes - done, sp->va, sp->bytes)) {
                status = FX_STATE;
                break;
            }
            if (st != SPAN_LIVE) continue;
            if (at >= sp->va && at < sp->va + sp->bytes) {
                FxNorDdrMeta *m = atomic_load_explicit(&sp->ddr_meta, memory_order_seq_cst);
                if (m && m->orig_bytes && m->page_count) {
                    hit = sp;
                    meta = m;
                    break;
                }
            }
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
        nor_reader_leave(r);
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
        FxNorShadowPage *sp = shadow_find(r, page_va);
        if (sp) {
            if (atomic_load_explicit(&sp->mapped, memory_order_acquire) == PAGE_UNCERTAIN ||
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
FxResult fx_nor_redirect_describe_overlay(FxNorRedirectRegistry *r, FxNorRedirectOverlayInfo *out) {
    if (!r || !out) return FX_ARGUMENT;
    uint32_t live = 0u, ddr = 0u, shadows = 0u;
    nor_reader_enter(r);
    for (FxNorGlobalSpan *sp = atomic_load_explicit(&r->global_spans, memory_order_seq_cst);
         sp; sp = atomic_load_explicit(&sp->next, memory_order_seq_cst)) {
        if (atomic_load_explicit(&sp->enabled, memory_order_seq_cst) != SPAN_LIVE) continue;
        ++live;
        if (atomic_load_explicit(&sp->ddr_meta, memory_order_seq_cst)) ++ddr;
    }
    nor_reader_leave(r);
    for (uint32_t b = 0u; b < FX_NOR_SHADOW_BUCKETS; ++b) {
        for (FxNorShadowPage *sp = atomic_load_explicit(&r->shadow_head[b], memory_order_acquire);
             sp; sp = sp->next) {
            if (atomic_load_explicit(&sp->mapped, memory_order_acquire) == PAGE_SHADOW)
                ++shadows;
        }
    }
    *out = (FxNorRedirectOverlayInfo){
        .abi = 1u,
        .bytes = (uint32_t)sizeof(*out),
        .live_spans = live,
        .ddr_spans = ddr,
        .shadow_pages = shadows,
        .resource_overrides = atomic_load_explicit(&r->override_count, memory_order_acquire),
        .revision = atomic_load_explicit(&r->revision, memory_order_acquire),
        .used_bytes = atomic_load_explicit(&r->used, memory_order_acquire),
        .budget_bytes = FX_NOR_REDIRECT_BUDGET,
    };
    return FX_OK;
}
uintptr_t fx_nor_redirect_resolve(const FxNorRedirectRegistry *r, uint32_t resource, uintptr_t original) {
    if (!r || !original ||
        !atomic_load_explicit(&r->override_count, memory_order_relaxed))
        return original;
    FxNorResourceTable *tbl = atomic_load_explicit(&r->res_table, memory_order_acquire);
    if (!tbl || resource >= tbl->capacity) return original;
    FxNorResourceOverride *ov = atomic_load_explicit(&tbl->slots[resource], memory_order_acquire);
    /* Require exact ROM or non-zero cache address match; never hijack an alternate bank (P1-15). */
    if (ov && (original == ov->original_rom || (ov->original_cache && original == ov->original_cache)))
        return (uintptr_t)ov->data;
    return original;
}
static int enter(FxNorRedirectRegistry *r) {
    uint32_t zero = 0u;
    return atomic_compare_exchange_strong_explicit(&r->writer, &zero, 1u,
                                                   memory_order_acquire, memory_order_relaxed);
}
static void leave(FxNorRedirectRegistry *r) {
    atomic_store_explicit(&r->writer, 0u, memory_order_release);
}
static int reserve(FxNorRedirectRegistry *r, uint32_t bytes) {
    uint64_t used = atomic_load_explicit(&r->used, memory_order_relaxed);
    do {
        if (used > FX_NOR_REDIRECT_BUDGET || bytes > FX_NOR_REDIRECT_BUDGET - used) return 0;
    } while (!atomic_compare_exchange_weak_explicit(&r->used, &used, used + bytes,
                                                    memory_order_acq_rel, memory_order_relaxed));
    return 1;
}
static void *alloc_budget(FxNorRedirectRegistry *r, void *(*alloc_fn)(uint32_t, uint32_t),
                          void (*free_fn)(void *), uint32_t bytes) {
    if (!bytes || !reserve(r, bytes)) return NULL;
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
static void free_budget(FxNorRedirectRegistry *r, void (*free_fn)(void *), void *p, uint32_t bytes) {
    if (!p) return;
    free_fn(p);
    atomic_fetch_sub_explicit(&r->used, bytes, memory_order_relaxed);
}
static void *allocate(Session *s, uint32_t bytes) {
    return alloc_budget(s->registry, s->allocate, s->release, bytes);
}
static FxResult ensure_resource_table(FxNorRedirectRegistry *r,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *), uint32_t need_cap,
    FxNorResourceTable **out) {
    FxNorResourceTable *cur = atomic_load_explicit(&r->res_table, memory_order_acquire);
    if (cur && cur->capacity >= need_cap) {
        *out = cur;
        return FX_OK;
    }
    if (!need_cap || need_cap > NOR_MAX_RESOURCES_LIMIT + 1u) return FX_BOUNDS;
    uint32_t cap = need_cap < FX_NOR_MAX_RESOURCES ? FX_NOR_MAX_RESOURCES : need_cap;
    if (cap > (UINT32_MAX - (uint32_t)sizeof(FxNorResourceTable)) / (uint32_t)sizeof(void *))
        return FX_BOUNDS;
    uint32_t bytes = (uint32_t)sizeof(FxNorResourceTable) + cap * (uint32_t)sizeof(_Atomic(FxNorResourceOverride *));
    FxNorResourceTable *tbl = alloc_budget(r, alloc_fn, free_fn, bytes);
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
static FxResult describe_resource(const FxNorRedirectPort *port, uint32_t resource, FxNorRedirectDescription *out) {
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
static FxResult check_live_data_target(const FxNorRedirectPort *port, uint64_t va, uint32_t bytes) {
    if (!bytes) return FX_ARGUMENT;
    if (!port || !port->cpu_port) return FX_CAPABILITY;
    if (va > UINT64_MAX - bytes) return FX_BOUNDS;
    FxNorCpuPort cpu = port->cpu_port(port->cpu_context);
    if (!cpu.roots || !cpu.query || !cpu.read || !cpu.snapshot || !cpu.transaction ||
        !cpu.target_live_data || !cpu.patch_ddr || !cpu.is_ddr_pa)
        return FX_CAPABILITY;
    return cpu.target_live_data(cpu.context, va, bytes) == FX_OK ? FX_OK : FX_CAPABILITY;
}
static FxResult check_span_target(const FxNorRedirectPort *port, uint64_t va, uint32_t bytes) {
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
        /* DDR-aware v2 CPU ports (patch_ddr != NULL) apply exact byte-range
         * coexistence on DDR pages and 4 KiB page guards on SPI NOR pages.
         * Legacy v1 shadow-only CPU ports expect page-rounded targets. */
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
static FxResult original_matches(const Session *s, const FxNorRedirectSpec *spec, uint32_t *kind_out) {
    if (!spec->bytes || spec->caller) return FX_ARGUMENT;
    if (!s->port->cpu_port) return FX_CAPABILITY;
    if (spec->resource == FX_NOR_REDIRECT_LIVE_DATA) {
        if (spec->source_offset && spec->source_offset != spec->original_pointer) return FX_ARGUMENT;
        FxResult r = check_live_data_target(s->port, spec->original_pointer, spec->bytes);
        if (r == FX_OK && kind_out) *kind_out = FX_NOR_SPAN_LIVE_DATA;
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
    FxResult r = check_span_target(s->port, spec->original_pointer, spec->bytes);
    if (r == FX_OK && kind_out) *kind_out = FX_NOR_SPAN_NOR;
    return r;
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
static void retire_push(FxNorRedirectRegistry *r, FxNorRetired *node) {
    node->retired_next = r->retired;
    r->retired = node;
}
static void retire_drain_if_quiesced(FxNorRedirectRegistry *r) {
    if (atomic_load_explicit(&r->active_copiers, memory_order_seq_cst) != 0u) return;
    FxNorRetired *rt = r->retired;
    r->retired = NULL;
    while (rt) {
        FxNorRetired *next = rt->retired_next;
        free_budget(r, rt->free_fn, rt, rt->alloc_bytes);
        rt = next;
    }
}
static FxResult read_live_data_va(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    uint64_t va, void *dst, uint32_t bytes) {
    if (!port || !port->cpu_port || !bytes || va > UINT64_MAX - bytes) return FX_ARGUMENT;
    FxNorCpuPort cpu = port->cpu_port(port->cpu_context);
    if (!cpu.snapshot || !cpu.read) return FX_CAPABILITY;
    uint32_t done = 0u;
    while (done < bytes) {
        uint64_t at = va + done;
        uint32_t step = bytes - done;
        if (step > FX_NOR_CPU_PAGE) step = FX_NOR_CPU_PAGE;
        /* Pin active_copiers ONLY across the global_spans scan + orig_bytes copy,
         * never across blocking cpu.snapshot calls (H-09). */
        int copied = 0;
        nor_reader_enter(r);
        for (FxNorGlobalSpan *sp = atomic_load_explicit(&r->global_spans, memory_order_seq_cst);
             sp; sp = atomic_load_explicit(&sp->next, memory_order_seq_cst)) {
            if (atomic_load_explicit(&sp->enabled, memory_order_seq_cst) != SPAN_LIVE) continue;
            FxNorDdrMeta *m = atomic_load_explicit(&sp->ddr_meta, memory_order_seq_cst);
            if (!m || !m->orig_bytes) continue;
            if (at >= sp->va && at < sp->va + sp->bytes) {
                uint32_t off = (uint32_t)(at - sp->va);
                uint32_t take = sp->bytes - off;
                if (take > step) take = step;
                memcpy((uint8_t *)dst + done, m->orig_bytes + off, take);
                done += take;
                copied = 1;
                break;
            }
            if (sp->va > at && sp->va - at < step)
                step = (uint32_t)(sp->va - at);
        }
        nor_reader_leave(r);
        if (copied) continue;
        SnapshotReadCtx ctx = {&cpu, at, (uint8_t *)dst + done, step};
        FxResult sr = cpu.snapshot(cpu.context, snapshot_read_body, &ctx);
        if (sr != FX_OK) return sr;
        done += step;
    }
    return FX_OK;
}
static FxResult read_unmodified_va(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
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
            if (bulk_step > NOR_VERIFY_STEP) bulk_step = NOR_VERIFY_STEP;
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
        FxNorShadowPage *sp = shadow_find(r, page_va);
        if (sp) {
            memcpy((uint8_t *)dst + done, sp->orig_page + page_off, step);
        } else {
            /* Check if an active in-place DDR span patched [at..); if so, read its orig_bytes. */
            int from_ddr_orig = 0;
            nor_reader_enter(r);
            for (FxNorGlobalSpan *gs = atomic_load_explicit(&r->global_spans, memory_order_seq_cst);
                 gs; gs = atomic_load_explicit(&gs->next, memory_order_seq_cst)) {
                if (atomic_load_explicit(&gs->enabled, memory_order_seq_cst) != SPAN_LIVE) continue;
                FxNorDdrMeta *m = atomic_load_explicit(&gs->ddr_meta, memory_order_seq_cst);
                if (!m || !m->orig_bytes) continue;
                if (at >= gs->va && at < gs->va + gs->bytes) {
                    uint32_t off = (uint32_t)(at - gs->va);
                    uint32_t take = gs->bytes - off;
                    if (take > step) take = step;
                    memcpy((uint8_t *)dst + done, m->orig_bytes + off, take);
                    step = take;
                    from_ddr_orig = 1;
                    break;
                }
                if (gs->va > at && gs->va - at < step)
                    step = (uint32_t)(gs->va - at);
            }
            nor_reader_leave(r);
            if (!from_ddr_orig) {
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
        }
        done += step;
    }
    return FX_OK;
}
static FxResult read_unmodified_va_retry(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    uint64_t va, void *dst, uint32_t bytes, uint32_t kind) {
    uint32_t done = 0u;
    while (done < bytes) {
        uint32_t step = bytes - done;
        if (step > NOR_VERIFY_STEP) step = NOR_VERIFY_STEP;
        FxResult sr = FX_BUSY;
        for (uint32_t tries = 0u; tries < 256u && sr == FX_BUSY; ++tries) {
            if (tries) nor_yield();
            sr = (kind == FX_NOR_SPAN_LIVE_DATA)
                ? read_live_data_va(r, port, va + done, (uint8_t *)dst + done, step)
                : read_unmodified_va(r, port, va + done, (uint8_t *)dst + done, step);
        }
        if (sr != FX_OK) return sr;
        done += step;
    }
    return FX_OK;
}
typedef struct {
    FxNorCpuPort *cpu;
    FxNorShadowPage *sp;
} ShadowSnapCtx;
static FxResult shadow_snap_body(void *ctx) {
    ShadowSnapCtx *c = ctx; FxNorCpuPort *cpu = c->cpu; FxNorShadowPage *sp = c->sp;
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
        if (cpu->query_pte) {
            uint64_t pte = 0u;
            if (cpu->query_pte(cpu->context, sp->roots[i], sp->va, &pte) == FX_OK)
                sp->orig_pte[i] = pte;
            else
                sp->has_orig_pte = 0u;
        } else {
            sp->has_orig_pte = 0u;
        }
    }
    return cpu->read(cpu->context, sp->va, sp->orig_page, FX_NOR_CPU_PAGE);
}
static FxResult shadow_ensure(FxNorRedirectRegistry *r, FxNorCpuPort *cpu,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    uint64_t page_va, FxNorShadowPage **out) {
    FxNorShadowPage *sp = shadow_find(r, page_va);
    if (sp) {
        if (atomic_load_explicit(&sp->mapped, memory_order_acquire) == PAGE_UNCERTAIN) return FX_CLOSE;
        *out = sp; return FX_OK;
    }
    sp = alloc_budget(r, alloc_fn, free_fn, (uint32_t)sizeof(*sp));
    if (!sp) return FX_BUDGET;
    memset(sp, 0, sizeof(*sp)); sp->va = page_va;
    ShadowSnapCtx ctx = {cpu, sp};
    FxResult sr = cpu->snapshot(cpu->context, shadow_snap_body, &ctx);
    if (sr != FX_OK) { free_budget(r, free_fn, sp, (uint32_t)sizeof(*sp)); return sr; }
    sp->active_pa = sp->orig_pa[0];
    atomic_store_explicit(&sp->mapped, PAGE_ORIGINAL, memory_order_relaxed);
    uint32_t b = page_bucket(page_va);
    sp->next = atomic_load_explicit(&r->shadow_head[b], memory_order_relaxed);
    atomic_store_explicit(&r->shadow_head[b], sp, memory_order_release);
    *out = sp; return FX_OK;
}
typedef struct {
    FxNorCpuPort *cpu;
    uint64_t va;
    uint32_t bytes;
    FxNorDdrMeta *meta;
    int all_ddr;
} DdrSnapCtx;
static FxResult ddr_snap_body(void *ctx) {
    DdrSnapCtx *c = ctx; FxNorCpuPort *cpu = c->cpu; FxNorDdrMeta *m = c->meta;
    c->all_ddr = 0;
    uint32_t count = 0u;
    FxResult r = cpu->roots(cpu->context, m->roots, FX_NOR_CPU_MAX_ROOTS, &count);
    if (r != FX_OK || !count || count > FX_NOR_CPU_MAX_ROOTS) return r == FX_OK ? FX_STATE : r;
    m->root_count = count;
    uint64_t first = c->va & ~UINT64_C(4095);
    for (uint32_t p = 0u; p < m->page_count; ++p) {
        uint64_t pva = first + (uint64_t)p * FX_NOR_CPU_PAGE;
        uint64_t base_pa = 0u;
        for (uint32_t rt = 0u; rt < count; ++rt) {
            uint64_t pa = 0u; uint32_t attr = 0u;
            r = cpu->query(cpu->context, m->roots[rt], pva, &pa, &attr);
            if (r != FX_OK) return r;
            if (pa & 4095u) return FX_INTEGRITY;
            if (rt == 0u) base_pa = pa;
            else if (pa != base_pa) return FX_STALE;
        }
        if (!cpu->is_ddr_pa(cpu->context, base_pa, FX_NOR_CPU_PAGE)) {
            c->all_ddr = 0;
            return FX_OK;
        }
        m->page_pa[p] = base_pa;
    }
    r = cpu->read(cpu->context, c->va, m->orig_bytes, c->bytes);
    if (r != FX_OK) return r;
    c->all_ddr = 1;
    return FX_OK;
}
static FxResult ddr_snapshot_span(FxNorRedirectRegistry *r, FxNorCpuPort *cpu,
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
    FxNorDdrMeta *meta = alloc_budget(r, alloc_fn, free_fn, total);
    if (!meta) return FX_BUDGET;
    memset(meta, 0, header_bytes);
    meta->page_count = pcount;
    meta->bytes = sp->bytes;
    meta->retired.free_fn = free_fn;
    meta->retired.alloc_bytes = total;
    meta->orig_bytes = (uint8_t *)meta + header_bytes;
    DdrSnapCtx ctx = {cpu, sp->va, sp->bytes, meta, 0};
    FxResult sr = cpu->snapshot(cpu->context, ddr_snap_body, &ctx);
    if (sr != FX_OK || !ctx.all_ddr) {
        free_budget(r, free_fn, meta, total);
        return sr;
    }
    *meta_out = meta;
    *is_ddr_out = 1;
    return FX_OK;
}
static FxResult clean_buffer_all(FxResult (*cache_fn)(void *, uint64_t, uint32_t, uint32_t),
    void *cache_ctx, const void *ptr, uint32_t bytes) {
    uint32_t off = 0u;
    while (off < bytes) {
        uint32_t chunk = bytes - off;
        if (chunk > NOR_CLEAN_STEP) chunk = NOR_CLEAN_STEP;
        FxResult r = FX_BUSY;
        for (uint32_t tries = 0u; tries < 256u && r == FX_BUSY; ++tries) {
            if (tries) nor_yield();
            r = cache_fn(cache_ctx, (uintptr_t)((const uint8_t *)ptr + off), chunk, FX_MACHINE_CLEAN);
        }
        if (r != FX_OK) return r;
        off += chunk;
    }
    return FX_OK;
}
typedef struct {
    FxNorShadowPage *sp;
    uint8_t *raw_alloc;
    uint8_t *aligned_img;
    uint64_t target_pa;
    uint32_t target_mapped;
    uint32_t touched_mask;
} PagePlan;
typedef struct {
    FxNorGlobalSpan *sp;
    FxNorDdrMeta *meta;
    uint32_t patched_bytes;
} DdrPlan;
typedef struct {
    uint32_t resource_id;
    uint32_t alloc_bytes;
    uintptr_t original_cache;
    uintptr_t original_rom;
    FxNorResourceOverride *ov;
} ResPlan;
typedef struct {
    FxNorRedirectRegistry *registry;
    FxNorCpuPort *cpu;
    PagePlan *plans;
    uint32_t count;
    DdrPlan *ddr_plans;
    uint32_t ddr_count;
    int is_commit;
    uint64_t code_begin;
} BatchTxCtx;

static int block_already_split(const FxNorRedirectRegistry *r, uint64_t code_begin, uint64_t va) {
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
                atomic_load_explicit(&sp->mapped, memory_order_acquire) == PAGE_SHADOW)
                return 1;
        }
    }
    return 0;
}
static void mark_block_split(FxNorRedirectRegistry *r, uint64_t code_begin, uint64_t va) {
    if (va >= code_begin) {
        uint64_t idx = (va - code_begin) >> 21u;
        if (idx < 256u) r->split_blocks[idx >> 6u] |= (UINT64_C(1) << (idx & 63u));
    }
}
static FxResult batch_map_one(FxNorCpuPort *cpu, uint64_t root, const FxNorShadowPage *sp,
                              uint32_t rt, uint64_t wanted) {
    if (cpu->map_pte && sp->has_orig_pte)
        return cpu->map_pte(cpu->context, root, sp->va, wanted, sp->orig_pte[rt]);
    return cpu->map(cpu->context, root, sp->va, wanted, sp->orig_attr[rt]);
}
static FxResult batch_exchange(FxNorCpuPort *cpu, uint64_t root, const FxNorShadowPage *sp,
                               uint32_t rt, uint64_t pa) {
    FxResult r = cpu->unmap(cpu->context, root, sp->va);
    if (r != FX_OK) return r;
    r = cpu->sync(cpu->context, 0u, 0u, 0u);
    if (r != FX_OK) return r;
    return batch_map_one(cpu, root, sp, rt, pa);
}
static FxResult batch_rollback_entry(FxNorCpuPort *cpu, uint64_t root, const FxNorShadowPage *sp,
                                     uint32_t rt, uint64_t wanted) {
    uint64_t pa = 0u; uint32_t cur_attr = 0u;
    FxResult q = cpu->query(cpu->context, root, sp->va, &pa, &cur_attr);
    if (q == FX_OK) {
        if (pa == wanted && cur_attr == sp->orig_attr[rt]) return FX_OK;
        return batch_exchange(cpu, root, sp, rt, wanted);
    }
    if (q == FX_EMPTY) {
        FxResult s = cpu->sync(cpu->context, 0u, 0u, 0u);
        if (s != FX_OK) return s;
        return batch_map_one(cpu, root, sp, rt, wanted);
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
        uint64_t at = va + done;
        uint64_t page_va = at & ~UINT64_C(4095);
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
static FxResult batch_tx_body(void *ctx) {
    BatchTxCtx *c = ctx; FxNorCpuPort *cpu = c->cpu;
    if (!c->count && !c->ddr_count) return FX_OK;
    uint64_t live_roots[FX_NOR_CPU_MAX_ROOTS];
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
    /* Pre-check MMU L3 page-table pool capacity before splitting any 2 MiB block. */
    if (c->count && cpu->free_tables) {
        uint64_t new_blocks = 0u;
        for (uint32_t i = 0u; i < c->count; ++i) {
            FxNorShadowPage *sp = c->plans[i].sp;
            if (c->plans[i].target_mapped != PAGE_SHADOW ||
                atomic_load_explicit(&sp->mapped, memory_order_relaxed) == PAGE_SHADOW)
                continue;
            uint64_t blk = sp->va >> 21u;
            int dup = 0;
            for (uint32_t j = 0u; j < i; ++j) {
                if (c->plans[j].target_mapped == PAGE_SHADOW &&
                    atomic_load_explicit(&c->plans[j].sp->mapped, memory_order_relaxed) != PAGE_SHADOW &&
                    (c->plans[j].sp->va >> 21u) == blk) {
                    dup = 1; break;
                }
            }
            if (!dup && !block_already_split(c->registry, c->code_begin, sp->va)) ++new_blocks;
        }
        if (new_blocks && (uint64_t)cpu->free_tables(cpu->context) < new_blocks * (uint64_t)live_count)
            return FX_BUDGET;
    }
    /* Pre-verify every affected shadow (root, page) matches recorded PA + attributes. */
    uint32_t need_any = 0u;
    for (uint32_t rt = 0u; rt < live_count; ++rt)
        for (uint32_t i = 0u; i < c->count; ++i) {
            FxNorShadowPage *sp = c->plans[i].sp;
            uint64_t expected_pa = atomic_load_explicit(&sp->mapped, memory_order_relaxed) == PAGE_SHADOW
                ? sp->active_pa : sp->orig_pa[rt];
            uint64_t pa = 0u; uint32_t attr = 0u;
            r = cpu->query(cpu->context, live_roots[rt], sp->va, &pa, &attr);
            if (r != FX_OK || pa != expected_pa || attr != sp->orig_attr[rt]) return FX_STALE;
            uint64_t wanted = c->plans[i].target_mapped == PAGE_SHADOW ? c->plans[i].target_pa : sp->orig_pa[rt];
            if (pa != wanted || attr != sp->orig_attr[rt]) need_any = 1u;
        }
    /* Re-verify live DDR bytes under parked peers before any PTE/DDR mutation (R105). */
    if (c->is_commit) {
        for (uint32_t d = 0u; d < c->ddr_count; ++d) {
            FxNorGlobalSpan *sp = c->ddr_plans[d].sp;
            const FxNorDdrMeta *m = c->ddr_plans[d].meta;
            if (!sp->has_orig_sha) continue;
            r = verify_ddr_span_unchanged(cpu, sp->va, m->orig_bytes, sp->bytes);
            if (r != FX_OK) return r;
        }
    }
    /* Phase A: Shadow-page batched break-before-make (only for true SPI NOR XIP). */
    r = FX_OK;
    if (need_any) {
        for (uint32_t rt = 0u; rt < live_count && r == FX_OK; ++rt)
            for (uint32_t i = 0u; i < c->count; ++i) {
                FxNorShadowPage *sp = c->plans[i].sp;
                uint64_t wanted = c->plans[i].target_mapped == PAGE_SHADOW ? c->plans[i].target_pa : sp->orig_pa[rt];
                uint64_t pa = 0u; uint32_t attr = 0u;
                FxResult q = cpu->query(cpu->context, live_roots[rt], sp->va, &pa, &attr);
                if (q == FX_EMPTY) { c->plans[i].touched_mask |= (1u << rt); continue; }
                if (q != FX_OK) { r = q; break; }
                if (pa == wanted && attr == sp->orig_attr[rt]) continue;
                c->plans[i].touched_mask |= (1u << rt);
                r = cpu->unmap(cpu->context, live_roots[rt], sp->va);
                if (r != FX_OK) break;
            }
        if (r == FX_OK) r = cpu->sync(cpu->context, 0u, 0u, 0u);
        for (uint32_t rt = 0u; rt < live_count && r == FX_OK; ++rt)
            for (uint32_t i = 0u; i < c->count; ++i) {
                if (!(c->plans[i].touched_mask & (1u << rt))) continue;
                FxNorShadowPage *sp = c->plans[i].sp;
                uint64_t wanted = c->plans[i].target_mapped == PAGE_SHADOW ? c->plans[i].target_pa : sp->orig_pa[rt];
                uint64_t pa = 0u; uint32_t attr = 0u;
                FxResult q = cpu->query(cpu->context, live_roots[rt], sp->va, &pa, &attr);
                if (q == FX_OK && pa == wanted && attr == sp->orig_attr[rt]) continue;
                if (q != FX_EMPTY) { r = q == FX_OK ? FX_STALE : q; break; }
                r = batch_map_one(cpu, live_roots[rt], sp, rt, wanted);
                if (r != FX_OK) break;
            }
    }
    /* Phase B: In-place DDR byte patches (zero L3 splits, zero shadow pages). */
    for (uint32_t d = 0u; d < c->ddr_count && r == FX_OK; ++d) {
        FxNorGlobalSpan *sp = c->ddr_plans[d].sp;
        const FxNorDdrMeta *m = c->ddr_plans[d].meta;
        const uint8_t *src = c->is_commit ? sp->data : m->orig_bytes;
        r = patch_ddr_span(cpu, sp->va, m, src, sp->bytes, &c->ddr_plans[d].patched_bytes);
    }
    if (r == FX_OK) r = cpu->sync(cpu->context, 0u, 0u, 1u);
    if (r == FX_OK) {
        for (uint32_t i = 0u; i < c->count; ++i)
            if (c->plans[i].target_mapped == PAGE_SHADOW)
                mark_block_split(c->registry, c->code_begin, c->plans[i].sp->va);
    }
    if (r != FX_OK) {
        FxResult rb_err = FX_OK;
        for (uint32_t d = c->ddr_count; d > 0u; --d) {
            DdrPlan *dp = &c->ddr_plans[d - 1u];
            if (!dp->patched_bytes) continue;
            const uint8_t *prev = c->is_commit ? dp->meta->orig_bytes : dp->sp->data;
            FxResult drb = patch_ddr_span(cpu, dp->sp->va, dp->meta, prev, dp->patched_bytes, NULL);
            if (drb != FX_OK && rb_err == FX_OK) rb_err = drb;
        }
        for (uint32_t rt = live_count; rt > 0u; --rt)
            for (uint32_t i = c->count; i > 0u; --i) {
                PagePlan *pl = &c->plans[i - 1u];
                if (!(pl->touched_mask & (1u << (rt - 1u)))) continue;
                FxNorShadowPage *sp = pl->sp;
                uint64_t prev_pa = atomic_load_explicit(&sp->mapped, memory_order_relaxed) == PAGE_SHADOW
                    ? sp->active_pa : sp->orig_pa[rt - 1u];
                FxResult rb = batch_rollback_entry(cpu, live_roots[rt - 1u], sp, rt - 1u, prev_pa);
                if (rb != FX_OK && rb_err == FX_OK) rb_err = rb;
            }
        FxResult sy = cpu->sync(cpu->context, 0u, 0u, 1u);
        if (sy != FX_OK && rb_err == FX_OK) rb_err = sy;
        if (rb_err != FX_OK) return FX_CLOSE;
    }
    return r;
}
static int span_in_list(const FxNorGlobalSpan *target, FxNorGlobalSpan *const *list, uint32_t count) {
    for (uint32_t i = 0u; i < count; ++i)
        if (list[i] == target) return 1;
    return 0;
}
static void span_index_sift(SpanIndexEntry *items, uint32_t root, uint32_t count) {
    while (root < count / 2u) {
        uint32_t child = root * 2u + 1u;
        if (child + 1u < count && items[child].va < items[child + 1u].va) ++child;
        if (items[root].va >= items[child].va) return;
        SpanIndexEntry swap = items[root]; items[root] = items[child]; items[child] = swap;
        root = child;
    }
}
static void span_index_sort(SpanIndexEntry *items, uint32_t count) {
    for (uint32_t i = count / 2u; i > 0u; --i) span_index_sift(items, i - 1u, count);
    for (uint32_t i = count; i > 1u; --i) {
        SpanIndexEntry swap = items[0]; items[0] = items[i - 1u]; items[i - 1u] = swap;
        span_index_sift(items, 0u, i - 1u);
    }
}
static FxResult build_span_table(FxNorRedirectRegistry *r,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit, FxNorSpanTable **out) {
    *out = NULL;
    uint32_t total = 0u;
    if (is_commit) {
        for (uint32_t k = 0u; k < span_count; ++k)
            if (spans[k]->kind == FX_NOR_SPAN_NOR) ++total;
    }
    for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
         es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
        if (es->kind != FX_NOR_SPAN_NOR) continue;
        if (atomic_load_explicit(&es->enabled, memory_order_acquire) != SPAN_LIVE) continue;
        if (span_in_list(es, spans, span_count)) continue;
        if (total == UINT32_MAX) return FX_BOUNDS;
        ++total;
    }
    if (!total) return FX_OK;
    if (total > (UINT32_MAX - (uint32_t)sizeof(FxNorSpanTable)) / (uint32_t)sizeof(SpanIndexEntry))
        return FX_BOUNDS;
    uint32_t bytes = (uint32_t)sizeof(FxNorSpanTable) + total * (uint32_t)sizeof(SpanIndexEntry);
    FxNorSpanTable *tbl = alloc_budget(r, alloc_fn, free_fn, bytes);
    if (!tbl) return FX_BUDGET;
    tbl->retired.retired_next = NULL; tbl->retired.free_fn = free_fn; tbl->retired.alloc_bytes = bytes; tbl->retired.reserved = 0u; tbl->count = total;
    uint32_t idx = 0u;
    for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
         es && idx < total; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
        if (es->kind != FX_NOR_SPAN_NOR) continue;
        if (atomic_load_explicit(&es->enabled, memory_order_acquire) != SPAN_LIVE) continue;
        if (span_in_list(es, spans, span_count)) continue;
        tbl->entries[idx++] = (SpanIndexEntry){es->va, es->bytes, 0u, es};
    }
    if (is_commit) {
        for (uint32_t k = 0u; k < span_count && idx < total; ++k) {
            if (spans[k]->kind != FX_NOR_SPAN_NOR) continue;
            tbl->entries[idx++] = (SpanIndexEntry){spans[k]->va, spans[k]->bytes, 0u, spans[k]};
        }
    }
    tbl->count = idx;
    span_index_sort(tbl->entries, tbl->count);
    for (uint32_t i = 1u; i < tbl->count; ++i) {
        if (tbl->entries[i].va < tbl->entries[i - 1u].va + tbl->entries[i - 1u].bytes) {
            free_budget(r, free_fn, tbl, bytes);
            return FX_ARGUMENT;
        }
    }
    *out = tbl;
    return FX_OK;
}
static int overlay_span_into(uint64_t dst_va, uint8_t *dst, uint32_t dst_bytes, const FxNorGlobalSpan *sp) {
    if (sp->kind != FX_NOR_SPAN_NOR || !range_overlaps(dst_va, dst_bytes, sp->va, sp->bytes)) return 0;
    uint64_t lo = sp->va > dst_va ? sp->va : dst_va;
    uint64_t hi = sp->va + sp->bytes < dst_va + dst_bytes ? sp->va + sp->bytes : dst_va + dst_bytes;
    memcpy(dst + (lo - dst_va), sp->data + (lo - sp->va), (size_t)(hi - lo));
    return 1;
}
static int nor_resource_touched(const FxNorRedirectPort *port, uint32_t id,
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
        if (spans[k]->kind != FX_NOR_SPAN_NOR) continue;
        if (range_overlaps(va, info->bytes, spans[k]->va, spans[k]->bytes)) { *rom_va = va; return 1; }
    }
    return 0;
}
/* Unified commit (is_commit=1) and restore (is_commit=0) for 1..N global NOR/live-data spans.
 * - DDR-backed SOLID .text/cave & live DDR .data: byte-accurate in-place DDR patch
 * - True SPI NOR XIP: 4 KiB shadow pages backed by FxNativeL3Pool
 * - Unified DMA span table + dynamic resource cache overrides + latched slots. */
static FxResult global_apply_batch(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxResult (*cache_fn)(void *, uint64_t, uint32_t, uint32_t), void *cache_ctx,
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit) {
    if (!r || !port || !port->cpu_port || !spans || !span_count) return FX_ARGUMENT;
    if (!enter(r)) return FX_BUSY;
    FxNorCpuPort cpu = port->cpu_port(port->cpu_context);
    FxResult result = FX_OK;

    /* 1. Validate targets, disjointness, and uncertainty. */
    uint32_t max_pages = 0u;
    for (uint32_t k = 0u; k < span_count; ++k) {
        const FxNorGlobalSpan *ns = spans[k];
        if (is_commit) {
            result = (ns->kind == FX_NOR_SPAN_LIVE_DATA)
                ? check_live_data_target(port, ns->va, ns->bytes)
                : check_span_target(port, ns->va, ns->bytes);
            if (result != FX_OK) { leave(r); return result; }
            for (uint32_t j = 0u; j < k; ++j)
                if (range_overlaps(ns->va, ns->bytes, spans[j]->va, spans[j]->bytes)) {
                    leave(r); return FX_ARGUMENT;
                }
            for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
                 es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
                uint32_t st = atomic_load_explicit(&es->enabled, memory_order_acquire);
                if (st == SPAN_UNCERTAIN) {
                    if (es->kind == FX_NOR_SPAN_NOR && ns->kind == FX_NOR_SPAN_NOR &&
                        es->va < port->code_end && ns->va < port->code_end &&
                        !atomic_load_explicit(&es->ddr_meta, memory_order_acquire)) {
                        uint64_t ef = es->va & ~UINT64_C(4095), ee = (es->va + es->bytes + 4095u) & ~UINT64_C(4095);
                        uint64_t nf = ns->va & ~UINT64_C(4095), ne = (ns->va + ns->bytes + 4095u) & ~UINT64_C(4095);
                        if (ef < ne && nf < ee) { leave(r); return FX_BUSY; }
                    } else if (range_overlaps(ns->va, ns->bytes, es->va, es->bytes)) {
                        leave(r); return FX_BUSY;
                    }
                } else if (st == SPAN_LIVE && range_overlaps(ns->va, ns->bytes, es->va, es->bytes)) {
                    leave(r); return FX_BUSY;
                }
            }
        }
        if (ns->kind == FX_NOR_SPAN_NOR && ns->va < port->code_end) {
            uint64_t first = ns->va & ~UINT64_C(4095), end = (ns->va + ns->bytes + 4095u) & ~UINT64_C(4095);
            uint64_t pcount = (end - first) / FX_NOR_CPU_PAGE;
            if (pcount > UINT32_MAX - max_pages) { leave(r); return FX_BOUNDS; }
            max_pages += (uint32_t)pcount;
        }
    }
    if (max_pages > UINT32_MAX / (uint32_t)sizeof(PagePlan) ||
        span_count > UINT32_MAX / (uint32_t)sizeof(DdrPlan)) {
        leave(r); return FX_BOUNDS;
    }

    DdrPlan *ddr_plans = NULL;
    uint32_t ddr_plans_bytes = span_count * (uint32_t)sizeof(DdrPlan);
    uint32_t ddr_count = 0u;
    ddr_plans = alloc_budget(r, alloc_fn, free_fn, ddr_plans_bytes);
    if (!ddr_plans) { leave(r); return FX_BUDGET; }
    memset(ddr_plans, 0, ddr_plans_bytes);

    PagePlan *plans = NULL;
    uint32_t plans_bytes = max_pages * (uint32_t)sizeof(PagePlan);
    if (max_pages) {
        plans = alloc_budget(r, alloc_fn, free_fn, plans_bytes);
        if (!plans) {
            free_budget(r, free_fn, ddr_plans, ddr_plans_bytes);
            leave(r); return FX_BUDGET;
        }
        memset(plans, 0, plans_bytes);
    }

    /* 2. Classify each span into in-place DDR vs true SPI NOR shadow pages. */
    uint32_t page_count = 0u;
    for (uint32_t k = 0u; k < span_count && result == FX_OK; ++k) {
        FxNorGlobalSpan *sp = spans[k];
        if (!is_commit) {
            FxNorDdrMeta *existing = atomic_load_explicit(&sp->ddr_meta, memory_order_acquire);
            if (existing) {
                ddr_plans[ddr_count++] = (DdrPlan){sp, existing, 0u};
                continue;
            }
            if (sp->kind == FX_NOR_SPAN_LIVE_DATA) { result = FX_STATE; break; }
            if (sp->va >= port->code_end) continue;
        } else {
            if (sp->kind == FX_NOR_SPAN_LIVE_DATA) {
                FxNorDdrMeta *meta = NULL; int is_ddr = 0;
                result = ddr_snapshot_span(r, &cpu, alloc_fn, free_fn, sp, &meta, &is_ddr);
                if (result == FX_OK && !is_ddr) result = FX_CAPABILITY;
                if (result == FX_OK && sp->has_orig_sha) {
                    uint8_t snap_digest[32];
                    fx_sha256(meta->orig_bytes, sp->bytes, snap_digest);
                    if (memcmp(snap_digest, sp->orig_sha256, 32u) != 0) {
                        free_budget(r, free_fn, meta, meta->retired.alloc_bytes);
                        meta = NULL;
                        result = FX_INTEGRITY;
                    }
                }
                if (result == FX_OK) ddr_plans[ddr_count++] = (DdrPlan){sp, meta, 0u};
                continue;
            }
            if (sp->va >= port->code_end) continue;
            if (cpu.is_ddr_pa && cpu.patch_ddr) {
                FxNorDdrMeta *meta = NULL; int is_ddr = 0;
                result = ddr_snapshot_span(r, &cpu, alloc_fn, free_fn, sp, &meta, &is_ddr);
                if (result != FX_OK) break;
                if (is_ddr) {
                    if (sp->has_orig_sha) {
                        uint8_t snap_digest[32];
                        fx_sha256(meta->orig_bytes, sp->bytes, snap_digest);
                        if (memcmp(snap_digest, sp->orig_sha256, 32u) != 0) {
                            free_budget(r, free_fn, meta, meta->retired.alloc_bytes);
                            result = FX_INTEGRITY;
                            break;
                        }
                    }
                    ddr_plans[ddr_count++] = (DdrPlan){sp, meta, 0u};
                    continue;
                }
            }
        }
        /* True SPI NOR XIP page(s): collect unique 4 KiB shadow pages. */
        uint64_t first = sp->va & ~UINT64_C(4095);
        uint64_t end = (sp->va + sp->bytes + 4095u) & ~UINT64_C(4095);
        for (uint64_t pva = first; pva < end; pva += FX_NOR_CPU_PAGE) {
            int exists = 0;
            for (uint32_t i = 0u; i < page_count; ++i)
                if (plans[i].sp->va == pva) { exists = 1; break; }
            if (exists) continue;
            FxNorShadowPage *sh = NULL;
            result = shadow_ensure(r, &cpu, alloc_fn, free_fn, pva, &sh);
            if (result != FX_OK) break;
            if (atomic_load_explicit(&sh->mapped, memory_order_acquire) == PAGE_UNCERTAIN) {
                result = is_commit ? FX_BUSY : FX_CLOSE; break;
            }
            plans[page_count++].sp = sh;
        }
    }

    /* 3. Compose fresh 4 KiB shadow pages for true SPI NOR XIP pages. */
    uint32_t shadow_alloc_size = FX_NOR_CPU_PAGE + (FX_NOR_CPU_PAGE - 1u);
    for (uint32_t i = 0u; i < page_count && result == FX_OK; ++i) {
        FxNorShadowPage *sp = plans[i].sp;
        int has_live = is_commit;
        if (!has_live) {
            for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
                 es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
                if (es->kind != FX_NOR_SPAN_NOR) continue;
                if (atomic_load_explicit(&es->enabled, memory_order_acquire) != SPAN_LIVE) continue;
                if (atomic_load_explicit(&es->ddr_meta, memory_order_acquire)) continue;
                if (span_in_list(es, spans, span_count)) continue;
                if (range_overlaps(sp->va, FX_NOR_CPU_PAGE, es->va, es->bytes)) { has_live = 1; break; }
            }
        }
        if (!has_live) {
            plans[i].target_mapped = PAGE_ORIGINAL;
            plans[i].target_pa = sp->orig_pa[0];
            continue;
        }
        uint8_t *raw = alloc_budget(r, alloc_fn, free_fn, shadow_alloc_size);
        if (!raw) { result = FX_BUDGET; break; }
        uint8_t *img = (uint8_t *)(((uintptr_t)raw + (FX_NOR_CPU_PAGE - 1u)) & ~(uintptr_t)(FX_NOR_CPU_PAGE - 1u));
        memcpy(img, sp->orig_page, FX_NOR_CPU_PAGE);
        for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
             es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
            if (atomic_load_explicit(&es->enabled, memory_order_acquire) != SPAN_LIVE) continue;
            if (!is_commit && span_in_list(es, spans, span_count)) continue;
            (void)overlay_span_into(sp->va, img, FX_NOR_CPU_PAGE, es);
        }
        if (is_commit) {
            for (uint32_t k = 0u; k < span_count; ++k)
                (void)overlay_span_into(sp->va, img, FX_NOR_CPU_PAGE, spans[k]);
        }
        result = cpu.sync(cpu.context, (uintptr_t)img, FX_NOR_CPU_PAGE, 0u);
        uint64_t new_pa = 0u;
        if (result == FX_OK) result = cpu.physical(cpu.context, (uintptr_t)img, &new_pa);
        if (result == FX_OK && (new_pa & 4095u)) result = FX_INTEGRITY;
        plans[i].raw_alloc = raw; plans[i].aligned_img = img;
        plans[i].target_pa = new_pa; plans[i].target_mapped = PAGE_SHADOW;
    }

    /* 3b. Pre-allocate self-managed DDR L3 page tables OUTSIDE spinlock/IRQ-off (SL-06). */
    if (result == FX_OK && page_count && cpu.prepare_tables) {
        uint64_t new_blocks = 0u;
        uint32_t max_roots = 1u;
        for (uint32_t i = 0u; i < page_count; ++i) {
            FxNorShadowPage *sp = plans[i].sp;
            if (sp->root_count > max_roots) max_roots = sp->root_count;
            if (plans[i].target_mapped != PAGE_SHADOW ||
                atomic_load_explicit(&sp->mapped, memory_order_relaxed) == PAGE_SHADOW)
                continue;
            uint64_t blk = sp->va >> 21u;
            int dup = 0;
            for (uint32_t j = 0u; j < i; ++j) {
                if (plans[j].target_mapped == PAGE_SHADOW &&
                    atomic_load_explicit(&plans[j].sp->mapped, memory_order_relaxed) != PAGE_SHADOW &&
                    (plans[j].sp->va >> 21u) == blk) { dup = 1; break; }
            }
            if (!dup && !block_already_split(r, port->code_begin, sp->va)) ++new_blocks;
        }
        if (new_blocks) {
            uint64_t need = new_blocks * (uint64_t)max_roots * 2u;
            if (need > UINT32_MAX) result = FX_BUDGET;
            else result = cpu.prepare_tables(cpu.context, (uint32_t)need, alloc_fn, free_fn);
        }
    }

    /* 4. Pre-build materialized resource cache overrides for affected SOLID/SNOR_USER resources. */
    ResPlan *res_plans = NULL;
    FxNorResourceTable *res_tbl = NULL;
    uint32_t res_count = 0u, res_cap = 0u, res_plans_bytes = 0u;
    if (result == FX_OK && port->describe) {
        uint32_t limit = port->max_resource < NOR_MAX_RESOURCES_LIMIT
            ? port->max_resource + 1u : NOR_MAX_RESOURCES_LIMIT + 1u;
        for (uint32_t id = 0u; id < limit; ++id) {
            FxNorResourceInfo info; uint64_t rom_va = 0u;
            if (nor_resource_touched(port, id, spans, span_count, &info, &rom_va)) ++res_cap;
        }
        if (res_cap) {
            result = ensure_resource_table(r, alloc_fn, free_fn, limit, &res_tbl);
            if (result == FX_OK) {
                res_plans_bytes = res_cap * (uint32_t)sizeof(ResPlan);
                res_plans = alloc_budget(r, alloc_fn, free_fn, res_plans_bytes);
                if (!res_plans) result = FX_BUDGET;
                else memset(res_plans, 0, res_plans_bytes);
            }
        }
        for (uint32_t id = 0u; id < limit && result == FX_OK && res_plans; ++id) {
            FxNorResourceInfo info; uint64_t rom_va = 0u;
            if (!nor_resource_touched(port, id, spans, span_count, &info, &rom_va)) continue;
            int post_live = is_commit;
            if (!post_live) {
                for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
                     es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
                    if (es->kind != FX_NOR_SPAN_NOR) continue;
                    if (atomic_load_explicit(&es->enabled, memory_order_acquire) != SPAN_LIVE) continue;
                    if (span_in_list(es, spans, span_count)) continue;
                    if (range_overlaps(rom_va, info.bytes, es->va, es->bytes)) { post_live = 1; break; }
                }
            }
            if (!post_live) {
                res_plans[res_count++] = (ResPlan){.resource_id = id, .alloc_bytes = 0u,
                    .original_cache = (uintptr_t)info.cache, .original_rom = (uintptr_t)rom_va, .ov = NULL};
                continue;
            }
            if (info.bytes > UINT32_MAX - (uint32_t)sizeof(FxNorResourceOverride) - 63u) { result = FX_BOUNDS; break; }
            uint32_t obytes = (uint32_t)sizeof(FxNorResourceOverride) + 63u + info.bytes;
            FxNorResourceOverride *ov = alloc_budget(r, alloc_fn, free_fn, obytes);
            if (!ov) { result = FX_BUDGET; break; }
            ov->original_cache = info.cache;
            ov->original_rom = rom_va;
            ov->latched_prev = 0u;
            ov->data = (uint8_t *)(((uintptr_t)(ov + 1) + 63u) & ~(uintptr_t)63u);
            ov->bytes = info.bytes;
            ov->alloc_bytes = obytes;
            result = read_unmodified_va_retry(r, port, rom_va, ov->data, info.bytes, FX_NOR_SPAN_NOR);
            if (result == FX_OK) {
                for (FxNorGlobalSpan *es = atomic_load_explicit(&r->global_spans, memory_order_acquire);
                     es; es = atomic_load_explicit(&es->next, memory_order_acquire)) {
                    if (atomic_load_explicit(&es->enabled, memory_order_acquire) != SPAN_LIVE) continue;
                    if (!is_commit && span_in_list(es, spans, span_count)) continue;
                    (void)overlay_span_into(rom_va, ov->data, info.bytes, es);
                }
                if (is_commit) {
                    for (uint32_t k = 0u; k < span_count; ++k)
                        (void)overlay_span_into(rom_va, ov->data, info.bytes, spans[k]);
                }
                result = clean_buffer_all(cache_fn, cache_ctx, ov->data, info.bytes);
            }
            res_plans[res_count++] = (ResPlan){.resource_id = id, .alloc_bytes = obytes,
                .original_cache = (uintptr_t)info.cache, .original_rom = (uintptr_t)rom_va, .ov = ov};
        }
    }

    /* 4b. Pre-build O(log N) sorted contiguous span table for copy_submit. */
    FxNorSpanTable *next_span_table = NULL;
    if (result == FX_OK)
        result = build_span_table(r, alloc_fn, free_fn, spans, span_count, is_commit, &next_span_table);

    /* 5. Execute ONE peer-parked MMU/DDR transaction across all shadow + in-place DDR spans. */
    if (result == FX_OK && (page_count || ddr_count)) {
        BatchTxCtx tx = {r, &cpu, plans, page_count, ddr_plans, ddr_count, is_commit, port->code_begin};
        result = cpu.transaction(cpu.context, batch_tx_body, &tx);
    }

    /* 6. Commit publication or clean up on failure. */
    if (result == FX_OK) {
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
                free_budget(r, old_raw_free, old_raw, shadow_alloc_size);
        }
        if (is_commit) {
            for (uint32_t d = 0u; d < ddr_count; ++d)
                atomic_store_explicit(&ddr_plans[d].sp->ddr_meta, ddr_plans[d].meta, memory_order_release);
            for (uint32_t k = 0u; k < span_count; ++k) {
                FxNorGlobalSpan *sp = spans[k];
                atomic_store_explicit(&sp->enabled, SPAN_LIVE, memory_order_release);
                atomic_fetch_add_explicit(&sp->hits, 1u, memory_order_relaxed);
                if (!sp->linked) {
                    atomic_store_explicit(&sp->next, atomic_load_explicit(&r->global_spans, memory_order_relaxed), memory_order_relaxed);
                    atomic_store_explicit(&r->global_spans, sp, memory_order_release);
                    sp->linked = 1u;
                }
            }
        }
        FxNorSpanTable *prev_table = atomic_exchange_explicit(
            &r->span_table, next_span_table, memory_order_seq_cst);
        if (!is_commit) {
            /* Publish SPAN_OFF and NULL ddr_meta with seq_cst BEFORE reading active_copiers
             * in retire_drain_if_quiesced() (proper Dekker ordering, H-09). */
            for (uint32_t k = 0u; k < span_count; ++k) {
                atomic_store_explicit(&spans[k]->enabled, SPAN_OFF, memory_order_seq_cst);
                FxNorDdrMeta *old_meta = atomic_exchange_explicit(&spans[k]->ddr_meta, NULL, memory_order_seq_cst);
                if (old_meta) retire_push(r, &old_meta->retired);
            }
        }
        if (prev_table) retire_push(r, &prev_table->retired);
        for (uint32_t i = 0u; i < res_count && res_tbl; ++i) {
            uint32_t rid = res_plans[i].resource_id;
            if (rid >= res_tbl->capacity) continue;
            FxNorResourceOverride *next_ov = res_plans[i].ov;
            FxNorResourceOverride *prev_ov = atomic_exchange_explicit(
                &res_tbl->slots[rid], next_ov, memory_order_acq_rel);
            if (!prev_ov && next_ov)
                atomic_fetch_add_explicit(&r->override_count, 1u, memory_order_release);
            else if (prev_ov && !next_ov)
                atomic_fetch_sub_explicit(&r->override_count, 1u, memory_order_release);
            if (port->latched_slots) {
                for (uint32_t s = 0u; s < port->latched_count; ++s) {
                    if (port->latched_slots[s].resource != rid || !port->latched_slots[s].slot_address)
                        continue;
                    _Atomic uintptr_t *slot_ptr = (_Atomic uintptr_t *)port->latched_slots[s].slot_address;
                    uintptr_t cur = atomic_load_explicit(slot_ptr, memory_order_acquire);
                    if (next_ov) {
                        uintptr_t prev_data = prev_ov ? (uintptr_t)prev_ov->data : 0u;
                        if (cur && (cur == prev_data || cur == res_plans[i].original_cache ||
                                    cur == res_plans[i].original_rom)) {
                            if (s < FX_NOR_MAX_LATCHED && !r->latched_prev[s])
                                r->latched_prev[s] = (prev_ov && prev_ov->latched_prev) ? prev_ov->latched_prev : cur;
                            next_ov->latched_prev = (s < FX_NOR_MAX_LATCHED && r->latched_prev[s])
                                ? r->latched_prev[s] : cur;
                            (void)atomic_compare_exchange_strong_explicit(
                                slot_ptr, &cur, (uintptr_t)next_ov->data,
                                memory_order_acq_rel, memory_order_relaxed);
                        }
                    } else if (prev_ov) {
                        uintptr_t saved_slot = s < FX_NOR_MAX_LATCHED ? r->latched_prev[s] : 0u;
                        uintptr_t restore_ptr = saved_slot ? saved_slot
                            : (prev_ov->latched_prev ? prev_ov->latched_prev
                               : (res_plans[i].original_cache ? res_plans[i].original_cache : res_plans[i].original_rom));
                        if (restore_ptr && cur == (uintptr_t)prev_ov->data) {
                            (void)atomic_compare_exchange_strong_explicit(
                                slot_ptr, &cur, restore_ptr,
                                memory_order_acq_rel, memory_order_relaxed);
                        }
                        if (s < FX_NOR_MAX_LATCHED) r->latched_prev[s] = 0u;
                    }
                }
            }
        }
        atomic_fetch_add_explicit(&r->revision, 1u, memory_order_release);
        retire_drain_if_quiesced(r);
    } else if (result == FX_CLOSE) {
        if (next_span_table) free_budget(r, free_fn, next_span_table, next_span_table->retired.alloc_bytes);
        for (uint32_t i = 0u; i < page_count; ++i)
            atomic_store_explicit(&plans[i].sp->mapped, PAGE_UNCERTAIN, memory_order_release);
        for (uint32_t k = 0u; k < span_count; ++k) {
            FxNorGlobalSpan *sp = spans[k];
            atomic_store_explicit(&sp->enabled, SPAN_UNCERTAIN, memory_order_release);
            if (!sp->linked) {
                atomic_store_explicit(&sp->next, atomic_load_explicit(&r->global_spans, memory_order_relaxed), memory_order_relaxed);
                atomic_store_explicit(&r->global_spans, sp, memory_order_release);
                sp->linked = 1u;
            }
        }
        if (is_commit) {
            for (uint32_t d = 0u; d < ddr_count; ++d)
                if (ddr_plans[d].meta) free_budget(r, free_fn, ddr_plans[d].meta, ddr_plans[d].meta->retired.alloc_bytes);
        }
        for (uint32_t i = 0u; i < res_count; ++i)
            if (res_plans[i].ov) free_budget(r, free_fn, res_plans[i].ov, res_plans[i].alloc_bytes);
    } else {
        if (next_span_table) free_budget(r, free_fn, next_span_table, next_span_table->retired.alloc_bytes);
        if (is_commit) {
            for (uint32_t d = 0u; d < ddr_count; ++d)
                if (ddr_plans[d].meta) free_budget(r, free_fn, ddr_plans[d].meta, ddr_plans[d].meta->retired.alloc_bytes);
        }
        for (uint32_t i = 0u; i < page_count; ++i)
            if (plans[i].raw_alloc) free_budget(r, free_fn, plans[i].raw_alloc, shadow_alloc_size);
        for (uint32_t i = 0u; i < res_count; ++i)
            if (res_plans[i].ov) free_budget(r, free_fn, res_plans[i].ov, res_plans[i].alloc_bytes);
    }
    if (res_plans) free_budget(r, free_fn, res_plans, res_plans_bytes);
    if (plans) free_budget(r, free_fn, plans, plans_bytes);
    if (ddr_plans) free_budget(r, free_fn, ddr_plans, ddr_plans_bytes);
    leave(r);
    return result;
}
static int unlink_and_free_span(FxNorRedirectRegistry *r, void (*free_fn)(void *), FxNorGlobalSpan *sp) {
    if (!r || !free_fn || !sp) return 1;
    if (!sp->linked) {
        FxNorDdrMeta *meta = atomic_exchange_explicit(&sp->ddr_meta, NULL, memory_order_seq_cst);
        if (meta) free_budget(r, meta->retired.free_fn, meta, meta->retired.alloc_bytes);
        free_budget(r, sp->retired.free_fn, sp, sp->retired.alloc_bytes);
        return 1;
    }
    if (!enter(r)) return 0;
    int unlinked = 0;
    if (atomic_load_explicit(&sp->enabled, memory_order_acquire) == SPAN_OFF) {
        FxNorGlobalSpan *prev = NULL;
        FxNorGlobalSpan *cur = atomic_load_explicit(&r->global_spans, memory_order_acquire);
        while (cur) {
            FxNorGlobalSpan *next = atomic_load_explicit(&cur->next, memory_order_acquire);
            if (cur == sp) {
                /* Atomic seq_cst unlink BEFORE checking active_copiers in retire_drain_if_quiesced(). */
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
            if (meta) retire_push(r, &meta->retired);
            retire_push(r, &sp->retired);
        }
    }
    retire_drain_if_quiesced(r);
    leave(r);
    return unlinked;
}
static int discard(Session *s) {
    if (s->phase == FX_NOR_REDIRECT_UNCERTAIN) return 0;
    int all_freed = 1;
    if (s->phase != FX_NOR_REDIRECT_PUBLISHED) {
        if (s->global_span) {
            if (unlink_and_free_span(s->registry, s->release, s->global_span))
                s->global_span = NULL;
            else
                all_freed = 0;
        }
        if (s->batch_spans) {
            for (uint32_t i = 0u; i < s->batch_count; ++i) {
                if (s->batch_spans[i]) {
                    if (unlink_and_free_span(s->registry, s->release, s->batch_spans[i]))
                        s->batch_spans[i] = NULL;
                    else
                        all_freed = 0;
                }
            }
        }
    }
    if (!all_freed) return 0;
    if (s->batch_spans) {
        free_budget(s->registry, s->release, s->batch_spans,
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
    FxNorRedirectSpec spec; memcpy(&spec, q->data, sizeof(spec));
    if (spec.bytes > UINT32_MAX - (uint32_t)sizeof(FxNorGlobalSpan)) return FX_BOUNDS;
    uint32_t kind = FX_NOR_SPAN_NOR;
    FxResult result = original_matches(s, &spec, &kind);
    if (result != FX_OK) return result;
    if (is_batch_add) {
        for (uint32_t i = 0u; i < s->batch_count; ++i) {
            if (range_overlaps(spec.original_pointer, spec.bytes,
                               s->batch_spans[i]->va, s->batch_spans[i]->bytes))
                return FX_ARGUMENT;
        }
    }
    FxNorGlobalSpan *sp = allocate(s, (uint32_t)sizeof(*sp) + spec.bytes);
    if (!sp) return FX_BUDGET;
    memset(sp, 0, sizeof(*sp));
    sp->owner = s->owner; sp->va = spec.original_pointer; sp->bytes = spec.bytes;
    sp->kind = kind;
    sp->has_orig_sha = 1u;
    memcpy(sp->orig_sha256, spec.original_sha256, 32u);
    sp->retired.free_fn = s->release;
    sp->retired.alloc_bytes = (uint32_t)sizeof(*sp) + spec.bytes;
    s->global_span = sp; s->spec = spec;
    s->uploaded = s->verified = s->cleaned = 0u;
    s->phase = FX_NOR_REDIRECT_UPLOADING;
    fx_sha256_init(&s->upload_hash); fx_sha256_init(&s->original_hash);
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
        if (next_cap < s->batch_cap ||
            next_cap > UINT32_MAX / (uint32_t)sizeof(FxNorGlobalSpan *))
            return FX_BOUNDS;
        uint32_t next_bytes = next_cap * (uint32_t)sizeof(FxNorGlobalSpan *);
        FxNorGlobalSpan **grown = allocate(s, next_bytes);
        if (!grown) return FX_BUDGET;
        if (s->batch_spans) {
            memcpy(grown, s->batch_spans, s->batch_count * sizeof(FxNorGlobalSpan *));
            free_budget(s->registry, s->release, s->batch_spans,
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
    FxNorRedirectFeed f; memcpy(&f, q->data, sizeof(f));
    if (!f.bytes || f.bytes != q->bytes - sizeof(f) || f.offset != s->uploaded ||
        f.bytes > s->spec.bytes - s->uploaded)
        return FX_BOUNDS;
    memcpy(s->global_span->data + s->uploaded, q->data + sizeof(f), f.bytes);
    fx_sha256_update(&s->upload_hash, q->data + sizeof(f), f.bytes);
    s->uploaded += f.bytes;
    if (s->uploaded == s->spec.bytes) {
        uint8_t digest[32]; fx_sha256_final(&s->upload_hash, digest);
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
    uint8_t scratch[NOR_SCRATCH_BYTES];
    uint32_t budget = NOR_VERIFY_STEP - pending;
    FxResult result = FX_OK;
    while (s->verified < s->spec.bytes && budget) {
        uint32_t take = s->spec.bytes - s->verified;
        if (take > sizeof(scratch)) take = sizeof(scratch);
        if (take > budget) take = budget;
        result = (s->global_span->kind == FX_NOR_SPAN_LIVE_DATA)
            ? read_live_data_va(s->registry, s->port, s->spec.original_pointer + s->verified, scratch, take)
            : read_unmodified_va(s->registry, s->port, s->spec.original_pointer + s->verified, scratch, take);
        if (result != FX_OK) break;
        fx_sha256_update(&s->original_hash, scratch, take);
        s->verified += take; budget -= take;
    }
    if (result != FX_OK && result != FX_BUSY) return result;
    cleaned = clean(s);
    if (cleaned != FX_OK) return cleaned;
    if (result != FX_OK) return result;
    if (s->verified != s->spec.bytes) return FX_BUSY;
    uint8_t digest[32]; fx_sha256_final(&s->original_hash, digest);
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
    result = global_apply_batch(s->registry, s->port, s->allocate, s->release, io->cache, io->context, one, 1u, 1);
    if (result == FX_OK) s->phase = FX_NOR_REDIRECT_PUBLISHED;
    else if (result == FX_CLOSE) { s->phase = FX_NOR_REDIRECT_UNCERTAIN; s->error = FX_CLOSE; }
    return result;
}
static FxResult commit_batch(Session *s) {
    if (!s->batch_mode || s->phase != FX_NOR_REDIRECT_STAGING || !s->batch_count) return FX_STATE;
    const FxPlatformIO *io = &s->owner->platform->io;
    FxResult result = global_apply_batch(s->registry, s->port, s->allocate, s->release,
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
        FxResult result = global_apply_batch(s->registry, s->port, s->allocate, s->release,
            io->cache, io->context, list, count, 0);
        if (result == FX_OK) s->phase = FX_NOR_REDIRECT_RESTORED;
        else if (result == FX_CLOSE) { s->phase = FX_NOR_REDIRECT_UNCERTAIN; s->error = FX_CLOSE; }
        else s->error = result;
        return result;
    }
    return FX_OK;
}
typedef struct { const uint8_t *data; _Atomic uint64_t *hits; uint32_t destination, source, bytes; } CopyPart;
static int linear_dma_descriptor(const void *desc) {
    if (!desc) return 0;
    uint32_t d[18];
    memcpy(d, desc, sizeof(d));
    return d[5] == 0u && d[6] == 0u && d[9] == 0u && d[10] == 0u && d[11] == 0u &&
           d[12] == 0u && d[13] == 0u && d[14] == 0u && d[15] == 0u && d[16] == 0u && d[17] == 0u;
}
/* Non-linear DMAC descriptor whose source reads [src, src+bytes) forward contiguously
 * (dst may be decrement/fixed or AXI/endian/swap/wait flags may be set in d[13..17]). */
static int forward_source_dma_descriptor(const void *desc) {
    if (!desc) return 0;
    uint32_t d[18];
    memcpy(d, desc, sizeof(d));
    return d[9] == 0u && d[10] == 0u && d[11] == 0u && d[12] == 0u;
}
static int xlate_contiguous(const FxNorCopySubmitPort *p, uint32_t channel, uint32_t is_dst,
    uint64_t addr, uint32_t len) {
    if (!p->xlate || !len) return 1;
    uint32_t lo = p->xlate(channel, is_dst, addr);
    if (!lo) return 0;
    uint32_t hi = p->xlate(channel, is_dst, addr + (len - 1u));
    return hi >= lo && (hi - lo) == (len - 1u);
}
static void adjust_beat_alignment(uint32_t local_desc[18], uint64_t d_addr, uint64_t s_addr, uint32_t len) {
    if (local_desc[3] > 0u) {
        uint64_t align = UINT64_C(1) << (local_desc[3] < 4u ? local_desc[3] : 3u);
        if ((d_addr & (align - 1u)) || (len & (align - 1u))) local_desc[3] = 0u;
    }
    if (local_desc[7] > 0u) {
        uint64_t align = UINT64_C(1) << (local_desc[7] < 4u ? local_desc[7] : 3u);
        if ((s_addr & (align - 1u)) || (len & (align - 1u))) local_desc[7] = 0u;
    }
}
static uint32_t copy_submit_materialized(FxNorRedirectRegistry *r, const FxNorCopySubmitPort *p,
    const FxNorSpanTable *table, uint32_t lo_idx,
    uint32_t channel, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
    if (!forward_source_dma_descriptor(desc) || !p->base.allocate || !p->base.release ||
        !p->base.source || !p->base.destination)
        return 3u;
    if (p->base.destination(&p->base, (uintptr_t)dst, bytes) != FX_OK) return 3u;
    if (bytes > FX_NOR_REDIRECT_BUDGET || bytes > UINT32_MAX - 128u) return 3u;
    uint32_t aligned_bytes = (bytes + 63u) & ~63u;
    uint32_t raw_bytes = aligned_bytes + 64u;
    void *raw = alloc_budget(r, p->base.allocate, p->base.release, raw_bytes);
    if (!raw) return 3u;
    uint8_t *tmp = (uint8_t *)(((uintptr_t)raw + 63u) & ~(uintptr_t)63u);
    uint64_t tmp_pa = 0u; uint32_t actual = 0u;
    uint32_t res = 3u;
    if (p->base.source(&p->base, (uintptr_t)tmp, bytes, &tmp_pa, &actual) == FX_OK &&
        actual == bytes && tmp_pa <= UINT64_MAX - bytes &&
        xlate_contiguous(p, channel, 1u, tmp_pa, bytes) &&
        xlate_contiguous(p, channel, 0u, tmp_pa, bytes) &&
        xlate_contiguous(p, channel, 1u, dst, bytes) &&
        xlate_contiguous(p, channel, 0u, src, bytes)) {
        uint32_t lin_desc[18];
        memset(lin_desc, 0, sizeof(lin_desc));
        nor_dc_civac_range((uintptr_t)tmp, aligned_bytes);
        res = p->submit(channel, tmp_pa, src, bytes, lin_desc);
        if (res == 0u) {
            nor_dc_civac_range((uintptr_t)tmp, aligned_bytes);
            uint64_t end = src + bytes;
            for (uint32_t idx = lo_idx; idx < table->count && table->entries[idx].va < end; ++idx) {
                FxNorGlobalSpan *sp = table->entries[idx].span;
                uint64_t sva = table->entries[idx].va;
                uint32_t sbytes = table->entries[idx].bytes;
                if (!range_overlaps(src, bytes, sva, sbytes)) continue;
                uint64_t lo = sva > src ? sva : src;
                uint64_t hi = sva + sbytes < end ? sva + sbytes : end;
                memcpy(tmp + (lo - src), sp->data + (lo - sva), (size_t)(hi - lo));
                atomic_fetch_add_explicit(&sp->hits, 1u, memory_order_relaxed);
            }
            nor_dc_cvac_range((uintptr_t)tmp, aligned_bytes);
            /* Submit the original unmodified descriptor ONCE with materialized tmp_pa. */
            res = p->submit(channel, dst, tmp_pa, bytes, desc);
        }
    }
    free_budget(r, p->base.release, raw, raw_bytes);
    return res;
}
uint32_t fx_nor_redirect_copy_submit(FxNorRedirectRegistry *r, const FxNorCopySubmitPort *p,
    uint32_t channel, uint64_t dst, uint64_t src, uint32_t bytes, void *desc) {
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
    /* O(log N) binary search on strictly sorted, disjoint immutable snapshot. */
    uint32_t lo_idx = 0u, hi_idx = table->count;
    while (lo_idx < hi_idx) {
        uint32_t mid = lo_idx + (hi_idx - lo_idx) / 2u;
        if (table->entries[mid].va + table->entries[mid].bytes <= src) lo_idx = mid + 1u;
        else hi_idx = mid;
    }
    uint32_t capacity = 0u;
    for (uint32_t idx = lo_idx; idx < table->count && table->entries[idx].va < end; ++idx) {
        if (capacity == UINT32_MAX / (uint32_t)sizeof(CopyPart)) { final_res = 3u; goto copy_done; }
        ++capacity;
    }
    if (!capacity) {
        final_res = p->submit(channel, dst, src, bytes, desc);
        goto copy_done;
    }
    if (!linear_dma_descriptor(desc)) {
        /* Single-submit materialized buffer fallback for non-linear DMAC descriptors (SL-12). */
        final_res = copy_submit_materialized(r, p, table, lo_idx, channel, dst, src, bytes, desc);
        goto copy_done;
    }
    if (!p->base.source || !p->base.destination) goto copy_done;
    if (p->base.destination(&p->base, (uintptr_t)dst, bytes) != FX_OK) goto copy_done;
    if (!xlate_contiguous(p, channel, 1u, dst, bytes)) goto copy_done;
    CopyPart stack_parts[8];
    CopyPart *parts = stack_parts;
    uint32_t heap_bytes = 0u;
    if (capacity > 8u) {
        if (!p->base.allocate || !p->base.release) goto copy_done;
        heap_bytes = capacity * (uint32_t)sizeof(CopyPart);
        parts = alloc_budget(r, p->base.allocate, p->base.release, heap_bytes);
        if (!parts) goto copy_done;
    }
    uint32_t count = 0u;
    for (uint32_t idx = lo_idx; idx < table->count && table->entries[idx].va < end && count < capacity; ++idx) {
        FxNorGlobalSpan *sp = table->entries[idx].span;
        uint64_t sva = table->entries[idx].va;
        uint32_t sbytes = table->entries[idx].bytes;
        if (!range_overlaps(src, bytes, sva, sbytes)) continue;
        uint64_t lo = sva > src ? sva : src;
        uint64_t hi = sva + sbytes < end ? sva + sbytes : end;
        parts[count++] = (CopyPart){sp->data, &sp->hits, (uint32_t)(lo - src), (uint32_t)(lo - sva), (uint32_t)(hi - lo)};
    }
    /* Phase A: preflight ALL segments before submitting chunk 0 so dst is never half-written. */
    uint32_t pre_off = 0u, pre_ok = 1u;
    for (uint32_t i = 0u; i < count && pre_ok; ++i) {
        const CopyPart *part = parts + i;
        if (part->destination < pre_off || part->destination > bytes || part->bytes > bytes - part->destination) {
            pre_ok = 0u; break;
        }
        if (part->destination > pre_off &&
            !xlate_contiguous(p, channel, 0u, src + pre_off, part->destination - pre_off)) {
            pre_ok = 0u; break;
        }
        pre_off = part->destination;
        for (uint32_t used = 0u; used < part->bytes;) {
            uint64_t ram_pa = 0u; uint32_t actual = 0u;
            if (p->base.source(&p->base, (uintptr_t)(part->data + part->source + used),
                               part->bytes - used, &ram_pa, &actual) != FX_OK ||
                !actual || actual > part->bytes - used || ram_pa > UINT64_MAX - actual ||
                !xlate_contiguous(p, channel, 0u, ram_pa, actual)) {
                pre_ok = 0u; break;
            }
            used += actual; pre_off += actual;
        }
    }
    if (pre_ok && pre_off < bytes && !xlate_contiguous(p, channel, 0u, src + pre_off, bytes - pre_off))
        pre_ok = 0u;
    if (!pre_ok) {
        if (heap_bytes) free_budget(r, p->base.release, parts, heap_bytes);
        final_res = 3u;
        goto copy_done;
    }
    /* Phase B: execute preflighted DMA segments. */
    uint32_t template_desc[18], local_desc[18];
    memcpy(template_desc, desc, sizeof(template_desc));
    uint32_t offset = 0u, result = 0u;
    for (uint32_t i = 0u; i < count && !result; ++i) {
        const CopyPart *part = parts + i;
        if (part->destination > offset) {
            uint32_t gap = part->destination - offset;
            memcpy(local_desc, template_desc, sizeof(local_desc));
            adjust_beat_alignment(local_desc, dst + offset, src + offset, gap);
            result = p->submit(channel, dst + offset, src + offset, gap, local_desc);
        }
        if (result) break;
        offset = part->destination;
        for (uint32_t used = 0u; used < part->bytes;) {
            uint64_t ram_pa = 0u; uint32_t actual = 0u;
            if (p->base.source(&p->base, (uintptr_t)(part->data + part->source + used),
                               part->bytes - used, &ram_pa, &actual) != FX_OK ||
                !actual || actual > part->bytes - used || ram_pa > UINT64_MAX - actual) {
                result = 3u; break;
            }
            memcpy(local_desc, template_desc, sizeof(local_desc));
            adjust_beat_alignment(local_desc, dst + offset, ram_pa, actual);
            result = p->submit(channel, dst + offset, ram_pa, actual, local_desc);
            if (result) break;
            used += actual; offset += actual;
        }
        if (!result) atomic_fetch_add_explicit(part->hits, 1u, memory_order_relaxed);
    }
    if (!result && offset < bytes) {
        uint32_t tail = bytes - offset;
        memcpy(local_desc, template_desc, sizeof(local_desc));
        adjust_beat_alignment(local_desc, dst + offset, src + offset, tail);
        result = p->submit(channel, dst + offset, src + offset, tail, local_desc);
    }
    if (heap_bytes) free_budget(r, p->base.release, parts, heap_bytes);
    final_res = result;
copy_done:
    atomic_fetch_sub_explicit(&r->active_copiers, 1u, memory_order_seq_cst);
    return final_res;
}
static uintptr_t function(FxPlatformOwner *o, const char *name) {
    const FxNamedBinding *b = fx_platform_find(o, name);
    return b && b->kind == FX_BIND_FUNCTION && b->abi == FX_CALL_U64_8 ? (uintptr_t)b->address : 0u;
}
static FxResult card_read_exact(uint32_t (*read_fn)(int32_t, void *, uint32_t, uint32_t *), int32_t fd,
    uint8_t *dst, uint32_t bytes, FxSha256 *whole, FxSha256 *body) {
    uint32_t done = 0u, calls = 0u;
    while (done < bytes) {
        uint32_t got = 0u, room = bytes - done;
        if (++calls > FX_READ_CALL_LIMIT * 64u) return FX_IO;
        uint32_t err = read_fn(fd, dst + done, room, &got);
        if (err || !got || got > room) return err ? FX_IO : FX_BOUNDS;
        if (whole) fx_sha256_update(whole, dst + done, got);
        if (body) fx_sha256_update(body, dst + done, got);
        done += got;
    }
    return FX_OK;
}
static FxResult card_skip_hash(uint32_t (*read_fn)(int32_t, void *, uint32_t, uint32_t *), int32_t fd,
    uint64_t bytes, uint8_t scratch[NOR_SCRATCH_BYTES], FxSha256 *whole, FxSha256 *body) {
    if (bytes > FX_NOR_REDIRECT_BUDGET) return FX_BOUNDS;
    uint32_t chunks = 0u;
    while (bytes) {
        if (++chunks > (uint32_t)(FX_NOR_REDIRECT_BUDGET / NOR_SCRATCH_BYTES) + 1u) return FX_IO;
        uint32_t step = bytes > NOR_SCRATCH_BYTES ? NOR_SCRATCH_BYTES : (uint32_t)bytes;
        FxResult r = card_read_exact(read_fn, fd, scratch, step, whole, body);
        if (r != FX_OK) return r;
        bytes -= step;
    }
    return FX_OK;
}
static FxResult verify_original_span(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    uint64_t va, uint32_t bytes, uint32_t kind, const uint8_t expected_sha256[32], uint8_t *buf, uint32_t buf_cap) {
    FxSha256 hash; fx_sha256_init(&hash);
    uint32_t done = 0u;
    while (done < bytes) {
        uint32_t step = bytes - done;
        if (step > buf_cap) step = buf_cap;
        FxResult r = read_unmodified_va_retry(registry, port, va + done, buf, step, kind);
        if (r != FX_OK) return r;
        fx_sha256_update(&hash, buf, step);
        done += step;
    }
    uint8_t digest[32]; fx_sha256_final(&hash, digest);
    return memcmp(digest, expected_sha256, 32u) == 0 ? FX_OK : FX_INTEGRITY;
}
static void free_pending_spans(FxNorRedirectRegistry *registry, void (*free_fn)(void *), FxNorGlobalSpan *head) {
    (void)free_fn;
    while (head) {
        FxNorGlobalSpan *next = atomic_load_explicit(&head->next, memory_order_relaxed);
        free_budget(registry, head->retired.free_fn, head, head->retired.alloc_bytes);
        head = next;
    }
}
static int is_zero32(const uint8_t buf[32]) {
    uint8_t acc = 0u;
    for (uint32_t i = 0u; i < 32u; ++i) acc |= buf[i];
    return acc == 0u;
}
static FxResult load_external_nor(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    FxPlatformOwner *owner, void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    int32_t (*open_fn)(const char *, uint32_t, uint32_t),
    uint32_t (*read_fn)(int32_t, void *, uint32_t, uint32_t *),
    uint32_t (*close_fn)(int32_t),
    const FxNorDeclEntry *decl, FxNorGlobalSpan **pending_head, uint32_t *created) {
    if (decl->reserved || (decl->flags & ~(FX_NOR_DECL_HAS_SHA256 | FX_NOR_DECL_OPTIONAL)))
        return FX_ARGUMENT;
    char native_path[160];
    if (!fx_nor_decl_native_path_drive(fx_port_active_drive(), decl->path, native_path)) return FX_ARGUMENT;
    int32_t fd = open_fn(native_path, 0u, 0u);
    FxCapacityClaim file_claim = fx_capacity_file_open(
        fx_capacity_find_card_domain(owner->capacity), fd);
    if ((uint32_t)fd == UINT32_C(0x80000010) || (uint32_t)fd == UINT32_C(0x80001001))
        return (decl->flags & FX_NOR_DECL_OPTIONAL) ? FX_OK : FX_EMPTY;
    if (fd < 0) return FX_IO;

    FxSha256 whole_hash, body_hash;
    int check_whole = (decl->flags & FX_NOR_DECL_HAS_SHA256) != 0u;
    if (check_whole) fx_sha256_init(&whole_hash);
    fx_sha256_init(&body_hash);

    FxNorFileHeader hdr;
    FxResult result = card_read_exact(read_fn, fd, (uint8_t *)&hdr, (uint32_t)sizeof(hdr),
                                      check_whole ? &whole_hash : NULL, NULL);
    FxNorTargetEntry *targets = NULL;
    uint32_t targets_bytes = 0u;
    FxNorManifestEntry *manifest = NULL;
    uint32_t manifest_bytes = 0u;
    uint32_t active_entries = 0u;
    uint64_t active_manifest_off = 0u, active_payload_lo = 0u, active_payload_hi = 0u;
    int target_matched = 1;
    int is_multi = 0;
    FxNorGlobalSpan *local_head = NULL;
    uint32_t local_count = 0u;
    uint8_t scratch[NOR_SCRATCH_BYTES];

    if (result == FX_OK) {
        if (memcmp(hdr.magic, FX_NOR_FILE_MAGIC, 4u) ||
            (hdr.version != FX_NOR_FILE_VERSION && hdr.version != FX_NOR_FILE_VERSION_2) ||
            hdr.header_bytes < FX_NOR_FILE_HEADER_BYTES || hdr.header_bytes > FX_NOR_FILE_HEADER_MAX ||
            (hdr.header_bytes & 7u) != 0u || hdr.reserved ||
            hdr.file_bytes > FX_NOR_REDIRECT_BUDGET) {
            result = FX_BOUNDS;
        } else {
            uint32_t allowed_hdr = (hdr.version >= FX_NOR_FILE_VERSION_2) ? FX_NOR_FILE_FLAG_MULTI_TARGET : 0u;
            if ((hdr.flags & FX_NOR_FILE_FLAG_MANDATORY_MASK) & ~allowed_hdr) {
                result = FX_CAPABILITY;
            } else if (hdr.flags & FX_NOR_FILE_FLAG_MULTI_TARGET) {
                is_multi = 1;
                if (!hdr.entry_count || hdr.entry_count > FX_NOR_FILE_MAX_TARGETS ||
                    !is_zero32(hdr.target_sha256)) {
                    result = FX_BOUNDS;
                } else {
                    targets_bytes = hdr.entry_count * (uint32_t)sizeof(FxNorTargetEntry);
                    if (hdr.file_bytes < (uint64_t)hdr.header_bytes + targets_bytes)
                        result = FX_BOUNDS;
                }
            } else {
                if (!hdr.entry_count || hdr.entry_count > FX_NOR_FILE_MAX_ENTRIES) {
                    result = FX_BOUNDS;
                } else if (memcmp(hdr.target_sha256, owner->platform->identity, 32u)) {
                    target_matched = 0;
                } else {
                    active_entries = hdr.entry_count;
                    manifest_bytes = active_entries * (uint32_t)sizeof(FxNorManifestEntry);
                    active_manifest_off = hdr.header_bytes;
                    active_payload_lo = (uint64_t)hdr.header_bytes + manifest_bytes;
                    active_payload_hi = hdr.file_bytes;
                    if (hdr.file_bytes < active_payload_lo)
                        result = FX_BOUNDS;
                }
            }
        }
    }
    uint64_t file_pos = FX_NOR_FILE_HEADER_BYTES;
    if (result == FX_OK && hdr.header_bytes > FX_NOR_FILE_HEADER_BYTES) {
        result = card_skip_hash(read_fn, fd, hdr.header_bytes - FX_NOR_FILE_HEADER_BYTES, scratch,
                                check_whole ? &whole_hash : NULL, &body_hash);
        file_pos = hdr.header_bytes;
    }
    if (result == FX_OK && is_multi) {
        targets = alloc_budget(registry, alloc_fn, free_fn, targets_bytes);
        if (!targets) result = FX_BUDGET;
        if (result == FX_OK) {
            result = card_read_exact(read_fn, fd, (uint8_t *)targets, targets_bytes,
                                     check_whole ? &whole_hash : NULL, &body_hash);
            file_pos += targets_bytes;
        }
        if (result == FX_OK) {
            uint64_t tcursor = file_pos;
            target_matched = 0;
            for (uint32_t t = 0u; t < hdr.entry_count; ++t) {
                const FxNorTargetEntry *te = &targets[t];
                if (te->flags || is_zero32(te->target_sha256) ||
                    !te->entry_count || te->entry_count > FX_NOR_FILE_MAX_ENTRIES) {
                    result = FX_BOUNDS; break;
                }
                for (uint32_t p = 0u; p < t; ++p) {
                    if (!memcmp(targets[p].target_sha256, te->target_sha256, 32u)) {
                        result = FX_BOUNDS; break;
                    }
                }
                if (result != FX_OK) break;
                uint64_t mbytes = (uint64_t)te->entry_count * (uint64_t)sizeof(FxNorManifestEntry);
                if (te->manifest_offset < tcursor || te->manifest_offset > hdr.file_bytes ||
                    mbytes > hdr.file_bytes - te->manifest_offset ||
                    te->payload_offset < te->manifest_offset + mbytes ||
                    te->payload_offset > hdr.file_bytes ||
                    te->payload_bytes > hdr.file_bytes - te->payload_offset) {
                    result = FX_BOUNDS; break;
                }
                if (!memcmp(te->target_sha256, owner->platform->identity, 32u)) {
                    target_matched = 1;
                    active_entries = te->entry_count;
                    manifest_bytes = (uint32_t)mbytes;
                    active_manifest_off = te->manifest_offset;
                    active_payload_lo = te->payload_offset;
                    active_payload_hi = te->payload_offset + te->payload_bytes;
                }
                tcursor = te->payload_offset + te->payload_bytes;
            }
        }
    }
    if (targets) { free_budget(registry, free_fn, targets, targets_bytes); targets = NULL; }

    if (result == FX_OK && target_matched) {
        if (active_manifest_off > file_pos) {
            result = card_skip_hash(read_fn, fd, active_manifest_off - file_pos, scratch,
                                    check_whole ? &whole_hash : NULL, &body_hash);
            file_pos = active_manifest_off;
        }
        if (result == FX_OK) {
            manifest = alloc_budget(registry, alloc_fn, free_fn, manifest_bytes);
            if (!manifest) result = FX_BUDGET;
        }
        if (result == FX_OK) {
            result = card_read_exact(read_fn, fd, (uint8_t *)manifest, manifest_bytes,
                                     check_whole ? &whole_hash : NULL, &body_hash);
            file_pos += manifest_bytes;
        }
    }

    const FxNorGeometry *g = &port->window->geometry;
    uint32_t allowed_entry_flags = FX_NOR_ENTRY_HAS_ORIG_SHA |
        (hdr.version >= FX_NOR_FILE_VERSION_2 ? FX_NOR_ENTRY_LIVE_DATA : 0u);
    if (result == FX_OK && target_matched) {
        uint64_t prev_nor_end = 0u, prev_live_end = 0u, cursor = active_payload_lo;
        int seen_nor = 0, seen_live = 0;
        for (uint32_t i = 0u; i < active_entries; ++i) {
            const FxNorManifestEntry *e = &manifest[i];
            if ((e->flags & FX_NOR_ENTRY_FLAG_MANDATORY_MASK) & ~allowed_entry_flags) {
                result = FX_CAPABILITY; break;
            }
            if (!e->bytes || e->reserved ||
                e->bytes > UINT32_MAX - (uint32_t)sizeof(FxNorGlobalSpan) ||
                e->nor_offset > UINT64_MAX - e->bytes) {
                result = FX_BOUNDS; break;
            }
            int is_live = (e->flags & FX_NOR_ENTRY_LIVE_DATA) != 0u;
            if (is_live) {
                if (!(e->flags & FX_NOR_ENTRY_HAS_ORIG_SHA)) { result = FX_INTEGRITY; break; }
                if (seen_live && e->nor_offset < prev_live_end) { result = FX_BOUNDS; break; }
                result = check_live_data_target(port, e->nor_offset, e->bytes);
                if (result != FX_OK) break;
                prev_live_end = e->nor_offset + e->bytes;
                seen_live = 1;
            } else {
                if (seen_live) { result = FX_BOUNDS; break; }
                if (seen_nor && e->nor_offset < prev_nor_end) { result = FX_BOUNDS; break; }
                if (!g->bytes || e->nor_offset < g->offset || e->nor_offset - g->offset > g->bytes ||
                    e->bytes > g->bytes - (e->nor_offset - g->offset)) {
                    result = FX_BOUNDS; break;
                }
                uint64_t va = g->mapped + (e->nor_offset - g->offset);
                result = check_span_target(port, va, e->bytes);
                if (result != FX_OK) break;
                if (va < port->code_end && !(e->flags & FX_NOR_ENTRY_HAS_ORIG_SHA)) {
                    result = FX_INTEGRITY; break;
                }
                prev_nor_end = e->nor_offset + e->bytes;
                seen_nor = 1;
            }
            if (e->payload_offset < cursor || e->payload_offset > active_payload_hi ||
                e->bytes > active_payload_hi - e->payload_offset) {
                result = FX_BOUNDS; break;
            }
            cursor = e->payload_offset + e->bytes;
        }
    }
    /* Stream ONLY the matched target's payload into FxNorGlobalSpan buffers in a single forward pass. */
    for (uint32_t i = 0u; i < active_entries && result == FX_OK && target_matched; ++i) {
        const FxNorManifestEntry *e = &manifest[i];
        if (e->payload_offset > file_pos) {
            result = card_skip_hash(read_fn, fd, e->payload_offset - file_pos, scratch,
                                    check_whole ? &whole_hash : NULL, &body_hash);
            if (result != FX_OK) break;
            file_pos = e->payload_offset;
        }
        FxNorGlobalSpan *sp = alloc_budget(registry, alloc_fn, free_fn, (uint32_t)sizeof(*sp) + e->bytes);
        if (!sp) { result = FX_BUDGET; break; }
        memset(sp, 0, sizeof(*sp));
        sp->owner = owner;
        if (e->flags & FX_NOR_ENTRY_LIVE_DATA) {
            sp->kind = FX_NOR_SPAN_LIVE_DATA;
            sp->va = e->nor_offset;
        } else {
            sp->kind = FX_NOR_SPAN_NOR;
            sp->va = g->mapped + (e->nor_offset - g->offset);
        }
        sp->bytes = e->bytes;
        if (e->flags & FX_NOR_ENTRY_HAS_ORIG_SHA) {
            sp->has_orig_sha = 1u;
            memcpy(sp->orig_sha256, e->original_sha256, 32u);
        }
        sp->retired.free_fn = free_fn;
        sp->retired.alloc_bytes = (uint32_t)sizeof(*sp) + e->bytes;
        result = card_read_exact(read_fn, fd, sp->data, e->bytes,
                                 check_whole ? &whole_hash : NULL, &body_hash);
        if (result == FX_OK)
            result = clean_buffer_all(owner->platform->io.cache, owner->platform->io.context, sp->data, e->bytes);
        if (result != FX_OK) {
            free_budget(registry, free_fn, sp, (uint32_t)sizeof(*sp) + e->bytes);
            break;
        }
        atomic_store_explicit(&sp->next, local_head, memory_order_relaxed);
        local_head = sp;
        ++local_count;
        file_pos += e->bytes;
    }
    if (result == FX_OK && file_pos < hdr.file_bytes) {
        result = card_skip_hash(read_fn, fd, hdr.file_bytes - file_pos, scratch,
                                check_whole ? &whole_hash : NULL, &body_hash);
        file_pos = hdr.file_bytes;
    }
    if (result == FX_OK) {
        uint8_t extra = 0u; uint32_t got = 0u;
        uint32_t err = read_fn(fd, &extra, 1u, &got);
        if (err) result = FX_IO;
        else if (got) result = FX_BOUNDS; /* Trailing unhashed bytes after declared file_bytes. */
    }
    uint32_t closed = close_fn(fd);
    fx_capacity_release(&file_claim, closed);
    if (closed) result = FX_CLOSE;

    if (result == FX_OK) {
        uint8_t body_digest[32]; fx_sha256_final(&body_hash, body_digest);
        if (memcmp(body_digest, hdr.payload_sha256, 32u)) result = FX_INTEGRITY;
    }
    if (result == FX_OK && check_whole) {
        uint8_t whole_digest[32]; fx_sha256_final(&whole_hash, whole_digest);
        if (memcmp(whole_digest, decl->sha256, 32u)) result = FX_INTEGRITY;
    }
    if (result == FX_OK && !target_matched) {
        if (manifest) free_budget(registry, free_fn, manifest, manifest_bytes);
        free_pending_spans(registry, free_fn, local_head);
        return (decl->flags & FX_NOR_DECL_OPTIONAL) ? FX_OK : FX_CAPABILITY;
    }
    uint8_t *verify_buf = NULL;
    uint32_t verify_cap = NOR_SCRATCH_BYTES;
    if (result == FX_OK) {
        for (uint32_t i = 0u; i < active_entries; ++i) {
            if ((manifest[i].flags & FX_NOR_ENTRY_HAS_ORIG_SHA) && manifest[i].bytes > NOR_SCRATCH_BYTES) {
                verify_buf = alloc_budget(registry, alloc_fn, free_fn, NOR_VERIFY_STEP);
                if (verify_buf) verify_cap = NOR_VERIFY_STEP;
                break;
            }
        }
    }
    for (uint32_t i = 0u; i < active_entries && result == FX_OK; ++i) {
        const FxNorManifestEntry *e = &manifest[i];
        if (!(e->flags & FX_NOR_ENTRY_HAS_ORIG_SHA)) continue;
        uint32_t kind = (e->flags & FX_NOR_ENTRY_LIVE_DATA) ? FX_NOR_SPAN_LIVE_DATA : FX_NOR_SPAN_NOR;
        uint64_t va = (kind == FX_NOR_SPAN_LIVE_DATA) ? e->nor_offset : (g->mapped + (e->nor_offset - g->offset));
        result = verify_original_span(registry, port, va, e->bytes, kind, e->original_sha256,
                                      verify_buf ? verify_buf : scratch, verify_cap);
    }
    if (verify_buf) free_budget(registry, free_fn, verify_buf, NOR_VERIFY_STEP);
    if (manifest) free_budget(registry, free_fn, manifest, manifest_bytes);
    if (result == FX_OK && local_count > UINT32_MAX - *created) result = FX_BOUNDS;
    if (result != FX_OK) {
        free_pending_spans(registry, free_fn, local_head);
        return result;
    }
    while (local_head) {
        FxNorGlobalSpan *next = atomic_load_explicit(&local_head->next, memory_order_relaxed);
        atomic_store_explicit(&local_head->next, *pending_head, memory_order_relaxed);
        *pending_head = local_head;
        local_head = next;
    }
    *created += local_count;
    return FX_OK;
}
static FxResult auto_apply_module(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    FxPlatformOwner *owner, uint64_t *cookie) {
    if (!owner->module_image || !owner->module_segment_count || !owner->platform || !owner->platform->io.cache)
        return FX_STATE;
    /* Explicit FX_SEG_NOR_DECL detection (zero overhead & zero .rodata sniffing, P0-05). */
    uint32_t decl_segments = 0u;
    for (uint32_t i = 0u; i < owner->module_segment_count; ++i) {
        const FxSegment *seg = &owner->module_segments[i];
        if (seg->flags & FX_SEG_NOR_DECL) ++decl_segments;
    }
    if (!decl_segments) return FX_OK;
    if (!port->cpu_port) return FX_CAPABILITY;
    uintptr_t alloc_addr = function(owner, "rtos.memory.allocate");
    uintptr_t free_addr = function(owner, "rtos.memory.release");
    uintptr_t open_addr = function(owner, "camera.card.open");
    uintptr_t read_addr = function(owner, "camera.card.read");
    uintptr_t close_addr = function(owner, "camera.card.close");
    if (!alloc_addr || !free_addr || !open_addr || !read_addr || !close_addr) return FX_CAPABILITY;
    void *(*alloc_fn)(uint32_t, uint32_t) = (void *(*)(uint32_t, uint32_t))alloc_addr;
    void (*free_fn)(void *) = (void (*)(void *))free_addr;
    int32_t (*open_fn)(const char *, uint32_t, uint32_t) = (int32_t (*)(const char *, uint32_t, uint32_t))open_addr;
    uint32_t (*read_fn)(int32_t, void *, uint32_t, uint32_t *) = (uint32_t (*)(int32_t, void *, uint32_t, uint32_t *))read_addr;
    uint32_t (*close_fn)(int32_t) = (uint32_t (*)(int32_t))close_addr;

    FxNorGlobalSpan *pending = NULL;
    uint32_t created = 0u;
    FxResult result = FX_OK;
    for (uint32_t i = 0u; i < owner->module_segment_count && result == FX_OK; ++i) {
        const FxSegment *seg = &owner->module_segments[i];
        if (!(seg->flags & FX_SEG_NOR_DECL)) continue;
        if (seg->flags != (FX_READ | FX_SEG_NOR_DECL) || seg->file_bytes != seg->memory_bytes ||
            seg->memory_bytes < FX_NOR_DECL_HEADER_BYTES) {
            result = FX_BOUNDS; break;
        }
        const uint8_t *raw = owner->module_image + seg->image_offset;
        if (memcmp(raw, FX_NOR_DECL_MAGIC, 4u)) {
            result = FX_BOUNDS; break;
        }
        FxNorDeclHeader dh;
        memcpy(&dh, raw, sizeof(dh));
        if (dh.version != FX_NOR_DECL_VERSION || dh.total_bytes != seg->memory_bytes ||
            !dh.count || dh.count > FX_NOR_DECL_MAX_FILES ||
            FX_NOR_DECL_HEADER_BYTES + dh.count * FX_NOR_DECL_ENTRY_BYTES != dh.total_bytes) {
            result = FX_BOUNDS; break;
        }
        for (uint32_t j = 0u; j < dh.count && result == FX_OK; ++j) {
            FxNorDeclEntry entry;
            memcpy(&entry, raw + FX_NOR_DECL_HEADER_BYTES + j * FX_NOR_DECL_ENTRY_BYTES, sizeof(entry));
            result = load_external_nor(registry, port, owner, alloc_fn, free_fn,
                                       open_fn, read_fn, close_fn, &entry, &pending, &created);
        }
    }
    if (result != FX_OK) {
        free_pending_spans(registry, free_fn, pending);
        return result;
    }
    if (!created) return FX_OK;
    if (created > (UINT32_MAX - (uint32_t)sizeof(AutoBundle)) / (uint32_t)sizeof(FxNorGlobalSpan *)) {
        free_pending_spans(registry, free_fn, pending);
        return FX_BOUNDS;
    }
    uint32_t bundle_bytes = (uint32_t)sizeof(AutoBundle) + created * (uint32_t)sizeof(FxNorGlobalSpan *);
    AutoBundle *bundle = alloc_budget(registry, alloc_fn, free_fn, bundle_bytes);
    if (!bundle) {
        free_pending_spans(registry, free_fn, pending);
        return FX_BUDGET;
    }
    memset(bundle, 0, bundle_bytes);
    bundle->registry = registry; bundle->port = port; bundle->owner = owner;
    bundle->allocate = alloc_fn; bundle->release = free_fn; bundle->span_count = created;
    uint32_t idx = created;
    while (pending) {
        FxNorGlobalSpan *next = atomic_load_explicit(&pending->next, memory_order_relaxed);
        atomic_store_explicit(&pending->next, NULL, memory_order_relaxed);
        bundle->spans[--idx] = pending;
        pending = next;
    }
    result = global_apply_batch(registry, port, alloc_fn, free_fn,
        owner->platform->io.cache, owner->platform->io.context, bundle->spans, created, 1);
    if (result == FX_OK) {
        *cookie = (uintptr_t)bundle;
        return FX_OK;
    }
    if (result == FX_CLOSE) {
        bundle->uncertain = 1u;
        *cookie = (uintptr_t)bundle;
        return FX_CLOSE;
    }
    for (uint32_t k = 0u; k < created; ++k)
        free_budget(registry, free_fn, bundle->spans[k], (uint32_t)sizeof(*bundle->spans[k]) + bundle->spans[k]->bytes);
    free_budget(registry, free_fn, bundle, bundle_bytes);
    return result;
}
static FxResult auto_restore_module(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    FxPlatformOwner *owner, uint64_t *cookie) {
    AutoBundle *bundle = (void *)(uintptr_t)*cookie;
    if (!bundle || bundle->registry != registry || bundle->port != port || bundle->owner != owner) return FX_STALE;
    if (bundle->uncertain) return FX_CLOSE;
    if (bundle->restored) { *cookie = 0u; return FX_OK; }
    FxResult r = FX_OK;
    if (!bundle->unapplied) {
        r = global_apply_batch(registry, port, bundle->allocate, bundle->release,
            owner->platform->io.cache, owner->platform->io.context, bundle->spans, bundle->span_count, 0);
        if (r == FX_OK) bundle->unapplied = 1u;
        else if (r == FX_CLOSE) bundle->uncertain = 1u;
    }
    if (r == FX_OK) {
        uint32_t bundle_bytes = (uint32_t)sizeof(AutoBundle) + bundle->span_count * (uint32_t)sizeof(FxNorGlobalSpan *);
        int all_freed = 1;
        for (uint32_t k = 0u; k < bundle->span_count; ++k) {
            if (bundle->spans[k]) {
                if (unlink_and_free_span(registry, bundle->release, bundle->spans[k]))
                    bundle->spans[k] = NULL;
                else
                    all_freed = 0;
            }
        }
        if (!all_freed) return FX_BUSY;
        bundle->restored = 1u;
        free_budget(registry, bundle->release, bundle, bundle_bytes);
        *cookie = 0u;
    }
    return r;
}
FxResult fx_nor_redirect_resource(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    uint32_t op, FxPlatformOwner *owner, uint64_t token, uint64_t *cookie,
    const FxServiceRequest *q, FxServiceReply *a) {
    if (!registry || !port || !port->window || !port->describe || !owner || !cookie) return FX_ARGUMENT;
    if (op == FX_RESOURCE_AUTO_APPLY) return auto_apply_module(registry, port, owner, cookie);
    if (op == FX_RESOURCE_AUTO_RESTORE) return auto_restore_module(registry, port, owner, cookie);
    if (op == FX_RESOURCE_ATTACH) {
        uintptr_t alloc = function(owner, "rtos.memory.allocate"), free_fn = function(owner, "rtos.memory.release");
        if (!alloc || !free_fn || !owner->platform || !owner->platform->io.cache) return FX_CAPABILITY;
        Session setup = {.registry = registry, .allocate = (void *(*)(uint32_t, uint32_t))alloc,
                         .release = (void (*)(void *))free_fn};
        Session *s = allocate(&setup, (uint32_t)sizeof(*s));
        if (!s) return FX_BUDGET;
        memset(s, 0, sizeof(*s)); s->registry = registry; s->port = port; s->owner = owner; s->token = token;
        s->allocate = setup.allocate; s->release = (void (*)(void *))free_fn;
        *cookie = (uintptr_t)s; return FX_OK;
    }
    Session *s = (void *)(uintptr_t)*cookie;
    if (!s || s->registry != registry || s->port != port || s->owner != owner || s->token != token) return FX_STALE;
    if (op == FX_RESOURCE_PANIC) {
        /* Never run blocking NOR worker/MMU transactions on panic. */
        return FX_OK;
    }
    if (op == FX_RESOURCE_DETACH) {
        FxResult restored = restore(s);
        if (restored != FX_OK) return restored;
        if (!discard(s)) return FX_BUSY;
        free_budget(registry, s->release, s, (uint32_t)sizeof(*s)); *cookie = 0u;
        return FX_OK;
    }
    if (op != FX_RESOURCE_CALL || !q || !a || q->arg[3] || q->bytes > FX_SERVICE_BYTES) return FX_ARGUMENT;
    a->bytes = 0u; uint64_t command = q->arg[2]; FxResult result;
    if (command != FX_NOR_REDIRECT_BEGIN && command != FX_NOR_REDIRECT_FEED &&
        command != FX_NOR_REDIRECT_DESCRIBE && command != FX_NOR_REDIRECT_ADD_SPAN && q->bytes)
        return FX_ARGUMENT;
    if (command == FX_NOR_REDIRECT_QUERY) {
        uint32_t ops = port->cpu_port ? 0x3fffu : 0x21ffu;
        FxNorRedirectInfo info = {1u, sizeof(info), ops,
            FX_SERVICE_BYTES - (uint32_t)sizeof(FxNorRedirectFeed),
            FX_NOR_REDIRECT_BUDGET, atomic_load_explicit(&registry->used, memory_order_relaxed)};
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
        result = fx_nor_redirect_describe_overlay(registry, &info);
        if (result != FX_OK) return result;
        memcpy(a->data, &info, sizeof(info)); a->bytes = sizeof(info); return FX_OK;
    }
    if (command == FX_NOR_REDIRECT_DESCRIBE) {
        if (q->bytes != sizeof(FxNorRedirectIndex)) return FX_ARGUMENT;
        FxNorRedirectIndex index; memcpy(&index, q->data, sizeof(index));
        if (index.reserved) return FX_ARGUMENT;
        FxNorRedirectDescription description;
        result = describe_resource(port, index.value, &description);
        if (result != FX_OK) return result;
        memcpy(a->data, &description, sizeof(description)); a->bytes = sizeof(description); return FX_OK;
    }
    if (command == FX_NOR_REDIRECT_STATUS) {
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
