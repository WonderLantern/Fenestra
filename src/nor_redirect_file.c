#include "internal/nor_redirect_internal.h"
#include "fenestra_capacity.h"
#include "fenestra_port_card_shim.h"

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
    uint32_t is_multi, target_matched, active_entries, targets_bytes, manifest_bytes;
    uint64_t manifest_off, payload_lo, payload_hi;
} NorFilePlan;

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
    uint64_t bytes, uint8_t scratch[FXI_NOR_SCRATCH_BYTES], FxSha256 *whole, FxSha256 *body) {
    if (bytes > FX_NOR_REDIRECT_BUDGET) return FX_BOUNDS;
    uint32_t chunks = 0u;
    while (bytes) {
        if (++chunks > (uint32_t)(FX_NOR_REDIRECT_BUDGET / FXI_NOR_SCRATCH_BYTES) + 1u) return FX_IO;
        uint32_t step = bytes > FXI_NOR_SCRATCH_BYTES ? FXI_NOR_SCRATCH_BYTES : (uint32_t)bytes;
        FxResult r = card_read_exact(read_fn, fd, scratch, step, whole, body);
        if (r != FX_OK) return r;
        bytes -= step;
    }
    return FX_OK;
}

static FxResult verify_original_span(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    uint64_t va, uint32_t bytes, uint32_t kind, const uint8_t expected_sha256[32], uint8_t *buf, uint32_t buf_cap) {
    FxSha256 hash;
    fx_sha256_init(&hash);
    uint32_t done = 0u;
    while (done < bytes) {
        uint32_t step = bytes - done;
        if (step > buf_cap) step = buf_cap;
        FxResult r = fxi_nor_read_unmodified_va_retry(registry, port, va + done, buf, step, kind);
        if (r != FX_OK) return r;
        fx_sha256_update(&hash, buf, step);
        done += step;
    }
    uint8_t digest[32];
    fx_sha256_final(&hash, digest);
    return memcmp(digest, expected_sha256, 32u) == 0 ? FX_OK : FX_INTEGRITY;
}

static void free_pending_spans(FxNorRedirectRegistry *registry, void (*free_fn)(void *), FxNorGlobalSpan *head) {
    (void)free_fn;
    while (head) {
        FxNorGlobalSpan *next = atomic_load_explicit(&head->next, memory_order_relaxed);
        fxi_nor_free_budget(registry, head->retired.free_fn, head, head->retired.alloc_bytes);
        head = next;
    }
}

static FxResult parse_nor_header(const FxNorFileHeader *hdr, const uint8_t identity[32], NorFilePlan *plan) {
    memset(plan, 0, sizeof(*plan));
    plan->target_matched = 1u;
    if (memcmp(hdr->magic, FX_NOR_FILE_MAGIC, 4u) ||
        (hdr->version != FX_NOR_FILE_VERSION && hdr->version != FX_NOR_FILE_VERSION_2) ||
        hdr->header_bytes < FX_NOR_FILE_HEADER_BYTES || hdr->header_bytes > FX_NOR_FILE_HEADER_MAX ||
        (hdr->header_bytes & 7u) != 0u || hdr->reserved || hdr->file_bytes > FX_NOR_REDIRECT_BUDGET)
        return FX_BOUNDS;
    uint32_t allowed_hdr = (hdr->version >= FX_NOR_FILE_VERSION_2) ? FX_NOR_FILE_FLAG_MULTI_TARGET : 0u;
    if ((hdr->flags & FX_NOR_FILE_FLAG_MANDATORY_MASK) & ~allowed_hdr) return FX_CAPABILITY;
    if (hdr->flags & FX_NOR_FILE_FLAG_MULTI_TARGET) {
        plan->is_multi = 1u;
        if (!hdr->entry_count || hdr->entry_count > FX_NOR_FILE_MAX_TARGETS ||
            !fxi_nor_is_zero32(hdr->target_sha256))
            return FX_BOUNDS;
        plan->targets_bytes = hdr->entry_count * (uint32_t)sizeof(FxNorTargetEntry);
        if (hdr->file_bytes < (uint64_t)hdr->header_bytes + plan->targets_bytes) return FX_BOUNDS;
        return FX_OK;
    }
    if (!hdr->entry_count || hdr->entry_count > FX_NOR_FILE_MAX_ENTRIES) return FX_BOUNDS;
    if (memcmp(hdr->target_sha256, identity, 32u)) {
        plan->target_matched = 0u;
        return FX_OK;
    }
    plan->active_entries = hdr->entry_count;
    plan->manifest_bytes = plan->active_entries * (uint32_t)sizeof(FxNorManifestEntry);
    plan->manifest_off = hdr->header_bytes;
    plan->payload_lo = (uint64_t)hdr->header_bytes + plan->manifest_bytes;
    plan->payload_hi = hdr->file_bytes;
    return hdr->file_bytes < plan->payload_lo ? FX_BOUNDS : FX_OK;
}

