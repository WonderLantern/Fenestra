#include "fenestra_memory.h"
#include "fenestra_resident.h"
#include "fenestra_hooks.h"
#include "fenestra_module_lifecycle.h"

/* Single atomic 64-bit control word: ALL lifecycle transitions execute as one CAS on `ctrl`.
 *
 *   bits  0.. 2: phase         (0=EMPTY, 1=LOADING, 2=RUNNING, 3=STOPPING, 4=STOPPED, 5=FAULT)
 *   bits  3.. 4: stop          (0=none, 1=SHUTDOWN, 2=PANIC)    -- monotonic while phase != STOPPED
 *   bits  5.. 6: notified      (0=none, 1=SHUTDOWN, 2=PANIC)    -- monotonic, <= stop
 *   bits  7.. 8: torn_down     (0=none, 1=SHUTDOWN, 2=PANIC)    -- monotonic, <= stop
 *   bit   9    : detail_ready  (set once by error 0->nonzero winner after storing detail)
 *   bit  10    : fault_sent    (set once when fx_resident_step delivers on_fault)
 *   bits 11..31: reserved      (0)
 *   bits 32..63: error         (FxResult; 0 until first fault latched, immutable once nonzero)
 *
 * Transition & Isolation Invariants:
 *   I1. r->exports is written ONLY in LOADING; exiting LOADING uses an acq_rel CAS.
 *       record_fault() during LOADING keeps phase=LOADING (recording error + stop=2);
 *       fx_resident_poll() never touches r->exports or tears down resources in EMPTY/LOADING.
 *   I2. STOPPED is terminal: request_stop_edge() and record_fault_ctrl() are no-ops;
 *       fx_resident_poll() always returns FX_OK with stop=1, notified=1, torn_down=1, error=0.
 *   I3. FAULT requires stop=2 and error!=0; fx_resident_poll() returns FX_BUSY until
 *       notified==2 && torn_down==2, then always returns error without re-notifying.
 *   I4. STOPPING implies stop>=1; fx_resident_poll() never returns FX_OK in STOPPING.
 *   I5. notified and torn_down only advance after the real callback/teardown returns.
 *   I6. During stop==1 shutdown, owner.phase==FX_OWNER_FAULT with first_error==0 returns
 *       FX_BUSY instead of permanently poisoning ctrl.error with FX_STATE.
 */
/* FX_RESIDENT_CTRL_BEGIN */
#define FX_RES_PHASE_MASK    UINT64_C(0x0000000000000007)
#define FX_RES_STOP_SHIFT    3u
#define FX_RES_NOTIF_SHIFT   5u
#define FX_RES_TORN_SHIFT    7u
#define FX_RES_LVL_MASK      UINT64_C(0x3)
#define FX_RES_DETAIL_READY  (UINT64_C(1) << 9)
#define FX_RES_FAULT_SENT    (UINT64_C(1) << 10)
#define FX_RES_FLAGS_MASK    (FX_RES_DETAIL_READY | FX_RES_FAULT_SENT)
#define FX_RES_ERR_SHIFT     32u

_Static_assert(FX_RESIDENT_FAULT <= FX_RES_PHASE_MASK, "resident phase fits in 3 bits");

