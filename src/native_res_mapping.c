#include "internal/native_resources_internal.h"
#include "fenestra_mapping.h"
#include "fenestra_mmu_context.h"
#include "fenestra_native_mmu.h"
#if defined(__aarch64__)
#include "fenestra_nor_cpu_native.h"
#endif

/* Stable owner storage backs the interval list. A partial failure keeps its
 * claim until RECLAIM. The registry lock also serializes shared pool bitmaps
 * used by selected-root views; original writers still need caller exclusion.
 * check_unmapped/owned release the MMU spinlock before mutate() re-acquires it
 * (brief TOCTOU window); MAP rollback verifies p_at == pa + off so concurrent
 * external mappings are never unmapped on failure. */
typedef struct {
    FxPlatformOwner *owner;
    uintptr_t state, table;
    uint32_t root;
} MappingBackend;

static uintptr_t mapping_state(FxPlatformOwner *o) {
    const FxNamedBinding *b = fx_platform_find(o, "rtos.mmu.context");
    return b && b->kind == FX_BIND_TABLE && b->bytes >= 0x39u ? (uintptr_t)b->address : 0u;
}

static uint32_t mapping_private(uintptr_t state) {
    return *(volatile uint8_t *)(state + 0x38u);
}

static FxResult mapping_error(FxServiceReply *a, int32_t code) {
    a->value[3] = (uint64_t)(int64_t)code;
    return code ? FX_IO : FX_OK;
}

static void mapping_bounds(uint64_t *va_limit, uint64_t *pa_limit) {
    FxNativeMmuGeometry geo;
    if (fx_native_mmu_geometry(&geo) == FX_OK) {
        *va_limit = geo.va_limit;
        *pa_limit = geo.pa_limit;
    } else {
        *va_limit = UINT64_C(0x8000000000);
        *pa_limit = UINT64_C(0x10000000000);
    }
}

static int mapping_root_capable(FxPlatformOwner *o) {
    const FxNamedBinding *b = fx_platform_find(o, "rtos.mmu.context");
    return b && b->bytes >= sizeof(FxNativeMmuContext) &&
           fxi_res_native(o, "rtos.mmu.context.map") &&
           fxi_res_native(o, "rtos.mmu.context.unmap") &&
           fxi_res_native(o, "rtos.mmu.context.protect") &&
           fxi_res_native(o, "rtos.mmu.context.translate") &&
           fxi_res_native(o, "rtos.mmu.context.attributes") &&
           fxi_res_native(o, "rtos.mmu.invalidate-all");
}

static FxResult mapping_backend(FxPlatformOwner *o, uint32_t root, MappingBackend *b) {
    uintptr_t state = mapping_state(o);
    if (!state) return FX_CAPABILITY;
    if (root > 3u && root != FX_MAPPING_ROOT_ALL) return FX_ARGUMENT;
    *b = (MappingBackend){.owner = o, .state = state, .root = root};
    if (!root) {
        memcpy(&b->table, (const void *)state, sizeof(b->table));
        return FX_OK;
    }
    if (!mapping_root_capable(o)) return FX_CAPABILITY;
    if (root == FX_MAPPING_ROOT_ALL) {
        memcpy(&b->table, (const void *)state, sizeof(b->table));
        return (!b->table || (b->table & 4095u)) ? FX_STATE : FX_OK;
    }
    const FxNativeMmuContext *source = (const void *)state;
    b->table = source->roots[root - 1u];
    return (!b->table || (b->table & 4095u)) ? FX_STATE : FX_OK;
}

static void mapping_view(const MappingBackend *b, FxNativeMmuContext *view) {
    *view = *(const FxNativeMmuContext *)b->state;
    view->root = b->table;
    view->private_roots = 0u;
    view->pages = fx_native_mmu_view_pages(view);
}

static void mapping_commit(const MappingBackend *b, const FxNativeMmuContext *before,
                           const FxNativeMmuContext *view) {
    /* Only OR newly allocated table bits back atomically so concurrent MMU
     * writers or NOR overlay splits are never clobbered. */
    FxNativeMmuContext *source = (void *)b->state;
    for (uint32_t k = 0u; k < sizeof(source->allocated); ++k) {
        uint8_t added = (uint8_t)(view->allocated[k] & ~before->allocated[k]);
        if (added) __atomic_fetch_or(&source->allocated[k], added, __ATOMIC_RELEASE);
    }
}