static FxResult scan_multi_targets(FxNorRedirectRegistry *registry,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    uint32_t (*read_fn)(int32_t, void *, uint32_t, uint32_t *), int32_t fd,
    const FxNorFileHeader *hdr, const uint8_t identity[32], uint64_t *file_pos,
    FxSha256 *whole, FxSha256 *body, NorFilePlan *plan) {
    FxNorTargetEntry *targets = fxi_nor_alloc_budget(registry, alloc_fn, free_fn, plan->targets_bytes);
    if (!targets) return FX_BUDGET;
    FxResult result = card_read_exact(read_fn, fd, (uint8_t *)targets, plan->targets_bytes, whole, body);
    *file_pos += plan->targets_bytes;
    if (result == FX_OK) {
        uint64_t tcursor = *file_pos;
        uint32_t target_matched = 0u;
        target_matched = 0;
        for (uint32_t t = 0u; t < hdr->entry_count; ++t) {
            const FxNorTargetEntry *te = &targets[t];
            if (te->flags || fxi_nor_is_zero32(te->target_sha256) ||
                !te->entry_count || te->entry_count > FX_NOR_FILE_MAX_ENTRIES) {
                result = FX_BOUNDS;
                break;
            }
            for (uint32_t p = 0u; p < t; ++p)
                if (!memcmp(targets[p].target_sha256, te->target_sha256, 32u)) { result = FX_BOUNDS; break; }
            if (result != FX_OK) break;
            uint64_t mbytes = (uint64_t)te->entry_count * (uint64_t)sizeof(FxNorManifestEntry);
            if (te->manifest_offset < tcursor || te->manifest_offset > hdr->file_bytes ||
                mbytes > hdr->file_bytes - te->manifest_offset ||
                te->payload_offset < te->manifest_offset + mbytes ||
                te->payload_offset > hdr->file_bytes ||
                te->payload_bytes > hdr->file_bytes - te->payload_offset) {
                result = FX_BOUNDS;
                break;
            }
            if (!memcmp(te->target_sha256, identity, 32u)) {
                target_matched = 1u;
                plan->active_entries = te->entry_count;
                plan->manifest_bytes = (uint32_t)mbytes;
                plan->manifest_off = te->manifest_offset;
                plan->payload_lo = te->payload_offset;
                plan->payload_hi = te->payload_offset + te->payload_bytes;
            }
            tcursor = te->payload_offset + te->payload_bytes;
        }
        plan->target_matched = target_matched;
    }
    fxi_nor_free_budget(registry, free_fn, targets, plan->targets_bytes);
    return result;
}