static uint64_t pack_ctrl(uint32_t ph, uint32_t stop, uint32_t notif, uint32_t torn,
                          uint64_t flags, uint32_t err) {
    return ((uint64_t)err << FX_RES_ERR_SHIFT) | (flags & FX_RES_FLAGS_MASK) |
           ((uint64_t)(torn & FX_RES_LVL_MASK) << FX_RES_TORN_SHIFT) |
           ((uint64_t)(notif & FX_RES_LVL_MASK) << FX_RES_NOTIF_SHIFT) |
           ((uint64_t)(stop & FX_RES_LVL_MASK) << FX_RES_STOP_SHIFT) |
           ((uint64_t)ph & FX_RES_PHASE_MASK);
}
static inline uint32_t ctrl_phase(uint64_t c) { return (uint32_t)(c & FX_RES_PHASE_MASK); }
static inline uint32_t ctrl_stop(uint64_t c) { return (uint32_t)((c >> FX_RES_STOP_SHIFT) & FX_RES_LVL_MASK); }
static inline uint32_t ctrl_notif(uint64_t c) { return (uint32_t)((c >> FX_RES_NOTIF_SHIFT) & FX_RES_LVL_MASK); }
static inline uint32_t ctrl_torn(uint64_t c) { return (uint32_t)((c >> FX_RES_TORN_SHIFT) & FX_RES_LVL_MASK); }
static inline uint32_t ctrl_error(uint64_t c) { return (uint32_t)(c >> FX_RES_ERR_SHIFT); }
static uint32_t ctrl_need(uint64_t c) {
    uint32_t ph = ctrl_phase(c);
    uint32_t s = ctrl_stop(c);
    if (ph == FX_RESIDENT_FAULT || s >= 2u)
        return 2u;
    if (ph == FX_RESIDENT_STOPPING && s == 0u)
        return 1u;
    return s;
}
#if defined(__GNUC__) || defined(__clang__)
__attribute__((noinline))
#endif
static int ctrl_cas(_Atomic uint64_t *ctrl, uint64_t *cur, uint64_t next) {
    return atomic_compare_exchange_weak_explicit(ctrl, cur, next,
                                                 memory_order_acq_rel, memory_order_acquire);
}
static uint64_t ctrl_load(_Atomic uint64_t *ctrl) {
    return atomic_load_explicit(ctrl, memory_order_acquire);
}
static inline uint64_t ctrl_set_lvl(uint64_t cur, uint32_t shift, uint32_t val) {
    return (cur & ~((uint64_t)FX_RES_LVL_MASK << shift)) | ((uint64_t)(val & FX_RES_LVL_MASK) << shift);
}
#if defined(__GNUC__) || defined(__clang__)
__attribute__((noinline))
#endif
static int ctrl_bump(_Atomic uint64_t *ctrl, uint32_t shift, uint32_t level, int allow_empty) {
    uint64_t cur = ctrl_load(ctrl);
    for (;;) {
        uint32_t ph = ctrl_phase(cur);
        uint32_t have = (uint32_t)((cur >> shift) & FX_RES_LVL_MASK);
        if ((!allow_empty && ph == FX_RESIDENT_EMPTY) || ph == FX_RESIDENT_STOPPED || have >= level)
            return 0;
        if (ctrl_cas(ctrl, &cur, ctrl_set_lvl(cur, shift, level)))
            return 1;
    }
}
/* FX_RESIDENT_CTRL_END */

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
    _Atomic uint64_t ctrl;
    _Atomic uint32_t request_lock, poll_lock;
    _Atomic uint64_t detail;
    uint64_t last_pulse_ms;
    uint32_t pulse_valid;
};

static FxResult poll_status(uint64_t c, FxResult step_res) {
    uint32_t ph = ctrl_phase(c);
    if (ph == FX_RESIDENT_STOPPED)
        return FX_OK;
    if (ph == FX_RESIDENT_EMPTY || ph == FX_RESIDENT_LOADING)
        return FX_BUSY;
    uint32_t need = ctrl_need(c);
    if (step_res == FX_BUSY || ctrl_notif(c) < need || ctrl_torn(c) < need)
        return FX_BUSY;
    if (ph == FX_RESIDENT_FAULT)
        return (FxResult)ctrl_error(c);
    return need == 0u ? FX_OK : FX_BUSY;
}

static FxResult poll_fast(uint64_t c, int *advance) {
    uint32_t ph = ctrl_phase(c);
    *advance = 0;
    if (ph == FX_RESIDENT_EMPTY || ph == FX_RESIDENT_LOADING)
        return FX_BUSY;
    if (ph == FX_RESIDENT_STOPPED)
        return FX_OK;
    if (!ctrl_need(c))
        return FX_OK;
    if (ph == FX_RESIDENT_FAULT && ctrl_stop(c) >= 2u &&
        ctrl_notif(c) >= 2u && ctrl_torn(c) >= 2u && ctrl_error(c) != 0u)
        return (FxResult)ctrl_error(c);
    *advance = 1;
    return FX_BUSY;
}

