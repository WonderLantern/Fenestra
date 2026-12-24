#include "internal/native_resources_internal.h"
#include "fenestra_events.h"
#include "fenestra_irq.h"

/* The same owner lock and named bindings serve all targets.
 * No native event is created before an explicit CREATE. */
int64_t fx_native_event_signal(uintptr_t cookie, uint32_t bits) {
    FxResEvent *e = (FxResEvent *)cookie;
    int32_t irq = ((int32_t (*)(void))e->context)();
    uintptr_t fn = irq ? e->set_irq : e->set;
    int32_t code = ((int32_t (*)(int32_t, uint32_t))fn)(e->id, bits);
    if (!code && bits) fx_platform_wake(e->owner);
    return code;
}

/* Ordinary native IRQ callback, independent of camera/module identities.
 * Descriptor and mailbox belong to explicitly exported native allocations. */
int64_t fx_native_irq_mailbox(uintptr_t cookie, uintptr_t saved_context) {
    FxNativeIrqMailbox *mailbox = (FxNativeIrqMailbox *)cookie;
    if (!mailbox || mailbox->abi != 1u || mailbox->bytes != sizeof(*mailbox) || !mailbox->disable)
        return -17;
    int32_t result = ((int32_t (*)(int32_t))(uintptr_t)mailbox->disable)(mailbox->interrupt);
    atomic_store_explicit(&mailbox->mask_result, result, memory_order_relaxed);
    atomic_store_explicit(&mailbox->last_context, saved_context, memory_order_relaxed);
    atomic_fetch_add_explicit(&mailbox->notifications, 1u, memory_order_release);
    return result;
}

static FxResult event_error(FxServiceReply *a, int32_t code) {
    a->value[3] = (uint64_t)(int64_t)code;
    return code == 0 ? FX_OK : code == -50 ? FX_EMPTY : FX_IO;
}

FxResult fxi_res_event_delete(FxPlatformOwner *o, FxResState *s, FxResEvent *e, FxServiceReply *a) {
    if (e->uncertain) return FX_IO;
    uintptr_t fn = fxi_res_native(o, "rtos.event.delete");
    if (!fn) return FX_CAPABILITY;
    int32_t code = ((int32_t (*)(int32_t))fn)(e->id);
    if (a) a->value[3] = (uint64_t)(int64_t)code;
    fx_capacity_release(&e->claim, (uint32_t)code);
    if (code) {
        e->uncertain = 1u;
        e->released = 1u;
        (void)fxi_res_retain_object(&s->event, e->token, s->events, 0u);
        return FX_IO;
    }
    return fxi_res_release_object(&s->event, e->token, s->events, 0u);
}

static FxResult event_create(FxPlatformOwner *o, FxResState *s, const FxEventRequest *r, FxServiceReply *a) {
    if (r->handle || r->mode) return FX_ARGUMENT;
    uintptr_t create = fxi_res_native(o, "rtos.event.create");
    uintptr_t context = fxi_res_native(o, "rtos.context.is-irq");
    uintptr_t set = fxi_res_native(o, "rtos.event.set");
    uintptr_t set_irq = fxi_res_native(o, "rtos.event.set-irq");
    if (!create || !context || !set || !set_irq ||
        !fxi_res_native(o, "rtos.event.delete") ||
        !fxi_res_native(o, "rtos.event.clear-keep") ||
        !fxi_res_native(o, "rtos.event.wait"))
        return FX_CAPABILITY;
    const uint32_t configuration[2] = {2u, r->bits};
    void *item = 0;
    uint64_t handle = 0u;
    FxResult result = fxi_res_slot(o, &s->event, &item, &handle);
    if (result != FX_OK) return result;
    int32_t id = ((int32_t (*)(const uint32_t *))create)(configuration);
    FxCapacityDomain *domain = fx_capacity_find(o->capacity, "rtos.events");
    if (id <= 0) {
        fx_capacity_failed(domain, (uint32_t)id);
        (void)fx_slot_pool_release(&s->event, handle);
        return event_error(a, id ? id : -42);
    }
    FxResEvent *e = item;
    *e = (FxResEvent){
        .id = id, .token = handle, .context = context, .set = set,
        .set_irq = set_irq, .owner = o, .claim = fx_capacity_acquire(domain, 1u),
    };
    fxi_res_acquired(s->events, 0u);
    a->value[0] = e->token;
    return FX_OK;
}

FxResult fxi_res_event_call(FxPlatformOwner *o, FxResState *s,
                            const FxServiceRequest *q, FxServiceReply *a) {
    uint64_t op = q->arg[2];
    if (op == FX_EVENT_QUERY) {
        if (q->bytes || q->arg[3]) return FX_ARGUMENT;
        FxEventInfo info = {
            .abi = 1u, .bytes = sizeof(info), .operations = 0x1feu,
            .capacity = fx_slot_pool_limit(&s->event), .modes = 0x33u,
            .retained = s->event.retained, .active = s->event.used - s->event.retained,
        };
        memcpy(a->data, &info, sizeof(info));
        a->bytes = sizeof(info);
        return FX_OK;
    }
    if (q->bytes != sizeof(FxEventRequest) || q->arg[3]) return FX_ARGUMENT;
    FxEventRequest r;
    memcpy(&r, q->data, sizeof(r));
    if (op == FX_EVENT_CREATE) return event_create(o, s, &r, a);
    FxResEvent *e = fx_slot_pool_get(&s->event, r.handle);
    if (!e) return FX_STALE;
    if (op == FX_EVENT_RECLAIM) return (r.bits || r.mode) ? FX_ARGUMENT : fxi_res_event_delete(o, s, e, a);
    if (e->released) return FX_STALE;
    if (op == FX_EVENT_RELEASE || op == FX_EVENT_EXPORT) {
        if (r.bits || r.mode) return FX_ARGUMENT;
        if (op == FX_EVENT_RELEASE) {
            if (!e->escaped) return fxi_res_event_delete(o, s, e, a);
            e->released = 1u;
            fx_capacity_retain(&e->claim);
            return fxi_res_retain_object(&s->event, e->token, s->events, 0u);
        }
        e->escaped = 1u;
        a->value[0] = e->token;
        a->value[1] = (uintptr_t)e;
        a->value[2] = (uint32_t)e->id;
        return FX_OK;
    }
    if (op == FX_EVENT_SET)
        return r.mode ? FX_ARGUMENT : event_error(a, (int32_t)fx_native_event_signal((uintptr_t)e, r.bits));
    if (op == FX_EVENT_CLEAR) {
        if (r.mode) return FX_ARGUMENT;
        uintptr_t fn = fxi_res_native(o, "rtos.event.clear-keep");
        if (!fn) return FX_CAPABILITY;
        return event_error(a, ((int32_t (*)(int32_t, uint32_t))fn)(e->id, ~r.bits));
    }
    if (op == FX_EVENT_POLL) {
        uintptr_t fn = fxi_res_native(o, "rtos.event.wait");
        if (!fn) return FX_CAPABILITY;
        uint32_t bits = 0u;
        int32_t code = ((int32_t (*)(int32_t, uint32_t, uint32_t, uint32_t *, int32_t))fn)(
            e->id, r.bits, r.mode, &bits, 0);
        if (!code) a->value[0] = bits;
        return event_error(a, code);
    }
    return FX_ARGUMENT;
}