static FxResult validate_nor_manifest(const FxNorRedirectPort *port, const FxNorFileHeader *hdr,
                                      const FxNorManifestEntry *manifest, const NorFilePlan *plan) {
    const FxNorGeometry *g = &port->window->geometry;
    uint32_t allowed_entry_flags = FX_NOR_ENTRY_HAS_ORIG_SHA |
        (hdr->version >= FX_NOR_FILE_VERSION_2 ? FX_NOR_ENTRY_LIVE_DATA : 0u);
    uint64_t prev_nor_end = 0u, prev_live_end = 0u, cursor = plan->payload_lo;
    int seen_nor = 0, seen_live = 0;
    for (uint32_t i = 0u; i < plan->active_entries; ++i) {
        const FxNorManifestEntry *e = &manifest[i];
        if ((e->flags & FX_NOR_ENTRY_FLAG_MANDATORY_MASK) & ~allowed_entry_flags) return FX_CAPABILITY;
        if (!e->bytes || e->reserved ||
            e->bytes > UINT32_MAX - (uint32_t)sizeof(FxNorGlobalSpan) ||
            e->nor_offset > UINT64_MAX - e->bytes)
            return FX_BOUNDS;
        if (e->flags & FX_NOR_ENTRY_LIVE_DATA) {
            if (!(e->flags & FX_NOR_ENTRY_HAS_ORIG_SHA)) return FX_INTEGRITY;
            if (seen_live && e->nor_offset < prev_live_end) return FX_BOUNDS;
            FxResult tr = fxi_nor_check_live_data_target(port, e->nor_offset, e->bytes);
            if (tr != FX_OK) return tr;
            prev_live_end = e->nor_offset + e->bytes;
            seen_live = 1;
        } else {
            if (seen_live || (seen_nor && e->nor_offset < prev_nor_end)) return FX_BOUNDS;
            if (!g->bytes || e->nor_offset < g->offset || e->nor_offset - g->offset > g->bytes ||
                e->bytes > g->bytes - (e->nor_offset - g->offset))
                return FX_BOUNDS;
            uint64_t va = g->mapped + (e->nor_offset - g->offset);
            FxResult tr = fxi_nor_check_span_target(port, va, e->bytes);
            if (tr != FX_OK) return tr;
            if (va < port->code_end && !(e->flags & FX_NOR_ENTRY_HAS_ORIG_SHA)) return FX_INTEGRITY;
            prev_nor_end = e->nor_offset + e->bytes;
            seen_nor = 1;
        }
        if (e->payload_offset < cursor || e->payload_offset > plan->payload_hi ||
            e->bytes > plan->payload_hi - e->payload_offset)
            return FX_BOUNDS;
        cursor = e->payload_offset + e->bytes;
    }
    return FX_OK;
}

static FxResult stream_nor_spans(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    FxPlatformOwner *owner, void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    uint32_t (*read_fn)(int32_t, void *, uint32_t, uint32_t *), int32_t fd,
    const FxNorManifestEntry *manifest, uint32_t active_entries, uint64_t *file_pos,
    uint8_t scratch[FXI_NOR_SCRATCH_BYTES], FxSha256 *whole, FxSha256 *body,
    FxNorGlobalSpan **local_head, uint32_t *local_count) {
    const FxNorGeometry *g = &port->window->geometry;
    for (uint32_t i = 0u; i < active_entries; ++i) {
        const FxNorManifestEntry *e = &manifest[i];
        if (e->payload_offset > *file_pos) {
            FxResult sr = card_skip_hash(read_fn, fd, e->payload_offset - *file_pos, scratch, whole, body);
            if (sr != FX_OK) return sr;
            *file_pos = e->payload_offset;
        }
        FxNorGlobalSpan *sp = fxi_nor_alloc_budget(registry, alloc_fn, free_fn, (uint32_t)sizeof(*sp) + e->bytes);
        if (!sp) return FX_BUDGET;
        memset(sp, 0, sizeof(*sp));
        sp->owner = owner;
        sp->kind = (e->flags & FX_NOR_ENTRY_LIVE_DATA) ? FXI_NOR_SPAN_LIVE_DATA : FXI_NOR_SPAN_NOR;
        sp->va = (sp->kind == FXI_NOR_SPAN_LIVE_DATA) ? e->nor_offset : (g->mapped + (e->nor_offset - g->offset));
        sp->bytes = e->bytes;
        if (e->flags & FX_NOR_ENTRY_HAS_ORIG_SHA) {
            sp->has_orig_sha = 1u;
            memcpy(sp->orig_sha256, e->original_sha256, 32u);
        }
        sp->retired.free_fn = free_fn;
        sp->retired.alloc_bytes = (uint32_t)sizeof(*sp) + e->bytes;
        FxResult r = card_read_exact(read_fn, fd, sp->data, e->bytes, whole, body);
        if (r == FX_OK)
            r = fxi_nor_clean_buffer_all(owner->platform->io.cache, owner->platform->io.context, sp->data, e->bytes);
        if (r != FX_OK) {
            fxi_nor_free_budget(registry, free_fn, sp, (uint32_t)sizeof(*sp) + e->bytes);
            return r;
        }
        atomic_store_explicit(&sp->next, *local_head, memory_order_relaxed);
        *local_head = sp;
        ++(*local_count);
        *file_pos += e->bytes;
    }
    return FX_OK;
}