static int32_t mapping_translate(const MappingBackend *b, uint64_t va, uint64_t *pa) {
    if (!b->root)
        return ((int32_t (*)(uint64_t, uint64_t *))fxi_res_native(b->owner, "rtos.mmu.translate"))(va, pa);
    FxNativeMmuContext view;
    mapping_view(b, &view);
    return ((int32_t (*)(void *, uint64_t, uint64_t *, int32_t))
            fxi_res_native(b->owner, "rtos.mmu.context.translate"))(&view, va, pa, -1);
}

static int32_t mapping_attributes(const MappingBackend *b, uint64_t va, uint32_t *attributes) {
    if (!b->root)
        return ((int32_t (*)(uint64_t, uint32_t *))fxi_res_native(b->owner, "rtos.mmu.attributes"))(va, attributes);
    FxNativeMmuContext view;
    mapping_view(b, &view);
    return ((int32_t (*)(void *, uint64_t, uint32_t *, int32_t))
            fxi_res_native(b->owner, "rtos.mmu.context.attributes"))(&view, va, attributes, -1);
}

static uint32_t mapping_protection_attributes(uint32_t attributes) {
    attributes &= 0x9fffffffu;
    if (attributes & 0x20u) {
        if (attributes & 4u) attributes &= ~0x20u;
        else if (attributes & 8u) attributes &= ~8u;
    }
    return attributes;
}

static int32_t mapping_mutate_one(FxPlatformOwner *o, FxNativeMmuContext *view, uint32_t op,
                                  uint64_t va, uint64_t bytes, uint64_t pa, uint32_t attributes) {
    if (op == FX_MAPPING_MAP)
        return ((int32_t (*)(void *, uint64_t, uint64_t, uint64_t, uint32_t, uint32_t, int32_t))
                fxi_res_native(o, "rtos.mmu.context.map"))(view, va, bytes, pa, attributes & 0x9fffffffu, 0u, -1);
    if (op == FX_MAPPING_PROTECT)
        return ((int32_t (*)(void *, uint64_t, uint64_t, uint32_t, uint32_t, int32_t))
                fxi_res_native(o, "rtos.mmu.context.protect"))(view, va, bytes,
                                                               mapping_protection_attributes(attributes), 0u, -1);
    return ((int32_t (*)(void *, uint64_t, uint64_t, uint32_t, int32_t))
            fxi_res_native(o, "rtos.mmu.context.unmap"))(view, va, bytes, 0u, -1);
}

static int32_t mapping_save_protect_attrs(FxPlatformOwner *o, const FxNativeMmuContext *src,
                                          FxNativeMmuContext *view, const uint64_t *roots, uint32_t rcount,
                                          uint64_t va, uint64_t bytes,
                                          uint32_t saved_attr[FX_NOR_CPU_MAX_ROOTS],
                                          uint8_t uniform_attr[FX_NOR_CPU_MAX_ROOTS]) {
    uintptr_t attr_fn = fxi_res_native(o, "rtos.mmu.context.attributes");
    if (!attr_fn) return -1;
    int32_t code = 0;
    for (uint32_t i = 0u; i < rcount && !code; ++i) {
        view->root = (uintptr_t)roots[i];
        view->private_roots = 0u;
        view->pages = fx_native_mmu_view_pages(src);
        int32_t ar = ((int32_t (*)(void *, uint64_t, uint32_t *, int32_t))attr_fn)(view, va, &saved_attr[i], -1);
        if (ar) return ar;
        uniform_attr[i] = 1u;
        for (uint64_t off = 4096u; off < bytes; off += 4096u) {
            uint32_t pa_attr = 0u;
            ar = ((int32_t (*)(void *, uint64_t, uint32_t *, int32_t))attr_fn)(view, va + off, &pa_attr, -1);
            if (ar) return ar;
            if (pa_attr != saved_attr[i]) {
                uniform_attr[i] = 0u;
                return -1;
            }
        }
    }
    return code;
}

