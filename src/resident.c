#include "fenestra_memory.h"
#include "fenestra_resident.h"

struct FxResident {
    FxPlatformOwner owner;
    FxServiceOwner service;
    FxNativeBootstrap bootstrap;
    FxNativeExports exports;
    FxResidentHost host;
    FxModule module;
    FxDiscoveredModule entry;
    void *allocation;
    uint8_t *image;
    _Atomic uint32_t phase, error, stop, request_lock, poll_lock, state_lock;
    _Atomic uint64_t detail;
    _Atomic uint32_t notified, torn_down;
    uint64_t last_pulse_ms;
    uint32_t pulse_valid;
};
static void state_lock_acquire(FxResident *r) {
    uint32_t zero = 0u;
    while (!atomic_compare_exchange_weak_explicit(&r->state_lock, &zero, 1u,
                                                  memory_order_acquire, memory_order_relaxed)) {
        zero = 0u;
#if defined(__aarch64__)
        __asm__ volatile("yield" ::: "memory");
#endif
    }
}
static void state_lock_release(FxResident *r) {
    atomic_store_explicit(&r->state_lock, 0u, memory_order_release);
}
static FxResult record_fault_locked(FxResident *r, FxResult error, uint64_t detail, int force_quiesced,
                                    int *did_transition) {
    if (error == FX_OK)
        error = FX_STATE;
    uint32_t cur_phase = atomic_load_explicit(&r->phase, memory_order_relaxed);
    if (cur_phase == FX_RESIDENT_STOPPED)
        return FX_STATE;
    uint32_t cur_err = atomic_load_explicit(&r->error, memory_order_relaxed);
    if (cur_err) {
        if (cur_phase != FX_RESIDENT_FAULT)
            atomic_store_explicit(&r->phase, FX_RESIDENT_FAULT, memory_order_release);
        (void)fx_resident_request_stop_edge(r, 1u);
        return (FxResult)cur_err;
    }
    uint32_t owner_phase = atomic_load_explicit(&r->owner.phase, memory_order_acquire);
    if (owner_phase == FX_OWNER_QUIESCED && !force_quiesced)
        return FX_STATE;
    FxResult chosen = error;
    if (owner_phase != FX_OWNER_QUIESCED) {
        int latched = fx_owner_latch_fault(&r->owner, error);
        if (!latched && !force_quiesced)
            return FX_STATE;
        if (latched == 2) {
            uint32_t first = atomic_load_explicit(&r->owner.first_error, memory_order_acquire);
            if (first)
                chosen = (FxResult)first;
        }
    } else {
        uint32_t first = atomic_load_explicit(&r->owner.first_error, memory_order_acquire);
        if (first)
            chosen = (FxResult)first;
    }
    atomic_store_explicit(&r->detail, detail, memory_order_relaxed);
    atomic_store_explicit(&r->error, (uint32_t)chosen, memory_order_release);
    (void)fx_resident_request_stop_edge(r, 1u);
    atomic_store_explicit(&r->phase, FX_RESIDENT_FAULT, memory_order_release);
    if (did_transition)
        *did_transition = 1;
    return chosen;
}
static FxResult dispatch(void *context, const FxServiceRequest *q, FxServiceReply *a) {
    FxResident *r = context;
    uint64_t before = fx_platform_ui_stamp(&r->owner);
    FxResult result = fx_platform_dispatch(&r->owner, q, a);
    if (r->host.refresh_ui && fx_platform_ui_changed(&r->owner, before))
        r->host.refresh_ui(&r->owner);
    return result;
}
static FxResult stop_services(void *context, uint32_t panic) {
    return fx_platform_stop(&((FxResident *)context)->owner, panic);
}
static FxResult resolve(void *context, const char *name, uint32_t version, FxBindingInfo *out) {
    FxResident *r = context;
    if (!name || !out || !version)
        return FX_ARGUMENT;
    const FxNamedBinding *b = fx_platform_find(&r->owner, name);
    if (!b || b->version < version)
        return FX_CAPABILITY;
    memset(out, 0, sizeof(*out));
    uint32_t n = 0u;
    while (n < sizeof(out->name) && name[n])
        ++n;
    if (n == sizeof(out->name))
        return FX_BOUNDS;
    memcpy(out->name, name, n);
    out->kind = b->kind;
    out->abi = b->abi;
    out->version = b->version;
    out->flags = b->flags;
    out->capabilities = b->capabilities;
    out->bytes = b->bytes;
    out->available = 1u;
    out->address = b->address;
    memcpy(out->original, b->original, sizeof(out->original));
    return FX_OK;
}
static FxResult request(void *context, const FxServiceRequest *q, FxServiceReply *a) {
    FxResident *r = context;
    if (!q || !a)
        return FX_ARGUMENT;
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong_explicit(&r->request_lock, &zero, 1u, memory_order_acquire,
                                                 memory_order_relaxed))
        return FX_BUSY;
    FxServiceRequest copy = *q;
    copy.generation = r->owner.generation;
    if (r->service.last_sequence == UINT32_MAX) {
        atomic_store_explicit(&r->request_lock, 0u, memory_order_release);
        return FX_BUDGET;
    }
    copy.sequence = r->service.last_sequence + 1u;
    FxResult result = fx_service_dispatch(&r->service, &copy, a);
    a->sequence = q->sequence;
    atomic_store_explicit(&r->request_lock, 0u, memory_order_release);
    return result;
}
static FxResult record_fault_ex(FxResident *r, FxResult error, uint64_t detail, int wake) {
    if (error == FX_OK)
        return FX_ARGUMENT;
    int did_transition = 0;
    state_lock_acquire(r);
    FxResult recorded = record_fault_locked(r, error, detail, 0, &did_transition);
    state_lock_release(r);
    if (wake && did_transition)
        fx_platform_wake(&r->owner);
    return recorded;
}
static FxResult record_fault(void *context, FxResult error, uint64_t detail) {
    return record_fault_ex(context, error, detail, 1);
}
static void sync_owner_fault(FxResident *r, int wake) {
    if (atomic_load_explicit(&r->owner.phase, memory_order_acquire) != FX_OWNER_FAULT)
        return;
    uint32_t stop = atomic_load_explicit(&r->stop, memory_order_acquire);
    if (stop >= 2u && atomic_load_explicit(&r->error, memory_order_acquire))
        return;
    uint32_t first = atomic_load_explicit(&r->owner.first_error, memory_order_acquire);
    (void)record_fault_ex(r, first ? (FxResult)first : FX_STATE, 0u, wake);
}
static FxResult fail_start(FxResident *r, FxResult error, uint64_t detail) {
    if (error == FX_OK)
        error = FX_STATE;
    int did_transition = 0;
    state_lock_acquire(r);
    FxResult out = record_fault_locked(r, error, detail, 1, &did_transition);
    state_lock_release(r);
    if (did_transition)
        fx_platform_wake(&r->owner);
    return out;
}