static FxResult verify_manifest_originals(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    const FxNorManifestEntry *manifest, uint32_t active_entries, uint8_t scratch[FXI_NOR_SCRATCH_BYTES]) {
    const FxNorGeometry *g = &port->window->geometry;
    uint8_t *verify_buf = NULL;
    uint32_t verify_cap = FXI_NOR_SCRATCH_BYTES;
    for (uint32_t i = 0u; i < active_entries; ++i) {
        if ((manifest[i].flags & FX_NOR_ENTRY_HAS_ORIG_SHA) && manifest[i].bytes > FXI_NOR_SCRATCH_BYTES) {
            verify_buf = fxi_nor_alloc_budget(registry, alloc_fn, free_fn, FXI_NOR_VERIFY_STEP);
            if (verify_buf) verify_cap = FXI_NOR_VERIFY_STEP;
            break;
        }
    }
    FxResult result = FX_OK;
    for (uint32_t i = 0u; i < active_entries && result == FX_OK; ++i) {
        const FxNorManifestEntry *e = &manifest[i];
        if (!(e->flags & FX_NOR_ENTRY_HAS_ORIG_SHA)) continue;
        uint32_t kind = (e->flags & FX_NOR_ENTRY_LIVE_DATA) ? FXI_NOR_SPAN_LIVE_DATA : FXI_NOR_SPAN_NOR;
        uint64_t va = (kind == FXI_NOR_SPAN_LIVE_DATA) ? e->nor_offset : (g->mapped + (e->nor_offset - g->offset));
        result = verify_original_span(registry, port, va, e->bytes, kind, e->original_sha256,
                                      verify_buf ? verify_buf : scratch, verify_cap);
    }
    if (verify_buf) fxi_nor_free_budget(registry, free_fn, verify_buf, FXI_NOR_VERIFY_STEP);
    return result;
}

static FxResult load_nor_matched_body(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    FxPlatformOwner *owner, void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    uint32_t (*read_fn)(int32_t, void *, uint32_t, uint32_t *), int32_t fd,
    const FxNorFileHeader *hdr, const NorFilePlan *plan, uint64_t *file_pos,
    uint8_t scratch[FXI_NOR_SCRATCH_BYTES], FxSha256 *whole_ptr, FxSha256 *body_hash,
    FxNorManifestEntry **manifest_out, FxNorGlobalSpan **local_head, uint32_t *local_count) {
    FxResult result = FX_OK;
    if (plan->manifest_off > *file_pos) {
        result = card_skip_hash(read_fn, fd, plan->manifest_off - *file_pos, scratch, whole_ptr, body_hash);
        *file_pos = plan->manifest_off;
    }
    if (result == FX_OK) {
        *manifest_out = fxi_nor_alloc_budget(registry, alloc_fn, free_fn, plan->manifest_bytes);
        if (!*manifest_out) result = FX_BUDGET;
    }
    if (result == FX_OK) {
        result = card_read_exact(read_fn, fd, (uint8_t *)*manifest_out, plan->manifest_bytes, whole_ptr, body_hash);
        *file_pos += plan->manifest_bytes;
    }
    if (result == FX_OK) result = validate_nor_manifest(port, hdr, *manifest_out, plan);
    if (result == FX_OK)
        result = stream_nor_spans(registry, port, owner, alloc_fn, free_fn, read_fn, fd, *manifest_out,
                                  plan->active_entries, file_pos, scratch, whole_ptr, body_hash,
                                  local_head, local_count);
    return result;
}