static int32_t mapping_reclaim_one_root(FxPlatformOwner *o, FxNativeMmuContext *view,
                                        uint64_t va, uint64_t bytes) {
    /* Walk mapped pages per root so an unmapped leading page (-26) never skips mapped tail pages. */
    uintptr_t tr = fxi_res_native(o, "rtos.mmu.context.translate");
    int32_t root_err = 0;
    for (uint64_t off = 0u; off < bytes && !root_err;) {
        uint64_t p_at = 0u;
        int32_t qr = ((int32_t (*)(void *, uint64_t, uint64_t *, int32_t))tr)(view, va + off, &p_at, -1);
        if (qr == -26) { off += 4096u; continue; }
        if (qr) { root_err = qr; break; }
        uint64_t run = 4096u;
        while (off + run < bytes) {
            uint64_t next_p = 0u;
            int32_t nq = ((int32_t (*)(void *, uint64_t, uint64_t *, int32_t))tr)(view, va + off + run, &next_p, -1);
            if (nq == -26) break;
            if (nq) { root_err = nq; break; }
            run += 4096u;
        }
        if (root_err) break;
        int32_t step = mapping_mutate_one(o, view, FX_MAPPING_RECLAIM, va + off, run, 0u, 0u);
        if (step && step != -26) root_err = step;
        off += run;
    }
    return root_err;
}

static void mapping_rollback_all_roots(FxPlatformOwner *o, const FxNativeMmuContext *src,
                                       FxNativeMmuContext *view, const uint64_t *roots, uint32_t touched_roots,
                                       uint32_t op, uint64_t va, uint64_t bytes, uint64_t pa,
                                       const uint32_t saved_attr[FX_NOR_CPU_MAX_ROOTS],
                                       const uint8_t uniform_attr[FX_NOR_CPU_MAX_ROOTS]) {
    uintptr_t tr = fxi_res_native(o, "rtos.mmu.context.translate");
    for (uint32_t j = 0u; j < touched_roots; ++j) {
        view->root = (uintptr_t)roots[j];
        view->private_roots = 0u;
        view->pages = fx_native_mmu_view_pages(src);
        if (op == FX_MAPPING_MAP) {
            for (uint64_t off = 0u; off < bytes; off += 4096u) {
                uint64_t p_at = 0u;
                if (((int32_t (*)(void *, uint64_t, uint64_t *, int32_t))tr)(view, va + off, &p_at, -1) == 0 &&
                    p_at == pa + off)
                    (void)mapping_mutate_one(o, view, FX_MAPPING_RECLAIM, va + off, 4096u, 0u, 0u);
            }
        } else if (op == FX_MAPPING_PROTECT && uniform_attr[j]) {
            (void)mapping_mutate_one(o, view, FX_MAPPING_PROTECT, va, bytes, 0u, saved_attr[j]);
        }
    }
}

static int32_t mapping_mutate_all_roots(const MappingBackend *b, FxNativeMmuContext *view, uint32_t op,
                                        uint64_t va, uint64_t bytes, uint64_t pa, uint32_t attributes) {
    FxNativeMmuContext *src = (void *)b->state;
    uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
    uint32_t rcount = 0u;
    if (fx_native_mmu_collect_roots_locked(src, roots, &rcount) != FX_OK) return -1;
    uint32_t saved_attr[FX_NOR_CPU_MAX_ROOTS] = {0};
    uint8_t uniform_attr[FX_NOR_CPU_MAX_ROOTS] = {0};
    int32_t code = 0;
    if (op == FX_MAPPING_PROTECT)
        code = mapping_save_protect_attrs(b->owner, src, view, roots, rcount, va, bytes, saved_attr, uniform_attr);
    uint32_t touched_roots = 0u;
    for (uint32_t i = 0u; i < rcount && (op == FX_MAPPING_RECLAIM || !code); ++i) {
        view->root = (uintptr_t)roots[i];
        view->private_roots = 0u;
        view->pages = fx_native_mmu_view_pages(src);
        if (op == FX_MAPPING_RECLAIM) {
            int32_t root_err = mapping_reclaim_one_root(b->owner, view, va, bytes);
            if (root_err && !code) code = root_err;
        } else {
            touched_roots = i + 1u;
            int32_t step = mapping_mutate_one(b->owner, view, op, va, bytes, pa, attributes);
            if (step) code = step;
        }
    }
    if (code && op != FX_MAPPING_RECLAIM)
        mapping_rollback_all_roots(b->owner, src, view, roots, touched_roots, op, va, bytes, pa,
                                   saved_attr, uniform_attr);
    return code;
}