static uint32_t wait_owner_first_error(const FxPlatformOwner *owner) {
    uint32_t first = atomic_load_explicit(&owner->first_error, memory_order_acquire);
    for (uint32_t i = 0u; i < 64u && !first; ++i) {
#if defined(__aarch64__)
        __asm__ volatile("yield" ::: "memory");
#endif
        first = atomic_load_explicit(&owner->first_error, memory_order_acquire);
    }
    return first;
}

static uint32_t owner_fault_err(const FxPlatformOwner *owner) {
    if (atomic_load_explicit(&owner->phase, memory_order_acquire) != FX_OWNER_FAULT)
        return 0u;
    return wait_owner_first_error(owner);
}

static void emit_on_fault(FxResident *r, FxResult err, void (*on_fault)(FxPlatformOwner *, FxResult)) {
    if (on_fault && !(atomic_fetch_or_explicit(&r->ctrl, FX_RES_FAULT_SENT, memory_order_acq_rel) & FX_RES_FAULT_SENT))
        on_fault(&r->owner, err);
}

static FxResult record_fault_ctrl(FxResident *r, FxResult error, uint64_t detail,
                                  int force_quiesced, int promote_loading, int *did_transition) {
    if (error == FX_OK)
        error = FX_STATE;
    uint64_t cur = ctrl_load(&r->ctrl);
    for (;;) {
        uint32_t ph = ctrl_phase(cur);
        uint32_t cur_err = ctrl_error(cur);
        if (ph == FX_RESIDENT_EMPTY || ph == FX_RESIDENT_STOPPED)
            return FX_STATE;
        uint32_t next_ph = (ph == FX_RESIDENT_LOADING && !promote_loading) ? FX_RESIDENT_LOADING : FX_RESIDENT_FAULT;
        if (cur_err != 0u) {
            if (ph != next_ph || ctrl_stop(cur) < 2u) {
                if (!ctrl_cas(&r->ctrl, &cur, ctrl_set_lvl((cur & ~FX_RES_PHASE_MASK) | next_ph, FX_RES_STOP_SHIFT, 2u)))
                    continue;
                if (did_transition && ph == FX_RESIDENT_LOADING && next_ph == FX_RESIDENT_FAULT)
                    *did_transition = 1;
            }
            return (FxResult)cur_err;
        }
        uint32_t owner_phase = atomic_load_explicit(&r->owner.phase, memory_order_acquire);
        if (owner_phase == FX_OWNER_QUIESCED && !force_quiesced)
            return FX_STATE;
        FxResult chosen = error;
        uint32_t first = 0u;
        if (owner_phase != FX_OWNER_QUIESCED) {
            int latched = fx_owner_latch_fault(&r->owner, error);
            if (!latched && !force_quiesced)
                return FX_STATE;
            if (latched == 2)
                first = wait_owner_first_error(&r->owner);
        } else {
            first = atomic_load_explicit(&r->owner.first_error, memory_order_acquire);
        }
        if (first)
            chosen = (FxResult)first;
        uint64_t next = pack_ctrl(next_ph, 2u, ctrl_notif(cur), ctrl_torn(cur),
                                  cur & FX_RES_FLAGS_MASK, (uint32_t)chosen);
        if (ctrl_cas(&r->ctrl, &cur, next)) {
            atomic_store_explicit(&r->detail, detail, memory_order_release);
            atomic_fetch_or_explicit(&r->ctrl, FX_RES_DETAIL_READY, memory_order_release);
            if (did_transition && next_ph == FX_RESIDENT_FAULT)
                *did_transition = 1;
            return chosen;
        }
    }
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
    FxResult recorded = record_fault_ctrl(r, error, detail, 0, 0, &did_transition);
    if (wake && did_transition)
        fx_platform_wake(&r->owner);
    return recorded;
}
static FxResult record_fault(void *context, FxResult error, uint64_t detail) {
    return record_fault_ex(context, error, detail, 1);
}
static void sync_owner_fault(FxResident *r, int wake) {
    uint64_t c = atomic_load_explicit(&r->ctrl, memory_order_acquire);
    uint32_t ph = ctrl_phase(c);
    if (ph == FX_RESIDENT_EMPTY || ph == FX_RESIDENT_LOADING || ph == FX_RESIDENT_STOPPED)
        return;
    if (atomic_load_explicit(&r->owner.phase, memory_order_acquire) != FX_OWNER_FAULT)
        return;
    if (ph == FX_RESIDENT_FAULT && ctrl_stop(c) >= 2u && ctrl_error(c) != 0u)
        return;
    uint32_t first = wait_owner_first_error(&r->owner);
    /* Preempted owner transition winner before first_error store: defer to next poll. */
    if (!first)
        return;
    (void)record_fault_ex(r, (FxResult)first, 0u, wake);
}
static FxResult fail_start(FxResident *r, FxResult error, uint64_t detail) {
    if (error == FX_OK)
        error = FX_STATE;
    int did_transition = 0;
    FxResult out = record_fault_ctrl(r, error, detail, 1, 1, &did_transition);
    if (did_transition)
        fx_platform_wake(&r->owner);
    return out;
}