static FxResult load_nor_finish_and_verify(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    uint32_t (*read_fn)(int32_t, void *, uint32_t, uint32_t *), uint32_t (*close_fn)(int32_t),
    int32_t fd, FxCapacityClaim *file_claim, const FxNorDeclEntry *decl, const FxNorFileHeader *hdr,
    const NorFilePlan *plan, uint64_t file_pos, uint8_t scratch[FXI_NOR_SCRATCH_BYTES],
    FxSha256 *whole_ptr, FxSha256 *body_hash, FxNorManifestEntry *manifest, FxResult result) {
    if (result == FX_OK && file_pos < hdr->file_bytes)
        result = card_skip_hash(read_fn, fd, hdr->file_bytes - file_pos, scratch, whole_ptr, body_hash);
    if (result == FX_OK) {
        uint8_t extra = 0u; uint32_t got = 0u;
        uint32_t err = read_fn(fd, &extra, 1u, &got);
        if (err) result = FX_IO;
        else if (got) result = FX_BOUNDS;
    }
    uint32_t closed = close_fn(fd);
    fx_capacity_release(file_claim, closed);
    if (closed) result = FX_CLOSE;
    if (result == FX_OK) {
        uint8_t digest[32];
        fx_sha256_final(body_hash, digest);
        if (memcmp(digest, hdr->payload_sha256, 32u)) result = FX_INTEGRITY;
    }
    if (result == FX_OK && whole_ptr) {
        uint8_t digest[32];
        fx_sha256_final(whole_ptr, digest);
        if (memcmp(digest, decl->sha256, 32u)) result = FX_INTEGRITY;
    }
    if (result == FX_OK && plan->target_matched)
        result = verify_manifest_originals(registry, port, alloc_fn, free_fn, manifest, plan->active_entries, scratch);
    return result;
}