static int32_t mapping_mutate(const MappingBackend *b, uint32_t op, uint64_t va,
                              uint64_t bytes, uint64_t pa, uint32_t attributes) {
    if (b->root || mapping_root_capable(b->owner)) {
        FxNativeMmuContext view, before;
        mapping_view(b, &view);
        before = view;
        uint64_t tok = 0u;
#if defined(__aarch64__)
        FxNativeMmuContext *source = (void *)b->state;
        uintptr_t spin_try = fxi_res_native(b->owner, "rtos.spinlock.try-lock");
        uintptr_t spin_unlock = fxi_res_native(b->owner, "rtos.spinlock.unlock");
        if (spin_try && spin_unlock) {
            tok = fx_native_mmu_lock_enter((int32_t (*)(void *))spin_try, source, &view);
            if (tok >> 63) return (int32_t)(int64_t)tok;
        }
#endif
        int32_t code = (b->root == FX_MAPPING_ROOT_ALL)
            ? mapping_mutate_all_roots(b, &view, op, va, bytes, pa, attributes)
            : mapping_mutate_one(b->owner, &view, op, va, bytes, pa, attributes);
#if defined(__aarch64__)
        if (tok) {
            int64_t ur = fx_native_mmu_lock_leave(tok, (int32_t (*)(void *))spin_unlock, source, &view);
            if (!code && ur) code = (int32_t)ur;
            return code;
        }
#else
        (void)tok;
#endif
        mapping_commit(b, &before, &view);
        return code;
    }
    if (op == FX_MAPPING_MAP)
        return ((int32_t (*)(uint64_t, uint64_t, uint64_t, uint32_t))
                fxi_res_native(b->owner, "rtos.mmu.map"))(va, bytes, pa, attributes & 0x9fffffffu);
    if (op == FX_MAPPING_PROTECT)
        return ((int32_t (*)(uint64_t, uint64_t, uint32_t))
                fxi_res_native(b->owner, "rtos.mmu.protect"))(va, bytes, (attributes & 0x9fffffffu) | 0x20000000u);
    return ((int32_t (*)(uint64_t, uint64_t))fxi_res_native(b->owner, "rtos.mmu.unmap"))(va, bytes);
}

static void mapping_invalidate(const MappingBackend *b, uint64_t address, uint64_t bytes) {
    if (b->root) ((void (*)(void))fxi_res_native(b->owner, "rtos.mmu.invalidate-all"))();
    else ((void (*)(uint64_t, uint64_t))fxi_res_native(b->owner, "rtos.mmu.invalidate"))(address, bytes);
}

static FxResult mapping_query_address(FxPlatformOwner *o, uint32_t root,
                                      const FxMappingRequest *r, FxServiceReply *a) {
    if (r->handle || r->physical || r->bytes || r->attributes) return FX_ARGUMENT;
    uint64_t va_limit = 0u, pa_limit = 0u;
    mapping_bounds(&va_limit, &pa_limit);
    if (r->address >= va_limit) return FX_BOUNDS;
    MappingBackend b;
    FxResult result = mapping_backend(o, root, &b);
    if (result != FX_OK) return result;
    if (!root && (!fxi_res_native(o, "rtos.mmu.translate") || !fxi_res_native(o, "rtos.mmu.attributes")))
        return FX_CAPABILITY;
    uint64_t pa = 0u;
    int32_t code = mapping_translate(&b, r->address, &pa);
    if (code) return mapping_error(a, code);
    uint32_t attributes = 0u;
    code = mapping_attributes(&b, r->address, &attributes);
    if (!code) {
        a->value[0] = pa;
        a->value[1] = attributes;
    }
    return mapping_error(a, code);
}

static FxResult mapping_hold(FxResState *s, FxResMapping *m) {
    m->released = 1u;
    fx_capacity_retain(&m->claim);
    return fxi_res_retain_object(&s->mapping, m->token, s->mappings, m->bytes);
}

static FxResult mapping_scan_unmapped_one(const MappingBackend *b, uint64_t va, uint64_t bytes, FxServiceReply *a) {
    for (uint64_t offset = 0u; offset < bytes; offset += 4096u) {
        uint64_t pa = 0u;
        int32_t code = mapping_translate(b, va + offset, &pa);
        if (!code) return FX_BUSY;
        if (code != -26) return mapping_error(a, code);
    }
    return FX_OK;
}

