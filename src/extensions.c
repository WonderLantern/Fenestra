#include "internal/extensions_internal.h"

void fxi_ext_changed(FxExtensionDomain *d) {
    atomic_fetch_add_explicit(&d->revision, 1u, memory_order_release);
    for (Client *c = atomic_load_explicit(&d->clients, memory_order_acquire); c; c = c->next)
        fx_platform_wake(c->owner);
}

int fxi_ext_equal(const char *a, const char *b) {
    uint32_t i = 0u;
    while (i < 64u && a[i] && a[i] == b[i])
        ++i;
    return i < 64u && a[i] == b[i];
}

int fxi_ext_name_valid(const char *s) {
    if (!s || !s[0])
        return 0;
    for (uint32_t i = 0u; i < 64u; ++i) {
        if (!s[i])
            return 1;
        if ((uint8_t)s[i] < 33u || (uint8_t)s[i] > 126u)
            return 0;
    }
    return 0;
}

int fxi_ext_lock(_Atomic uint32_t *p) {
    uint32_t zero = 0u;
    return atomic_compare_exchange_strong_explicit(p, &zero, 1u, memory_order_acquire, memory_order_relaxed);
}

void fxi_ext_unlock(_Atomic uint32_t *p) {
    atomic_store_explicit(p, 0u, memory_order_release);
}

static int reserve_budget(FxExtensionDomain *d, uint32_t bytes) {
    uint32_t used = atomic_load_explicit(&d->used, memory_order_relaxed);
    while (used <= d->budget && bytes <= d->budget - used) {
        if (atomic_compare_exchange_weak_explicit(&d->used, &used, used + bytes,
                                                  memory_order_acq_rel, memory_order_relaxed))
            return 1;
    }
    return 0;
}

static void unreserve_budget(FxExtensionDomain *d, uint32_t bytes) {
    atomic_fetch_sub_explicit(&d->used, bytes, memory_order_release);
}

void *fxi_ext_allocate_unlocked(FxExtensionDomain *d, uint32_t bytes) {
    if (!reserve_budget(d, bytes))
        return 0;
    void *p = d->memory.allocate(d->memory.context, bytes);
    if (!p) {
        unreserve_budget(d, bytes);
        return 0;
    }
    memset(p, 0, bytes);
    return p;
}

void fxi_ext_release_unlocked(FxExtensionDomain *d, void *p, uint32_t bytes) {
    if (!p) return;
    d->memory.release(d->memory.context, p);
    unreserve_budget(d, bytes);
}

static void release_unlocked(FxExtensionDomain *d, void *p, uint32_t bytes) {
    fxi_ext_release_unlocked(d, p, bytes);
}

FxExtensionDomain *fx_extensions_create(FxIndexMemory memory, uint32_t budget) {
    if (!memory.allocate || !memory.release || budget < sizeof(FxExtensionDomain))
        return 0;
    FxExtensionDomain *d = memory.allocate(memory.context, (uint32_t)sizeof(*d));
    if (!d)
        return 0;
    memset(d, 0, sizeof(*d));
    d->memory = memory;
    d->budget = budget;
    atomic_init(&d->used, (uint32_t)sizeof(*d));
    return d;
}

FxResult fxi_ext_client(FxExtensionDomain *d, FxPlatformOwner *o, Client **out) {
    Client *c = (void *)atomic_load_explicit(&o->extensions, memory_order_acquire);
    if (c) {
        *out = c;
        return FX_OK;
    }
    Client *fresh = fxi_ext_allocate_unlocked(d, (uint32_t)sizeof(*fresh));
    if (!fxi_ext_lock(&d->lock)) {
        fxi_ext_release_unlocked(d, fresh, (uint32_t)sizeof(*fresh));
        return FX_BUSY;
    }
    c = (void *)atomic_load_explicit(&o->extensions, memory_order_acquire);
    if (!c && fresh) {
        c = fresh;
        fresh = NULL;
        c->owner = o;
        c->domain = d;
        c->next_log = 1u;
        c->oldest_log = 1u;
        c->next = atomic_load_explicit(&d->clients, memory_order_relaxed);
        atomic_store_explicit(&d->clients, c, memory_order_release);
        atomic_store_explicit(&o->extensions, (uintptr_t)c, memory_order_release);
    }
    fxi_ext_unlock(&d->lock);
    fxi_ext_release_unlocked(d, fresh, (uint32_t)sizeof(*fresh));
    *out = c;
    return c ? FX_OK : FX_BUDGET;
}

void fx_extensions_pulse(FxPlatformOwner *o, uint64_t now) {
    if (!o)
        return;
    Client *c = (void *)atomic_load_explicit(&o->extensions, memory_order_acquire);
    o->module_time_ms = now;
    if (!c || !fxi_ext_lock(&c->lock))
        return;
    c->now = now;
    uint32_t wake = 0u;
    for (Timer *t = c->timers; t; t = t->next)
        if (t->info.armed && now >= t->info.deadline_ms) {
            uint64_t n = t->info.period_ms ? (now - t->info.deadline_ms) / t->info.period_ms + 1u : 1u;
            if (n > UINT64_MAX - t->info.expirations)
                t->info.expirations = UINT64_MAX;
            else
                t->info.expirations += n;
            if (!t->info.period_ms || n > (UINT64_MAX - t->info.deadline_ms) / t->info.period_ms) {
                t->info.armed = 0u;
                if (!--c->timers_armed)
                    atomic_fetch_sub(&o->tick_subscriptions, 1u);
            } else
                t->info.deadline_ms += n * t->info.period_ms;
            wake = 1u;
        }
    fxi_ext_unlock(&c->lock);
    if (wake)
        fx_platform_wake(o);
}