static FxResult load_external_nor(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    FxPlatformOwner *owner, void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    int32_t (*open_fn)(const char *, uint32_t, uint32_t),
    uint32_t (*read_fn)(int32_t, void *, uint32_t, uint32_t *),
    uint32_t (*close_fn)(int32_t),
    const FxNorDeclEntry *decl, FxNorGlobalSpan **pending_head, uint32_t *created) {
    if (decl->reserved || (decl->flags & ~(FX_NOR_DECL_HAS_SHA256 | FX_NOR_DECL_OPTIONAL))) return FX_ARGUMENT;
    char native_path[160];
    if (!fx_nor_decl_native_path_drive(fx_port_active_drive(), decl->path, native_path)) return FX_ARGUMENT;
    int32_t fd = open_fn(native_path, 0u, 0u);
    FxCapacityClaim file_claim = fx_capacity_file_open(fx_capacity_find_card_domain(owner->capacity), fd);
    if ((uint32_t)fd == UINT32_C(0x80000010) || (uint32_t)fd == UINT32_C(0x80001001))
        return (decl->flags & FX_NOR_DECL_OPTIONAL) ? FX_OK : FX_EMPTY;
    if (fd < 0) return FX_IO;

    FxSha256 whole_hash, body_hash;
    FxSha256 *whole_ptr = (decl->flags & FX_NOR_DECL_HAS_SHA256) ? &whole_hash : NULL;
    if (whole_ptr) fx_sha256_init(whole_ptr);
    fx_sha256_init(&body_hash);

    FxNorFileHeader hdr;
    NorFilePlan plan = {0};
    FxNorManifestEntry *manifest = NULL;
    FxNorGlobalSpan *local_head = NULL;
    uint32_t local_count = 0u;
    uint8_t scratch[FXI_NOR_SCRATCH_BYTES];
    uint64_t file_pos = FX_NOR_FILE_HEADER_BYTES;

    FxResult result = card_read_exact(read_fn, fd, (uint8_t *)&hdr, (uint32_t)sizeof(hdr), whole_ptr, NULL);
    if (result == FX_OK) result = parse_nor_header(&hdr, owner->platform->identity, &plan);
    if (result == FX_OK && hdr.header_bytes > FX_NOR_FILE_HEADER_BYTES) {
        result = card_skip_hash(read_fn, fd, hdr.header_bytes - FX_NOR_FILE_HEADER_BYTES, scratch, whole_ptr, &body_hash);
        file_pos = hdr.header_bytes;
    }
    if (result == FX_OK && plan.is_multi)
        result = scan_multi_targets(registry, alloc_fn, free_fn, read_fn, fd, &hdr,
                                    owner->platform->identity, &file_pos, whole_ptr, &body_hash, &plan);
    if (result == FX_OK && plan.target_matched)
        result = load_nor_matched_body(registry, port, owner, alloc_fn, free_fn, read_fn, fd, &hdr, &plan,
                                       &file_pos, scratch, whole_ptr, &body_hash, &manifest, &local_head, &local_count);
    result = load_nor_finish_and_verify(registry, port, alloc_fn, free_fn, read_fn, close_fn, fd, &file_claim,
                                        decl, &hdr, &plan, file_pos, scratch, whole_ptr, &body_hash, manifest, result);
    if (manifest) fxi_nor_free_budget(registry, free_fn, manifest, plan.manifest_bytes);
    if (result == FX_OK && !plan.target_matched) {
        free_pending_spans(registry, free_fn, local_head);
        return (decl->flags & FX_NOR_DECL_OPTIONAL) ? FX_OK : FX_CAPABILITY;
    }
    if (result == FX_OK && local_count > UINT32_MAX - *created) result = FX_BOUNDS;
    if (result != FX_OK) { free_pending_spans(registry, free_fn, local_head); return result; }
    while (local_head) {
        FxNorGlobalSpan *next = atomic_load_explicit(&local_head->next, memory_order_relaxed);
        atomic_store_explicit(&local_head->next, *pending_head, memory_order_relaxed);
        *pending_head = local_head;
        local_head = next;
    }
    *created += local_count;
    return FX_OK;
}