static FxResult mapping_scan_owned_one(const MappingBackend *b, const FxResMapping *m,
                                       uint32_t op, FxServiceReply *a) {
    for (uint64_t offset = 0u; offset < m->bytes; offset += 4096u) {
        uint64_t pa = 0u;
        int32_t code = mapping_translate(b, m->address + offset, &pa);
        if (!code && pa != m->physical + offset) return FX_INTEGRITY;
        if (code && (code != -26 || op == FX_MAPPING_PROTECT)) return mapping_error(a, code);
    }
    return FX_OK;
}

static FxResult mapping_check_pages(const MappingBackend *b, const FxResMapping *m,
                                    uint64_t va, uint64_t bytes, uint32_t op, FxServiceReply *a) {
    FxNativeMmuContext *source = (void *)b->state;
    uint64_t tok = 0u;
    uintptr_t spin_try = 0u, spin_unlock = 0u;
#if defined(__aarch64__)
    if (b->root) {
        spin_try = fxi_res_native(b->owner, "rtos.spinlock.try-lock");
        spin_unlock = fxi_res_native(b->owner, "rtos.spinlock.unlock");
        if (spin_try && spin_unlock) {
            tok = fx_native_mmu_lock_enter((int32_t (*)(void *))spin_try, source, NULL);
            if (tok >> 63) return mapping_error(a, (int32_t)(int64_t)tok);
        }
    }
#endif
    FxResult res = FX_OK;
    if (b->root == FX_MAPPING_ROOT_ALL) {
        uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
        uint32_t rcount = 0u;
        res = fx_native_mmu_collect_roots_locked(source, roots, &rcount);
        for (uint32_t i = 0u; res == FX_OK && i < rcount; ++i) {
            MappingBackend rb = *b;
            rb.table = (uintptr_t)roots[i];
            rb.root = 1u;
            res = m ? mapping_scan_owned_one(&rb, m, op, a) : mapping_scan_unmapped_one(&rb, va, bytes, a);
        }
    } else {
        res = m ? mapping_scan_owned_one(b, m, op, a) : mapping_scan_unmapped_one(b, va, bytes, a);
    }
#if defined(__aarch64__)
    if (tok && spin_unlock) {
        int64_t ur = fx_native_mmu_lock_leave(tok, (int32_t (*)(void *))spin_unlock, source, NULL);
        if (res == FX_OK && ur) res = mapping_error(a, (int32_t)ur);
    }
#else
    (void)tok; (void)spin_try; (void)spin_unlock;
#endif
    return res;
}

static FxResult mapping_locked_map(FxPlatformOwner *o, FxResState *s, uint32_t root, uint64_t writer_lock,
                                   const FxMappingRequest *r, FxServiceReply *a, FxNativeMappingRegistry *registry,
                                   FxResMapping *reserved, uint64_t handle) {
    uint64_t va_limit = 0u, pa_limit = 0u;
    mapping_bounds(&va_limit, &pa_limit);
    if (r->handle || !r->bytes || r->bytes > FX_MAPPING_MAX_BYTES || ((r->address | r->physical | r->bytes) & 4095u) ||
        r->address > va_limit - r->bytes || r->physical > pa_limit - r->bytes)
        return FX_BOUNDS;
    MappingBackend b;
    FxResult result = mapping_backend(o, root, &b);
    if (result != FX_OK) return result;
    if (!root && mapping_private(b.state)) return FX_STATE;
    if (!root && !fxi_res_native(o, "rtos.mmu.map")) return FX_CAPABILITY;
    if (!reserved || !handle) return FX_STATE;
    for (FxResMapping *m = registry->claims; m; m = m->next)
        if ((m->table == b.table || m->root == FX_MAPPING_ROOT_ALL || root == FX_MAPPING_ROOT_ALL) &&
            r->address < m->address + m->bytes && m->address < r->address + r->bytes)
            return FX_BUSY;
    result = mapping_check_pages(&b, NULL, r->address, r->bytes, FX_MAPPING_MAP, a);
    if (result != FX_OK) return result;
    *reserved = (FxResMapping){
        .next = registry->claims, .token = handle, .address = r->address, .physical = r->physical,
        .bytes = r->bytes, .table = b.table, .root = root, .writer_lock = writer_lock,
    };
    registry->claims = reserved;
    reserved->claim = fx_capacity_acquire(fx_capacity_find(o->capacity, "mmu.claimed-bytes"), reserved->bytes);
    fxi_res_acquired(s->mappings, reserved->bytes);
    int32_t code = mapping_mutate(&b, FX_MAPPING_MAP, r->address, r->bytes, r->physical, r->attributes);
    mapping_invalidate(&b, r->address, r->bytes);
    if (code) {
        fx_capacity_failed(reserved->claim.domain, (uint32_t)code);
        (void)mapping_hold(s, reserved);
    }
    a->value[0] = reserved->token;
    a->value[1] = reserved->address;
    a->value[2] = reserved->bytes;
    return mapping_error(a, code);
}