FxResult fx_extensions_stop(FxPlatformOwner *o) {
    if (!o)
        return FX_ARGUMENT;
    Client *c = (void *)atomic_load_explicit(&o->extensions, memory_order_acquire);
    if (!c)
        return FX_OK;
    if (!fxi_ext_lock(&c->lock))
        return FX_BUSY;
    c->closed = 1u;
    if (c->timers_armed) {
        c->timers_armed = 0u;
        atomic_fetch_sub(&o->tick_subscriptions, 1u);
    }
    FxLogRecord *old_logs = c->logs;
    uint32_t old_log_cap = c->log_capacity;
    c->logs = NULL;
    c->log_capacity = 0u;
    Timer *old_timers = c->timers;
    c->timers = NULL;
    fxi_ext_unlock(&c->lock);
    FxExtensionDomain *d = c->domain;
    if (old_logs)
        release_unlocked(d, old_logs, old_log_cap * (uint32_t)sizeof(FxLogRecord));
    while (old_timers) {
        Timer *next = old_timers->next;
        release_unlocked(d, old_timers, (uint32_t)sizeof(*old_timers));
        old_timers = next;
    }
    if (!fxi_ext_lock(&d->lock))
        return FX_BUSY;
    uint32_t busy = 0u;
    for (Provider *p = d->providers; p; p = p->next)
        if (p->owner == o) {
            atomic_store_explicit(&p->active, 0u, memory_order_release);
            if (atomic_load(&p->calls))
                busy = 1u;
        }
    for (Stream *s = d->streams; s; s = s->next)
        if (s->owner == o) {
            if (s->info.active) {
                s->info.active = 0u;
                fx_stream_close((void *)(uintptr_t)s->info.address);
            }
        }
    fxi_ext_unlock(&d->lock);
    return busy ? FX_BUSY : FX_OK;
}

static FxResult handle_self_info(FxPlatformOwner *o, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->arg[2] || q->arg[3] || q->bytes)
        return FX_ARGUMENT;
    FxModuleSelfInfo info = {.abi = 1u,
                             .bytes = sizeof(info),
                             .owner = o->owner,
                             .generation = o->generation,
                             .purpose = o->kind,
                             .entry_abi = o->module_entry_abi,
                             .image_bytes = o->module_bytes,
                             .capabilities = o->capabilities,
                             .image = (uintptr_t)o->module_image};
    memcpy(info.target, o->platform->module_identity, 32u);
    memcpy(a->data, &info, sizeof(info));
    a->bytes = sizeof(info);
    return FX_OK;
}

FxResult fx_extensions_resource(void *context, uint32_t operation, const FxNamedBinding *b,
                                FxPlatformOwner *o, uint64_t token, uint64_t *cookie,
                                const FxServiceRequest *q, FxServiceReply *a) {
    (void)token;
    FxExtensionDomain *d = context ? context : fx_native_extensions(o);
    if (!d)
        return FX_BUDGET;
    if (operation == FX_RESOURCE_ATTACH) {
        Client *c;
        FxResult result = fxi_ext_client(d, o, &c);
        if (result != FX_OK)
            return result;
        *cookie = (uintptr_t)c;
        return FX_OK;
    }
    if (operation == FX_RESOURCE_DETACH) {
        *cookie = 0u;
        return FX_OK;
    }
    if (operation == FX_RESOURCE_PANIC)
        return fx_extensions_stop(o);
    Client *c = (void *)(uintptr_t)*cookie;
    if (operation != FX_RESOURCE_CALL || !c || c->owner != o || !q || !a)
        return FX_ARGUMENT;
    if (!fxi_ext_lock(&c->lock))
        return FX_BUSY;
    FxResult r = FX_STATE;
    int unlocked = 0;
    if (!c->closed) {
        if (fxi_ext_equal(b->name, "core.self"))
            r = handle_self_info(o, q, a);
        else if (fxi_ext_equal(b->name, "core.streams"))
            r = fxi_ext_handle_streams(c, q, a);
        else if (fxi_ext_equal(b->name, "core.logs"))
            r = fxi_ext_handle_logs(c, q, a);
        else if (fxi_ext_equal(b->name, "core.time"))
            r = fxi_ext_handle_times(c, q, a);
        else if (fxi_ext_equal(b->name, "core.providers"))
            r = fxi_ext_handle_providers(d, o, c, q, a, &unlocked);
        else
            r = FX_CAPABILITY;
    }
    if (!unlocked)
        fxi_ext_unlock(&c->lock);
    return r;
}