static FxResult publish(void *c, const FxProviderDeclaration *p, uint64_t *t) { FxResident *r = c; return fx_provider_publish(fx_native_extensions(&r->owner), &r->owner, p, t); }
static FxResult unpublish(void *c, uint64_t t) { FxResident *r = c; return fx_provider_remove(fx_native_extensions(&r->owner), &r->owner, t); }
static FxResult find_provider(void *c, const FxProviderLookup *p, FxProviderInfo *o) { FxResident *r = c; return fx_provider_lookup(fx_native_extensions(&r->owner), p, o); }
static FxResult stream_lookup(void *c, uint64_t t, FxStreamInfo *o) { FxResident *r = c; return fx_extensions_stream(fx_native_extensions(&r->owner), t, o); }
static int enter(void *c, uintptr_t a, const FxNativeBootstrap *b, FxNativeExports *e) { (void)c; return ((FxNativeModuleEntry)a)(b, e); }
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
    /* Single-pass SHA-256 verification: skip unused whole-package digest when preflight_only=1 (O3). */
    if (result == FX_OK)
        result = entry->preflight_only
            ? fx_module_inspect(source, bytes, platform->module_identity, FX_SDK_CAPS,
                                entry->image_bytes, &module)
            : fx_module_inspect_digest(source, bytes, platform->module_identity, FX_SDK_CAPS,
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
            fx_platform_destroy(&r->owner);
            if (r->allocation) host.memory.release(host.memory.context, r->allocation);
            host.memory.release(host.memory.context, r);
        }
        host.source_memory.release(host.source_memory.context, source);
        return result;
    }
    r->image = (uint8_t *)(((uintptr_t)r->allocation + 4095u) & ~(uintptr_t)4095u);
    uint32_t image_bytes = (entry->image_bytes + 4095u) & ~4095u;
    /* Publish LOADING BEFORE *out so concurrent pollers isolate r->exports until exit. */
    atomic_store_explicit(&r->ctrl, pack_ctrl(FX_RESIDENT_LOADING, 0u, 0u, 0u, 0u, 0u), memory_order_release);
    __atomic_store_n(out, r, __ATOMIC_RELEASE);
    result = host.protect(host.context, &r->owner, r->image, image_bytes, FX_READ | FX_WRITE);
    if (result == FX_OK)
        result = fx_module_load_inspected(source, bytes, &module, r->image, entry->image_bytes, &r->module);
    host.source_memory.release(host.source_memory.context, source);
    for (uint32_t i = 0u; result == FX_OK && i < r->module.segment_count; ++i) {
        FxSegment *s = &r->module.segments[i];
        uint32_t perms = s->flags & FX_SEG_PERM_MASK;
        if (perms == (FX_READ | FX_WRITE))
            continue;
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
    FxNativeExports exp = {
        .abi = FX_RESIDENT_ABI, .bytes = sizeof(FxNativeExports), .purpose = FX_MODULE_EXTENSION};
    int code = (host.enter ? host.enter : enter)(host.context, (uintptr_t)r->image + r->module.entry_offset,
                                                 &r->bootstrap, &exp);
    if (exp.abi != FX_RESIDENT_ABI ||
        exp.bytes < FX_NATIVE_EXPORTS_V1_BYTES || exp.bytes > sizeof(FxNativeExports) ||
        exp.purpose < FX_MODULE_APP || exp.purpose > FX_MODULE_SERVICE ||
        (exp.flags & FX_NATIVE_EXPORTS_FLAG_MANDATORY_MASK) != 0u) {
        return fail_start(r, FX_INTEGRITY, (uint64_t)(int64_t)code);
    }
    r->exports = exp;
    if (code)
        return fail_start(r, FX_INTEGRITY, (uint64_t)(int64_t)code);
    uint32_t pending_err = ctrl_error(atomic_load_explicit(&r->ctrl, memory_order_acquire));
    if (pending_err != 0u ||
        atomic_load_explicit(&r->owner.phase, memory_order_acquire) == FX_OWNER_FAULT) {
        FxResult err = (FxResult)pending_err;
        if (err == FX_OK) {
            uint32_t first = wait_owner_first_error(&r->owner);
            err = first ? (FxResult)first : FX_STATE;
        }
        return fail_start(r, err, 0u);
    }
    r->owner.kind = r->exports.purpose;
    uint64_t cur = ctrl_load(&r->ctrl);
    for (;;) {
        if (ctrl_phase(cur) != FX_RESIDENT_LOADING || ctrl_error(cur) != 0u)
            return fail_start(r, ctrl_error(cur) ? (FxResult)ctrl_error(cur) : FX_STATE, 0u);
        uint64_t next = pack_ctrl(FX_RESIDENT_RUNNING, ctrl_stop(cur), ctrl_notif(cur),
                                  ctrl_torn(cur), cur & FX_RES_FLAGS_MASK, 0u);
        if (ctrl_cas(&r->ctrl, &cur, next))
            return FX_OK;
    }
}
FxPlatformOwner *fx_resident_owner(FxResident *r) { return r ? &r->owner : 0; }
const char *fx_resident_identity(const FxResident *r) { return r ? r->entry.id : 0; }
uint32_t fx_resident_phase(const FxResident *r) {
    return r ? ctrl_phase(atomic_load_explicit(&r->ctrl, memory_order_acquire)) : FX_RESIDENT_EMPTY;
}
FxResult fx_resident_error(const FxResident *r) {
    return r ? (FxResult)ctrl_error(atomic_load_explicit(&r->ctrl, memory_order_acquire)) : FX_ARGUMENT;
}
uint64_t fx_resident_detail(const FxResident *r) {
    if (!r)
        return 0u;
    uint64_t c = atomic_load_explicit(&r->ctrl, memory_order_acquire);
    if (!ctrl_error(c))
        return 0u;
    for (uint32_t i = 0u; i < 64u && !(c & FX_RES_DETAIL_READY); ++i) {
#if defined(__aarch64__)
        __asm__ volatile("yield" ::: "memory");
#endif
        c = atomic_load_explicit(&r->ctrl, memory_order_acquire);
    }
    return atomic_load_explicit(&r->detail, memory_order_acquire);
}
int fx_resident_request_stop_edge(FxResident *r, uint32_t panic) {
    return r ? ctrl_bump(&r->ctrl, FX_RES_STOP_SHIFT, panic ? 2u : 1u, 1) : 0;
}
void fx_resident_request_stop(FxResident *r, uint32_t panic) {
    (void)fx_resident_request_stop_edge(r, panic);
}
FxResult fx_resident_poll(FxResident *r) {
    if (!r)
        return FX_ARGUMENT;
    int adv = 0;
    FxResult fast = poll_fast(ctrl_load(&r->ctrl), &adv);
    if (!adv && fast != FX_OK)
        return fast;
    sync_owner_fault(r, 0);
    fast = poll_fast(ctrl_load(&r->ctrl), &adv);
    if (!adv)
        return fast;
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong_explicit(&r->poll_lock, &zero, 1u, memory_order_acquire,
                                                 memory_order_relaxed))
        return FX_BUSY;
    sync_owner_fault(r, 0);
    uint64_t c = ctrl_load(&r->ctrl);
    uint32_t stop = 0u;
    for (;;) {
        fast = poll_fast(c, &adv);
        if (!adv) {
            atomic_store_explicit(&r->poll_lock, 0u, memory_order_release);
            return fast;
        }
        uint32_t ph = ctrl_phase(c);
        stop = ctrl_need(c);
        uint32_t next_ph = (ph == FX_RESIDENT_RUNNING) ? FX_RESIDENT_STOPPING : ph;
        uint32_t next_s = ctrl_stop(c) < stop ? stop : ctrl_stop(c);
        if (next_ph == ph && next_s == ctrl_stop(c))
            break;
        uint64_t next = ctrl_set_lvl((c & ~FX_RES_PHASE_MASK) | next_ph, FX_RES_STOP_SHIFT, next_s);
        if (ctrl_cas(&r->ctrl, &c, next)) {
            c = next;
            break;
        }
    }
    FxResult notify_res = FX_OK;
    if (ctrl_notif(c) < stop) {
        if (r->exports.notify)
            notify_res = r->exports.notify(r->exports.context, stop == 2u ? FX_RESIDENT_PANIC : FX_RESIDENT_SHUTDOWN);
        if (notify_res == FX_OK || (stop == 2u && notify_res != FX_BUSY)) {
            (void)ctrl_bump(&r->ctrl, FX_RES_NOTIF_SHIFT, stop, 0);
            if (stop == 2u && notify_res != FX_OK)
                (void)record_fault_ctrl(r, notify_res, 0u, 1, 0, 0);
        }
    }
    /* On PANIC (stop==2), always tear down service/platform even if notify() errored. */
    FxResult result = notify_res;
    if (notify_res == FX_OK || (stop == 2u && notify_res != FX_BUSY)) {
        c = atomic_load_explicit(&r->ctrl, memory_order_acquire);
        if (ctrl_torn(c) < stop) {
            uint32_t req_zero = 0u;
            if (!atomic_compare_exchange_strong_explicit(&r->request_lock, &req_zero, 1u,
                                                         memory_order_acquire, memory_order_relaxed)) {
                atomic_store_explicit(&r->poll_lock, 0u, memory_order_release);
                return FX_BUSY;
            }
            FxResult stop_res = FX_OK;
            if (stop == 2u) {
                fx_service_fault(&r->service);
                if (__atomic_load_n(&r->service.stop_state, __ATOMIC_ACQUIRE) == FX_SERVICE_STOP_FAULT_PENDING)
                    stop_res = FX_BUSY;
                else {
                    stop_res = fx_platform_stop(&r->owner, 1u);
                    if (stop_res == FX_OK || stop_res == FX_BUSY)
                        sync_owner_fault(r, 0);
                }
            } else {
                stop_res = fx_service_stop(&r->service);
                if (stop_res == FX_STATE &&
                    atomic_load_explicit(&r->owner.phase, memory_order_acquire) == FX_OWNER_FAULT) {
                    uint32_t ow_err = wait_owner_first_error(&r->owner);
                    stop_res = ow_err ? (FxResult)ow_err : FX_BUSY;
                }
            }
            atomic_store_explicit(&r->request_lock, 0u, memory_order_release);
            if (result == FX_OK)
                result = stop_res;
            else if (stop_res == FX_BUSY)
                result = FX_BUSY;
            if ((stop == 2u && stop_res != FX_BUSY) || (stop == 1u && stop_res == FX_OK))
                (void)ctrl_bump(&r->ctrl, FX_RES_TORN_SHIFT, stop, 0);
        }
    }
    if (result != FX_OK && result != FX_BUSY) {
        (void)record_fault_ctrl(r, result, 0u, 1, 0, 0);
    } else if (result == FX_OK) {
        uint32_t ow_err = owner_fault_err(&r->owner);
        if (stop == 1u) {
            if (atomic_load_explicit(&r->owner.phase, memory_order_acquire) != FX_OWNER_FAULT) {
                uint64_t cur = ctrl_load(&r->ctrl);
                while (ctrl_phase(cur) == FX_RESIDENT_STOPPING && ctrl_stop(cur) == 1u &&
                       ctrl_notif(cur) >= 1u && ctrl_torn(cur) >= 1u && ctrl_error(cur) == 0u) {
                    if (ctrl_cas(&r->ctrl, &cur, pack_ctrl(FX_RESIDENT_STOPPED, 1u, 1u, 1u, cur & FX_RES_FLAGS_MASK, 0u)))
                        break;
                }
            } else if (ow_err) {
                (void)record_fault_ctrl(r, (FxResult)ow_err, 0u, 1, 0, 0);
            }
        } else {
            uint64_t cur = ctrl_load(&r->ctrl);
            uint32_t cur_ph = ctrl_phase(cur);
            if (cur_ph != FX_RESIDENT_STOPPED && (cur_ph != FX_RESIDENT_FAULT || ctrl_error(cur) == 0u) &&
                ctrl_notif(cur) >= 2u && ctrl_torn(cur) >= 2u)
                (void)record_fault_ctrl(r, ow_err ? (FxResult)ow_err : FX_STATE, 0u, 1, 0, 0);
        }
    }
    atomic_store_explicit(&r->poll_lock, 0u, memory_order_release);
    return poll_status(atomic_load_explicit(&r->ctrl, memory_order_acquire), result);
}
int fx_resident_step(FxResident *r, uint64_t now_ms, uint32_t period_ms, int shutting_down,
                     void (*pulse)(FxPlatformOwner *, uint64_t),
                     void (*poll_scene)(FxPlatformOwner *),
                     void (*on_fault)(FxPlatformOwner *, FxResult)) {
    if (!r)
        return 0;
    uint64_t c = atomic_load_explicit(&r->ctrl, memory_order_acquire);
    uint32_t phase = ctrl_phase(c);
    if (phase == FX_RESIDENT_EMPTY || phase == FX_RESIDENT_LOADING)
        return 0;
    if (phase == FX_RESIDENT_STOPPED) {
        if (poll_scene)
            poll_scene(&r->owner);
        return 0;
    }
    if (phase == FX_RESIDENT_FAULT && ctrl_notif(c) >= 2u && ctrl_torn(c) >= 2u) {
        if (poll_scene)
            poll_scene(&r->owner);
        emit_on_fault(r, (FxResult)ctrl_error(c), on_fault);
        return 0;
    }
    int yield_tick = 0;
    if (shutting_down) {
        (void)fx_resident_request_stop_edge(r, 0u);
    } else if (pulse && phase == FX_RESIDENT_RUNNING && ctrl_stop(c) == 0u) {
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
    if (status == FX_BUSY) yield_tick = 1;
    else if (status != FX_OK) emit_on_fault(r, status, on_fault);
    return yield_tick;
}
int fx_resident_reclaim_eligible(const FxResident *r, const FxHookRegistry *hooks) {
    if (!r || !hooks || fx_resident_phase(r) != FX_RESIDENT_STOPPED) return 0;
    if (fx_hooks_owner_count(hooks, &r->owner) != 0u) return 0;
    if (atomic_load_explicit(&r->owner.extensions, memory_order_acquire) != 0u) return 0;
    if (atomic_load_explicit(&r->owner.native_ui, memory_order_acquire) != 0u) return 0;
    if (atomic_load_explicit(&r->owner.tick_subscriptions, memory_order_acquire) != 0u) return 0;
    if (r->owner.nor_auto_cookie || r->owner.capacity_watches || r->owner.native_resources || atomic_load_explicit(&r->owner.provider_contexts, memory_order_acquire) != NULL || atomic_load_explicit(&r->owner.ui_documents, memory_order_acquire) != NULL) return 0;
    return (r->owner.bindings.active == 0u && atomic_load_explicit(&r->owner.bindings.declarations, memory_order_acquire) == 0u) ? 1 : 0;
}
FxResult fx_resident_reclaim(FxResident *r, const FxHookRegistry *hooks) {
    if (!r) return FX_ARGUMENT;
    if (!fx_resident_reclaim_eligible(r, hooks)) return FX_BUSY;
    uint32_t image_bytes = (r->entry.image_bytes + 4095u) & ~4095u;
    if (r->image && image_bytes && r->host.protect) {
        FxResult pr = r->host.protect(r->host.context, &r->owner, r->image, image_bytes, FX_READ | FX_WRITE);
        if (pr != FX_OK) return pr;
    }
    FxIndexMemory mem = r->host.memory; void *alloc = r->allocation;
    fx_platform_destroy(&r->owner);
    if (alloc && mem.release) mem.release(mem.context, alloc);
    if (mem.release) mem.release(mem.context, r);
    return FX_OK;
}