static int32_t mapping_reclaim_runs(const MappingBackend *b, const FxResMapping *m) {
    /* Coalesce contiguous mapped runs so reclaim takes the MMU spinlock
     * once per contiguous range instead of once per 4 KiB page (P2-4). */
    int32_t code = 0;
    uint64_t offset = 0u;
    while (offset < m->bytes) {
        uint64_t pa = 0u;
        int32_t query = mapping_translate(b, m->address + offset, &pa);
        if (query == -26) { offset += 4096u; continue; }
        if (query) return query;
        uint64_t run = 4096u;
        while (offset + run < m->bytes) {
            uint64_t next_pa = 0u;
            int32_t nq = mapping_translate(b, m->address + offset + run, &next_pa);
            if (nq == -26) break;
            if (nq) return nq;
            run += 4096u;
        }
        code = mapping_mutate(b, FX_MAPPING_RECLAIM, m->address + offset, run, 0u, 0u);
        if (code) return code;
        offset += run;
    }
    return code;
}

static FxResult mapping_locked_existing(FxPlatformOwner *o, FxResState *s, uint32_t op,
                                        const FxMappingRequest *r, FxServiceReply *a,
                                        FxResMapping **completed) {
    FxResMapping *m = fx_slot_pool_get(&s->mapping, r->handle);
    if (!m) return FX_STALE;
    if (r->address || r->physical || r->bytes || (op != FX_MAPPING_PROTECT && r->attributes)) return FX_ARGUMENT;
    if (op == FX_MAPPING_RELEASE) return mapping_hold(s, m);
    if (op != FX_MAPPING_PROTECT && op != FX_MAPPING_RECLAIM) return FX_ARGUMENT;
    if (m->released && op == FX_MAPPING_PROTECT) return FX_STALE;
    MappingBackend b;
    FxResult result = mapping_backend(o, m->root, &b);
    if (result != FX_OK) return result;
    if (b.table != m->table) return FX_INTEGRITY;
    if (!b.root && mapping_private(b.state)) return FX_STATE;
    if (!b.root && !fxi_res_native(o, op == FX_MAPPING_PROTECT ? "rtos.mmu.protect" : "rtos.mmu.unmap"))
        return FX_CAPABILITY;
    result = mapping_check_pages(&b, m, 0u, 0u, op, a);
    if (result != FX_OK) return result;
    int32_t code = (op == FX_MAPPING_PROTECT || b.root == FX_MAPPING_ROOT_ALL)
        ? mapping_mutate(&b, op, m->address, m->bytes, 0u, r->attributes)
        : mapping_reclaim_runs(&b, m);
    mapping_invalidate(&b, m->address, m->bytes);
    if (!code && op == FX_MAPPING_RECLAIM) *completed = m;
    if (code) {
        fx_capacity_release(&m->claim, (uint32_t)code);
        (void)mapping_hold(s, m);
    }
    return mapping_error(a, code);
}

static FxResult mapping_locked(FxPlatformOwner *o, FxResState *s, uint32_t op, uint32_t root, uint64_t writer_lock,
                               const FxMappingRequest *r, FxServiceReply *a, FxNativeMappingRegistry *registry,
                               FxResMapping *reserved, uint64_t handle, FxResMapping **completed) {
    if (!fxi_res_native(o, "rtos.mmu.invalidate") || !fxi_res_native(o, "rtos.mmu.translate"))
        return FX_CAPABILITY;
    if (op == FX_MAPPING_MAP)
        return mapping_locked_map(o, s, root, writer_lock, r, a, registry, reserved, handle);
    return mapping_locked_existing(o, s, op, r, a, completed);
}