FxResult fxi_nor_auto_apply_module(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    FxPlatformOwner *owner, uint64_t *cookie) {
    if (!owner->module_image || !owner->module_segment_count || !owner->platform || !owner->platform->io.cache)
        return FX_STATE;
    uint32_t decl_segments = 0u;
    for (uint32_t i = 0u; i < owner->module_segment_count; ++i)
        if (owner->module_segments[i].flags & FX_SEG_NOR_DECL) ++decl_segments;
    if (!decl_segments) return FX_OK;
    if (!port->cpu_port) return FX_CAPABILITY;
    uintptr_t alloc_addr = fxi_nor_find_function(owner, "rtos.memory.allocate");
    uintptr_t free_addr = fxi_nor_find_function(owner, "rtos.memory.release");
    uintptr_t open_addr = fxi_nor_find_function(owner, "camera.card.open");
    uintptr_t read_addr = fxi_nor_find_function(owner, "camera.card.read");
    uintptr_t close_addr = fxi_nor_find_function(owner, "camera.card.close");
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
            result = FX_BOUNDS;
            break;
        }
        const uint8_t *raw = owner->module_image + seg->image_offset;
        FxNorDeclHeader dh;
        memcpy(&dh, raw, sizeof(dh));
        if (memcmp(raw, FX_NOR_DECL_MAGIC, 4u) || dh.version != FX_NOR_DECL_VERSION ||
            dh.total_bytes != seg->memory_bytes || !dh.count || dh.count > FX_NOR_DECL_MAX_FILES ||
            FX_NOR_DECL_HEADER_BYTES + dh.count * FX_NOR_DECL_ENTRY_BYTES != dh.total_bytes) {
            result = FX_BOUNDS;
            break;
        }
        for (uint32_t j = 0u; j < dh.count && result == FX_OK; ++j) {
            FxNorDeclEntry entry;
            memcpy(&entry, raw + FX_NOR_DECL_HEADER_BYTES + j * FX_NOR_DECL_ENTRY_BYTES, sizeof(entry));
            result = load_external_nor(registry, port, owner, alloc_fn, free_fn,
                                       open_fn, read_fn, close_fn, &entry, &pending, &created);
        }
    }
    if (result != FX_OK) { free_pending_spans(registry, free_fn, pending); return result; }
    if (!created) return FX_OK;
    if (created > (UINT32_MAX - (uint32_t)sizeof(AutoBundle)) / (uint32_t)sizeof(FxNorGlobalSpan *)) {
        free_pending_spans(registry, free_fn, pending);
        return FX_BOUNDS;
    }
    uint32_t bundle_bytes = (uint32_t)sizeof(AutoBundle) + created * (uint32_t)sizeof(FxNorGlobalSpan *);
    AutoBundle *bundle = fxi_nor_alloc_budget(registry, alloc_fn, free_fn, bundle_bytes);
    if (!bundle) { free_pending_spans(registry, free_fn, pending); return FX_BUDGET; }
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
    result = fxi_nor_global_apply_batch(registry, port, alloc_fn, free_fn,
        owner->platform->io.cache, owner->platform->io.context, bundle->spans, created, 1);
    if (result == FX_OK || result == FX_CLOSE) {
        if (result == FX_CLOSE) bundle->uncertain = 1u;
        *cookie = (uintptr_t)bundle;
        return result;
    }
    for (uint32_t k = 0u; k < created; ++k)
        fxi_nor_free_budget(registry, free_fn, bundle->spans[k],
                            (uint32_t)sizeof(*bundle->spans[k]) + bundle->spans[k]->bytes);
    fxi_nor_free_budget(registry, free_fn, bundle, bundle_bytes);
    return result;
}

FxResult fxi_nor_auto_restore_module(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
    FxPlatformOwner *owner, uint64_t *cookie) {
    AutoBundle *bundle = (void *)(uintptr_t)*cookie;
    if (!bundle || bundle->registry != registry || bundle->port != port || bundle->owner != owner) return FX_STALE;
    if (bundle->uncertain) return FX_CLOSE;
    if (bundle->restored) { *cookie = 0u; return FX_OK; }
    FxResult r = FX_OK;
    if (!bundle->unapplied) {
        r = fxi_nor_global_apply_batch(registry, port, bundle->allocate, bundle->release,
            owner->platform->io.cache, owner->platform->io.context, bundle->spans, bundle->span_count, 0);
        if (r == FX_OK) bundle->unapplied = 1u;
        else if (r == FX_CLOSE) bundle->uncertain = 1u;
    }
    if (r == FX_OK) {
        uint32_t bundle_bytes = (uint32_t)sizeof(AutoBundle) + bundle->span_count * (uint32_t)sizeof(FxNorGlobalSpan *);
        int all_freed = 1;
        for (uint32_t k = 0u; k < bundle->span_count; ++k) {
            if (bundle->spans[k]) {
                if (fxi_nor_unlink_and_free_span(registry, bundle->release, bundle->spans[k]))
                    bundle->spans[k] = NULL;
                else
                    all_freed = 0;
            }
        }
        if (!all_freed) return FX_BUSY;
        bundle->restored = 1u;
        fxi_nor_free_budget(registry, bundle->release, bundle, bundle_bytes);
        *cookie = 0u;
    }
    return r;
}