static FxResult publish(void *context, const FxProviderDeclaration *p, uint64_t *token) {
    FxResident *r = context;
    return fx_provider_publish(fx_native_extensions(&r->owner), &r->owner, p, token);
}
static FxResult unpublish(void *context, uint64_t token) {
    FxResident *r = context;
    return fx_provider_remove(fx_native_extensions(&r->owner), &r->owner, token);
}
static FxResult find_provider(void *context, const FxProviderLookup *p, FxProviderInfo *out) {
    FxResident *r = context;
    return fx_provider_lookup(fx_native_extensions(&r->owner), p, out);
}
static FxResult stream_lookup(void *context, uint64_t token, FxStreamInfo *out) {
    FxResident *r = context;
    return fx_extensions_stream(fx_native_extensions(&r->owner), token, out);
}
static int enter(void *context, uintptr_t address, const FxNativeBootstrap *bootstrap,
                 FxNativeExports *exports) {
    (void)context;
    return ((FxNativeModuleEntry)address)(bootstrap, exports);
}
FxResult fx_resident_start(FxResident **out, const FxPlatform *platform, const FxDiscoveredModule *entry,
                           uint32_t owner, uint32_t generation, const FxModuleDirectory *io,
                           FxResidentHost host) {
    if (!out || *out || !platform || !entry || !io || !io->read || !host.memory.allocate ||
        !host.memory.release || !host.source_memory.allocate || !host.source_memory.release ||
        !host.protect || !entry->enabled || entry->entry_abi != FX_MODULE_ENTRY_NATIVE || !owner ||
        !generation || entry->bytes <= FX_MODULE_HEADER || entry->bytes > FX_NATIVE_MODULE_PACKAGE_LIMIT ||
        !entry->image_bytes || entry->image_bytes > FX_RESIDENT_IMAGE_LIMIT)
        return FX_ARGUMENT;
    uint8_t *source = host.source_memory.allocate(host.source_memory.context, entry->bytes + 1u);
    if (!source)
        return FX_BUDGET;
    uint32_t bytes = 0u;
    FxModule module;
    uint8_t digest[32];
    FxResult result = io->read(io->context, entry->file, source, entry->bytes + 1u, &bytes);
    if (result == FX_OK && bytes != entry->bytes)
        result = FX_INTEGRITY;
    /* Single-pass body + whole-package SHA-256 verification and preflight (P0-15). */
    if (result == FX_OK)
        result = fx_module_inspect_digest(source, bytes, platform->module_identity, FX_SDK_CAPS,
                                          entry->image_bytes, &module, digest);
    if (result == FX_OK &&
        ((!entry->preflight_only && memcmp(digest, entry->digest, 32u) != 0) ||
         module.entry_abi != FX_MODULE_ENTRY_NATIVE || module.bytes != entry->image_bytes ||
         (module.required_capabilities & ~(uint64_t)FX_SDK_CAPS) != 0u))
        result = FX_INTEGRITY;
    FxResident *r = 0;
    if (result == FX_OK) {
        r = host.memory.allocate(host.memory.context, (uint32_t)sizeof(*r));
        if (!r)
            result = FX_BUDGET;
    }
    if (r) {
        memset(r, 0, sizeof(*r));
        r->host = host;
        r->entry = *entry;
        result = fx_platform_init(&r->owner, platform, owner, generation, FX_SDK_CAPS);
        fx_service_init(&r->service, owner, generation, FX_SDK_CAPS,
                        (FxServiceBackend){r, dispatch, stop_services});
        if (result == FX_OK) {
            r->allocation = host.memory.allocate(host.memory.context, entry->image_bytes + 8191u);
            if (!r->allocation)
                result = FX_BUDGET;
        }
    }
    if (result != FX_OK) {
        if (r) {
            if (r->allocation)
                host.memory.release(host.memory.context, r->allocation);
            host.memory.release(host.memory.context, r);
        }
        host.source_memory.release(host.source_memory.context, source);
        return result;
    }
    r->image = (uint8_t *)(((uintptr_t)r->allocation + 4095u) & ~(uintptr_t)4095u);
    uint32_t image_bytes = (entry->image_bytes + 4095u) & ~4095u;
    /* Publish phase = LOADING BEFORE publishing *out so concurrent pollers
     * never observe FX_RESIDENT_EMPTY on a published handle (P0-14a). */
    atomic_store_explicit(&r->phase, FX_RESIDENT_LOADING, memory_order_release);
    /* Once native mapping publication starts, retain even a partial failure.
     * Allocator free cannot be called on pages with uncertain permissions.
     * Use __atomic_store_n to avoid strict-aliasing UB from casting out. */
    __atomic_store_n(out, r, __ATOMIC_RELEASE);
    result = host.protect(host.context, &r->owner, r->image, image_bytes, FX_READ | FX_WRITE);
    if (result == FX_OK)
        result = fx_module_load_inspected(source, bytes, &module, r->image, entry->image_bytes, &r->module);
    host.source_memory.release(host.source_memory.context, source);
    for (uint32_t i = 0u; result == FX_OK && i < r->module.segment_count; ++i) {
        FxSegment *s = &r->module.segments[i];
        uint32_t perms = s->flags & FX_SEG_PERM_MASK;
        if (perms == (FX_READ | FX_WRITE))
            continue; /* The initial mapping already has this permission. */
        uint32_t first = s->image_offset & ~4095u;
        uint32_t end = (s->image_offset + s->memory_bytes + 4095u) & ~4095u;
        result = host.protect(host.context, &r->owner, r->image + first, end - first, perms);
    }
    if (result == FX_OK && host.prepare_owner)
        result = host.prepare_owner(host.context, &r->owner);
    if (result == FX_OK)
        result = fx_platform_bind_module(&r->owner, &r->module, r->image, entry->image_bytes);
    if (result == FX_OK && r->module.init_array_count)
        result = fx_module_run_init_array(&r->module, r->image);
    if (result != FX_OK)
        return fail_start(r, result, 0u);
    r->bootstrap = (FxNativeBootstrap){.abi = FX_RESIDENT_ABI,
                                       .bytes = sizeof(FxNativeBootstrap),
                                       .owner = owner,
                                       .generation = generation,
                                       .context = r,
                                       .model = platform->model,
                                       .firmware = platform->firmware,
                                       .resolve = resolve,
                                       .request = request,
                                       .fault = record_fault,
                                       .publish = publish,
                                       .unpublish = unpublish,
                                       .find_provider = find_provider,
                                       .stream = stream_lookup};
    memcpy(r->bootstrap.target, platform->module_identity, 32u);
    /* Pass a stack-local FxNativeExports buffer so an over-writing module cannot
     * corrupt adjacent FxResident.host fields before validation (P1-12). */
    FxNativeExports exp = {
        .abi = FX_RESIDENT_ABI, .bytes = sizeof(FxNativeExports), .purpose = FX_MODULE_EXTENSION};
    int code = (host.enter ? host.enter : enter)(host.context, (uintptr_t)r->image + r->module.entry_offset,
                                                 &r->bootstrap, &exp);
    /* Initialization may have published arbitrary pointers, even on failure. */
    if (exp.abi != FX_RESIDENT_ABI ||
        exp.bytes < FX_NATIVE_EXPORTS_V1_BYTES || exp.bytes > sizeof(FxNativeExports) ||
        exp.purpose < FX_MODULE_APP || exp.purpose > FX_MODULE_SERVICE ||
        (exp.flags & FX_NATIVE_EXPORTS_FLAG_MANDATORY_MASK) != 0u) {
        return fail_start(r, FX_INTEGRITY, (uint64_t)(int64_t)code);
    }
    r->exports = exp;
    if (code)
        return fail_start(r, FX_INTEGRITY, (uint64_t)(int64_t)code);
    if (atomic_load_explicit(&r->error, memory_order_acquire) ||
        atomic_load_explicit(&r->owner.phase, memory_order_acquire) == FX_OWNER_FAULT) {
        FxResult err = fx_resident_error(r);
        if (err == FX_OK) {
            uint32_t first = atomic_load_explicit(&r->owner.first_error, memory_order_acquire);
            err = first ? (FxResult)first : FX_STATE;
        }
        return fail_start(r, err, 0u);
    }
    r->owner.kind = r->exports.purpose;
    uint32_t loading = FX_RESIDENT_LOADING;
    if (!atomic_compare_exchange_strong_explicit(&r->phase, &loading, FX_RESIDENT_RUNNING,
                                                 memory_order_release, memory_order_acquire))
        return fx_resident_error(r) == FX_OK ? FX_STATE : fx_resident_error(r);
    return FX_OK;
}
FxPlatformOwner *fx_resident_owner(FxResident *r) { return r ? &r->owner : 0; }
const char *fx_resident_identity(const FxResident *r) { return r ? r->entry.id : 0; }
uint32_t fx_resident_phase(const FxResident *r) {
    return r ? atomic_load_explicit(&r->phase, memory_order_acquire) : FX_RESIDENT_EMPTY;
}
FxResult fx_resident_error(const FxResident *r) {
    return r ? (FxResult)atomic_load_explicit(&r->error, memory_order_acquire) : FX_ARGUMENT;
}
uint64_t fx_resident_detail(const FxResident *r) {
    if (!r || !atomic_load_explicit(&r->error, memory_order_acquire))
        return 0u;
    return atomic_load_explicit(&r->detail, memory_order_acquire);
}
int fx_resident_request_stop_edge(FxResident *r, uint32_t panic) {
    if (!r)
        return 0;
    uint32_t request_value = panic ? 2u : 1u, old = atomic_load_explicit(&r->stop, memory_order_acquire);
    while (old < request_value) {
        if (atomic_compare_exchange_weak_explicit(&r->stop, &old, request_value, memory_order_release,
                                                  memory_order_relaxed))
            return 1;
    }
    return 0;
}
void fx_resident_request_stop(FxResident *r, uint32_t panic) {
    (void)fx_resident_request_stop_edge(r, panic);
}
FxResult fx_resident_poll(FxResident *r) {
    if (!r)
        return FX_ARGUMENT;
    uint32_t phase = fx_resident_phase(r);
    if (phase == FX_RESIDENT_LOADING || phase == FX_RESIDENT_EMPTY)
        return FX_BUSY;
    if (phase == FX_RESIDENT_STOPPED)
        return FX_OK;
    sync_owner_fault(r, 0);
    uint32_t stop = atomic_load_explicit(&r->stop, memory_order_acquire);
    phase = fx_resident_phase(r);
    if (phase == FX_RESIDENT_STOPPED)
        return FX_OK;
    if (!stop)
        return fx_resident_error(r);
    uint32_t notified = atomic_load_explicit(&r->notified, memory_order_acquire);
    uint32_t torn_down = atomic_load_explicit(&r->torn_down, memory_order_acquire);
    if (phase == FX_RESIDENT_FAULT && notified >= stop && torn_down >= stop)
        return fx_resident_error(r);
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong_explicit(&r->poll_lock, &zero, 1u, memory_order_acquire,
                                                 memory_order_relaxed))
        return FX_BUSY;
    sync_owner_fault(r, 0);
    phase = fx_resident_phase(r);
    if (phase == FX_RESIDENT_STOPPED) {
        atomic_store_explicit(&r->poll_lock, 0u, memory_order_release);
        return FX_OK;
    }
    stop = atomic_load_explicit(&r->stop, memory_order_acquire);
    if (phase == FX_RESIDENT_LOADING || phase == FX_RESIDENT_EMPTY) {
        atomic_store_explicit(&r->poll_lock, 0u, memory_order_release);
        return FX_BUSY;
    }
    if (stop == 2u) {
        state_lock_acquire(r);
        if (atomic_load_explicit(&r->phase, memory_order_relaxed) != FX_RESIDENT_STOPPED)
            atomic_store_explicit(&r->phase, FX_RESIDENT_FAULT, memory_order_release);
        state_lock_release(r);
    } else if (phase == FX_RESIDENT_RUNNING) {
        uint32_t expected = FX_RESIDENT_RUNNING;
        (void)atomic_compare_exchange_strong_explicit(&r->phase, &expected, FX_RESIDENT_STOPPING,
                                                      memory_order_acq_rel, memory_order_acquire);
    }
    FxResult notify_res = FX_OK;
    notified = atomic_load_explicit(&r->notified, memory_order_acquire);
    if (notified < stop && r->exports.notify)
        notify_res = r->exports.notify(r->exports.context, stop == 2u ? FX_RESIDENT_PANIC : FX_RESIDENT_SHUTDOWN);
    if (notify_res == FX_OK || (stop == 2u && notify_res != FX_BUSY)) {
        atomic_store_explicit(&r->notified, stop, memory_order_release);
        if (stop == 2u && notify_res != FX_OK) {
            state_lock_acquire(r);
            (void)record_fault_locked(r, notify_res, 0u, 1, 0);
            state_lock_release(r);
        }
    }
    /* On PANIC (stop==2), always tear down service/platform resources even if
     * notify() returned a non-BUSY error (P0-14a). */
    FxResult result = notify_res;
    if (notify_res == FX_OK || (stop == 2u && notify_res != FX_BUSY)) {
        uint32_t req_zero = 0u;
        if (!atomic_compare_exchange_strong_explicit(&r->request_lock, &req_zero, 1u,
                                                     memory_order_acquire, memory_order_relaxed)) {
            atomic_store_explicit(&r->poll_lock, 0u, memory_order_release);
            return FX_BUSY;
        }
        FxResult stop_res = FX_OK;
        if (stop == 2u) {
            fx_service_fault(&r->service);
            if (r->service.stop_state == FX_SERVICE_STOP_FAULT_PENDING)
                stop_res = FX_BUSY;
            else {
                stop_res = fx_platform_stop(&r->owner, 1u);
                if (stop_res == FX_OK || stop_res == FX_BUSY)
                    sync_owner_fault(r, 0);
            }
        } else {
            stop_res = fx_service_stop(&r->service);
        }
        atomic_store_explicit(&r->request_lock, 0u, memory_order_release);
        if (result == FX_OK)
            result = stop_res;
        else if (stop_res == FX_BUSY)
            result = FX_BUSY;
        if (stop == 2u && stop_res != FX_BUSY)
            atomic_store_explicit(&r->torn_down, stop, memory_order_release);
        else if (stop == 1u && stop_res == FX_OK)
            atomic_store_explicit(&r->torn_down, stop, memory_order_release);
    }
    if (result == FX_OK && stop == 1u) {
        state_lock_acquire(r);
        uint32_t cur_phase = atomic_load_explicit(&r->phase, memory_order_relaxed);
        uint32_t cur_stop_now = atomic_load_explicit(&r->stop, memory_order_acquire);
        if (cur_phase == FX_RESIDENT_STOPPING && cur_stop_now == 1u &&
            !atomic_load_explicit(&r->error, memory_order_relaxed)) {
            atomic_store_explicit(&r->phase, FX_RESIDENT_STOPPED, memory_order_release);
        }
        state_lock_release(r);
    } else if (result != FX_OK && result != FX_BUSY) {
        int owner_quiesced = (atomic_load_explicit(&r->owner.phase, memory_order_acquire) == FX_OWNER_QUIESCED);
        state_lock_acquire(r);
        (void)record_fault_locked(r, result, 0u, 1, 0);
    if (stop == 1u && owner_quiesced) {
        uint32_t settled_stop = atomic_load_explicit(&r->stop, memory_order_acquire);
        atomic_store_explicit(&r->notified, settled_stop, memory_order_release);
        atomic_store_explicit(&r->torn_down, settled_stop, memory_order_release);
    }
        state_lock_release(r);
    }
    atomic_store_explicit(&r->poll_lock, 0u, memory_order_release);
    uint32_t cur_stop = atomic_load_explicit(&r->stop, memory_order_acquire);
    uint32_t cur_notified = atomic_load_explicit(&r->notified, memory_order_acquire);
    uint32_t cur_torn = atomic_load_explicit(&r->torn_down, memory_order_acquire);
    if (result == FX_BUSY || cur_notified < cur_stop || cur_torn < cur_stop)
        return FX_BUSY;
    if (fx_resident_phase(r) == FX_RESIDENT_STOPPED)
        return FX_OK;
    FxResult first = fx_resident_error(r);
    if (first == FX_OK) {
        state_lock_acquire(r);
        first = (FxResult)atomic_load_explicit(&r->error, memory_order_relaxed);
        if (first == FX_OK) {
            uint32_t ow_err = atomic_load_explicit(&r->owner.first_error, memory_order_acquire);
            first = (result != FX_OK && result != FX_BUSY) ? result : (ow_err ? (FxResult)ow_err : FX_STATE);
            atomic_store_explicit(&r->error, (uint32_t)first, memory_order_release);
        }
        state_lock_release(r);
    }
    return first;
}
int fx_resident_step(FxResident *r, uint64_t now_ms, uint32_t period_ms, int shutting_down,
                     void (*pulse)(FxPlatformOwner *, uint64_t),
                     void (*poll_scene)(FxPlatformOwner *),
                     void (*on_fault)(FxPlatformOwner *, FxResult)) {
    if (!r)
        return 0;
    uint32_t phase = fx_resident_phase(r);
    if (phase == FX_RESIDENT_EMPTY || phase == FX_RESIDENT_LOADING)
        return 0;
    if (phase == FX_RESIDENT_STOPPED) {
        if (poll_scene)
            poll_scene(&r->owner);
        return 0;
    }
    if (phase == FX_RESIDENT_FAULT) {
        uint32_t stop = atomic_load_explicit(&r->stop, memory_order_acquire);
        uint32_t notified = atomic_load_explicit(&r->notified, memory_order_acquire);
        uint32_t torn = atomic_load_explicit(&r->torn_down, memory_order_acquire);
        if (stop && notified >= stop && torn >= stop) {
            if (poll_scene)
                poll_scene(&r->owner);
            return 0;
        }
    }
    int yield_tick = 0;
    if (shutting_down) {
        (void)fx_resident_request_stop_edge(r, 0u);
    } else if (pulse && phase == FX_RESIDENT_RUNNING) {
        uint32_t step = period_ms ? period_ms : 1u;
        if (!r->pulse_valid || now_ms < r->last_pulse_ms || now_ms - r->last_pulse_ms >= step) {
            r->last_pulse_ms = now_ms;
            r->pulse_valid = 1u;
            pulse(&r->owner, now_ms);
            yield_tick = 1;
        }
    }
    FxResult status = fx_resident_poll(r);
    if (poll_scene)
        poll_scene(&r->owner);
    if (status == FX_BUSY) {
        yield_tick = 1;
    } else if (status != FX_OK) {
        int already_settled = 0;
        if (fx_resident_phase(r) == FX_RESIDENT_FAULT) {
            uint32_t stop = atomic_load_explicit(&r->stop, memory_order_acquire);
            uint32_t notified = atomic_load_explicit(&r->notified, memory_order_acquire);
            uint32_t torn = atomic_load_explicit(&r->torn_down, memory_order_acquire);
            if (stop >= 2u && notified >= stop && torn >= stop)
                already_settled = 1;
        }
        if (!already_settled) {
            (void)fx_resident_request_stop_edge(r, 1u);
            if (on_fault)
                on_fault(&r->owner, status);
            yield_tick = 1;
        }
    }
    return yield_tick;
}