static FxResult mapping_query_info(FxPlatformOwner *o, FxResState *s, uintptr_t state,
                                   const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[3]) return FX_ARGUMENT;
    FxMappingInfo info = {
        .abi = 1u, .bytes = sizeof(info), .operations = 0x7eu,
        .capacity = fx_slot_pool_limit(&s->mapping), .max_bytes = FX_MAPPING_MAX_BYTES,
        .page_bytes = 4096u, .private_roots = mapping_private(state),
    };
    if (mapping_root_capable(o))
        info.operations |= (1u << FX_MAPPING_MAP_ROOT) | (1u << FX_MAPPING_TRANSLATE_ROOT) | (1u << FX_MAPPING_ALL_ROOTS);
    if (fxi_res_native(o, "rtos.spinlock.try-lock") && fxi_res_native(o, "rtos.spinlock.unlock"))
        info.operations |= (1u << FX_MAPPING_MAP_LOCKED) | (1u << FX_MAPPING_TRANSLATE_LOCKED);
    info.retained = s->mapping.retained;
    info.active = s->mapping.used - s->mapping.retained;
    memcpy(a->data, &info, sizeof(info));
    a->bytes = sizeof(info);
    return FX_OK;
}

static FxResult mapping_decode_req(const FxServiceRequest *q, uint64_t *op_io, uint32_t *root_out,
                                   uint64_t *writer_lock_out, FxMappingRequest *r_out) {
    uint64_t op = *op_io;
    if (q->arg[3]) return FX_ARGUMENT;
    if (op == FX_MAPPING_MAP_LOCKED || op == FX_MAPPING_TRANSLATE_LOCKED) {
        if (q->bytes != sizeof(FxMappingLockedRequest)) return FX_ARGUMENT;
        FxMappingLockedRequest sel;
        memcpy(&sel, q->data, sizeof(sel));
        if ((sel.root > 2u && sel.root != UINT32_MAX && sel.root != FX_MAPPING_ROOT_ALL) ||
            sel.reserved || !sel.writer_lock || (sel.writer_lock & 7u))
            return FX_ARGUMENT;
        *root_out = sel.root == UINT32_MAX ? 0u : sel.root == FX_MAPPING_ROOT_ALL ? FX_MAPPING_ROOT_ALL : sel.root + 1u;
        *r_out = sel.mapping;
        *writer_lock_out = sel.writer_lock;
        *op_io = op == FX_MAPPING_MAP_LOCKED ? FX_MAPPING_MAP : FX_MAPPING_TRANSLATE;
    } else if (op == FX_MAPPING_MAP_ROOT || op == FX_MAPPING_TRANSLATE_ROOT) {
        if (q->bytes != sizeof(FxMappingRootRequest)) return FX_ARGUMENT;
        FxMappingRootRequest sel;
        memcpy(&sel, q->data, sizeof(sel));
        if ((sel.root > 2u && sel.root != FX_MAPPING_ROOT_ALL) || sel.reserved) return FX_ARGUMENT;
        *root_out = sel.root == FX_MAPPING_ROOT_ALL ? FX_MAPPING_ROOT_ALL : sel.root + 1u;
        *r_out = sel.mapping;
        *op_io = op == FX_MAPPING_MAP_ROOT ? FX_MAPPING_MAP : FX_MAPPING_TRANSLATE;
    } else {
        if (q->bytes != sizeof(*r_out)) return FX_ARGUMENT;
        memcpy(r_out, q->data, sizeof(*r_out));
    }
    if (r_out->reserved || *op_io < FX_MAPPING_MAP || *op_io > FX_MAPPING_RECLAIM) return FX_ARGUMENT;
    if (*op_io == FX_MAPPING_TRANSLATE && *root_out == FX_MAPPING_ROOT_ALL) return FX_ARGUMENT;
    return FX_OK;
}

static FxResult mapping_exec_under_lock(FxPlatformOwner *o, FxResState *s, FxNativeMappingRegistry *registry,
                                        uint64_t op, uint32_t root, uint64_t writer_lock,
                                        const FxMappingRequest *r, FxServiceReply *a,
                                        FxResMapping *reserved, uint64_t handle) {
    FxMappingLockStatus status = {.result = FX_STATE};
    FxResult result = FX_OK;
    FxResMapping *completed = 0;
    FxCapacityClaim released_claim = {0};
    uintptr_t acquire = 0u, release = 0u;
    if (writer_lock) {
        acquire = fxi_res_native(o, "rtos.spinlock.try-lock");
        release = fxi_res_native(o, "rtos.spinlock.unlock");
        if (!acquire || !release) {
            atomic_store_explicit(&registry->lock, 0u, memory_order_release);
            if (reserved) (void)fx_slot_pool_release(&s->mapping, handle);
            return FX_CAPABILITY;
        }
        status.acquire = ((int32_t (*)(uintptr_t))acquire)((uintptr_t)writer_lock);
    }
    if (status.acquire) {
        a->value[3] = (uint64_t)(int64_t)status.acquire;
        result = status.acquire == -1009 ? FX_BUSY : FX_IO;
    } else {
        result = (op == FX_MAPPING_TRANSLATE)
            ? mapping_query_address(o, root, r, a)
            : mapping_locked(o, s, (uint32_t)op, root, writer_lock, r, a, registry, reserved, handle, &completed);
        if (writer_lock) {
            status.result = (uint32_t)result;
            status.release = ((int32_t (*)(uintptr_t))release)((uintptr_t)writer_lock);
            if (status.release) {
                if (!a->value[3]) a->value[3] = (uint64_t)(int64_t)status.release;
                result = FX_IO;
                FxResMapping *uncertain = completed ? completed
                    : (reserved && reserved->token) ? reserved : fx_slot_pool_get(&s->mapping, r->handle);
                if (uncertain) {
                    fx_capacity_release(&uncertain->claim, (uint32_t)status.release);
                    (void)mapping_hold(s, uncertain);
                }
            }
        }
    }
    if (writer_lock) {
        memcpy(a->data, &status, sizeof(status));
        a->bytes = sizeof(status);
    }
    if (completed && !status.release) {
        FxResMapping **link = &registry->claims;
        while (*link && *link != completed) link = &(*link)->next;
        if (*link) *link = completed->next;
        released_claim = completed->claim;
        (void)fxi_res_release_object(&s->mapping, completed->token, s->mappings, completed->bytes);
    }
    atomic_store_explicit(&registry->lock, 0u, memory_order_release);
    if (reserved && !reserved->token) (void)fx_slot_pool_release(&s->mapping, handle);
    fx_capacity_release(&released_claim, 0u);
    return result;
}

FxResult fxi_res_mapping_call(FxPlatformOwner *o, FxResState *s,
                              const FxServiceRequest *q, FxServiceReply *a) {
    uintptr_t state = mapping_state(o);
    if (!state) return FX_CAPABILITY;
    uint64_t op = q->arg[2], writer_lock = 0u;
    uint32_t root = 0u;
    if (op == FX_MAPPING_QUERY) return mapping_query_info(o, s, state, q, a);
    FxMappingRequest r;
    FxResult dec = mapping_decode_req(q, &op, &root, &writer_lock, &r);
    if (dec != FX_OK) return dec;
    if (op == FX_MAPPING_TRANSLATE && !root && !writer_lock) return mapping_query_address(o, 0u, &r, a);
    uint32_t zero = 0u;
    FxNativeMappingRegistry *registry = fx_native_mappings();
    if (!registry) return FX_STATE;
    if (atomic_load_explicit(&registry->lock, memory_order_acquire)) return FX_BUSY;
    FxResMapping *reserved = 0;
    uint64_t handle = 0u;
    if (op == FX_MAPPING_MAP) {
        void *item = 0;
        FxResult prepared = fxi_res_slot(o, &s->mapping, &item, &handle);
        if (prepared != FX_OK) return prepared;
        reserved = item;
    }
    if (!atomic_compare_exchange_strong_explicit(&registry->lock, &zero, 1u,
                                                 memory_order_acquire, memory_order_relaxed)) {
        if (reserved) (void)fx_slot_pool_release(&s->mapping, handle);
        return FX_BUSY;
    }
    if (op == FX_MAPPING_PROTECT || op == FX_MAPPING_RECLAIM) {
        FxResMapping *m = fx_slot_pool_get(&s->mapping, r.handle);
        if (m) writer_lock = m->writer_lock;
    }
    return mapping_exec_under_lock(o, s, registry, op, root, writer_lock, &r, a, reserved, handle);
}
