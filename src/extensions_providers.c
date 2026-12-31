#include "internal/extensions_internal.h"

static void provider_info(Provider *p, FxProviderInfo *out) {
    *out = (FxProviderInfo){.token = p->token,
                            .features = p->features,
                            .version = p->version,
                            .owner = p->owner->owner,
                            .generation = p->owner->generation,
                            .active = atomic_load(&p->active),
                            .calls = atomic_load(&p->calls)};
    memcpy(out->name, p->name, 64u);
}

/* Caller holds d->lock. Checks owner phase, name uniqueness, token budget, and
 * finds an idle/inactive provider slot for reuse if one exists. */
static FxResult provider_find_slot(FxExtensionDomain *d, FxPlatformOwner *o, const char *name,
                                   Provider **slot_out, int *reused_out) {
    *slot_out = NULL;
    *reused_out = 0;
    if (o->phase != FX_OWNER_RUNNING)
        return FX_STATE;
    for (Provider *q = d->providers; q; q = q->next)
        if (q->owner->phase == FX_OWNER_RUNNING && atomic_load_explicit(&q->active, memory_order_acquire) &&
            fxi_ext_equal(q->name, name))
            return FX_BUSY;
    if (d->next == UINT64_MAX)
        return FX_BUDGET;
    for (Provider *reuse = d->providers; reuse; reuse = reuse->next) {
        if ((!atomic_load_explicit(&reuse->active, memory_order_acquire) ||
             reuse->owner->phase != FX_OWNER_RUNNING) &&
            atomic_load_explicit(&reuse->calls, memory_order_acquire) == 0u) {
            *slot_out = reuse;
            *reused_out = 1;
            break;
        }
    }
    return FX_OK;
}

FxResult fx_provider_publish(FxExtensionDomain *d, FxPlatformOwner *o, const FxProviderDeclaration *p,
                             uint64_t *token) {
    if (!d || !o || !p || !token || !p->call || !p->version || !fxi_ext_name_valid(p->name))
        return FX_ARGUMENT;
    if (o->phase != FX_OWNER_RUNNING)
        return FX_STATE;
    Client *c;
    FxResult r = fxi_ext_client(d, o, &c);
    if (r != FX_OK)
        return r;
    if (!fxi_ext_lock(&d->lock))
        return FX_BUSY;
    Provider *q = NULL;
    int reused = 0;
    r = provider_find_slot(d, o, p->name, &q, &reused);
    Provider *fresh = NULL;
    if (r == FX_OK && !q) {
        /* Allocate outside d->lock so RTOS heap allocation never stalls other
         * extension domain callers (P2-3), and only when no reusable slot exists. */
        fxi_ext_unlock(&d->lock);
        fresh = fxi_ext_allocate_unlocked(d, (uint32_t)sizeof(*fresh));
        if (!fresh)
            return FX_BUDGET;
        if (!fxi_ext_lock(&d->lock)) {
            fxi_ext_release_unlocked(d, fresh, (uint32_t)sizeof(*fresh));
            return FX_BUSY;
        }
        r = provider_find_slot(d, o, p->name, &q, &reused);
        if (r == FX_OK && !q) {
            q = fresh;
            fresh = NULL;
        }
    }
    if (r == FX_OK && q) {
        Provider *saved_next = reused ? q->next : d->providers;
        memset(q, 0, sizeof(*q));
        q->owner = o;
        q->token = ++d->next;
        q->version = p->version;
        q->features = p->features;
        q->context = p->context;
        q->call = p->call;
        uint32_t i = 0u;
        while (p->name[i]) {
            q->name[i] = p->name[i];
            ++i;
        }
        q->next = saved_next;
        if (!reused) d->providers = q;
        atomic_store_explicit(&q->active, 1u, memory_order_release);
        *token = q->token;
    }
    fxi_ext_unlock(&d->lock);
    fxi_ext_release_unlocked(d, fresh, (uint32_t)sizeof(*fresh));
    if (r == FX_OK)
        fxi_ext_changed(d);
    return r;
}

FxResult fx_provider_lookup(FxExtensionDomain *d, const FxProviderLookup *request, FxProviderInfo *out) {
    if (!d || !request || !out || !fxi_ext_name_valid(request->name) || !request->minimum ||
        request->maximum < request->minimum)
        return FX_ARGUMENT;
    if (!fxi_ext_lock(&d->lock))
        return FX_BUSY;
    FxResult result = FX_EMPTY;
    for (Provider *p = d->providers; p; p = p->next)
        if (p->owner->phase == FX_OWNER_RUNNING && atomic_load_explicit(&p->active, memory_order_acquire) &&
            fxi_ext_equal(p->name, request->name) && p->version >= request->minimum &&
            p->version <= request->maximum && (p->features & request->features) == request->features) {
            provider_info(p, out);
            result = FX_OK;
            break;
        }
    fxi_ext_unlock(&d->lock);
    return result;
}

FxResult fx_provider_remove(FxExtensionDomain *d, FxPlatformOwner *o, uint64_t token) {
    if (!d || !o || !token)
        return FX_ARGUMENT;
    if (!fxi_ext_lock(&d->lock))
        return FX_BUSY;
    FxResult result = FX_STALE;
    for (Provider *p = d->providers; p; p = p->next)
        if (p->token == token && p->owner == o) {
            atomic_store_explicit(&p->active, 0u, memory_order_release);
            result = atomic_load_explicit(&p->calls, memory_order_acquire) ? FX_BUSY : FX_OK;
            break;
        }
    fxi_ext_unlock(&d->lock);
    if (result == FX_OK || result == FX_BUSY)
        fxi_ext_changed(d);
    return result;
}

FxResult fx_provider_call(FxExtensionDomain *d, FxPlatformOwner *o, uint64_t token, uint64_t operation,
                          const void *data, uint32_t bytes, FxServiceReply *reply) {
    if (!d || !o || !reply || (bytes && !data))
        return FX_ARGUMENT;
    if (!fxi_ext_lock(&d->lock))
        return FX_BUSY;
    Provider *p = d->providers;
    while (p && p->token != token)
        p = p->next;
    if (!p ||
        (!atomic_load_explicit(&p->active, memory_order_acquire) || p->owner->phase != FX_OWNER_RUNNING)) {
        fxi_ext_unlock(&d->lock);
        return FX_STALE;
    }
    atomic_fetch_add_explicit(&p->calls, 1u, memory_order_acq_rel);
    fxi_ext_unlock(&d->lock);
    FxProviderClient caller = {1u, sizeof(caller), o->owner, o->generation};
    reply->bytes = 0u;
    FxResult result = p->call(p->context, &caller, operation, data, bytes, reply);
    atomic_fetch_sub_explicit(&p->calls, 1u, memory_order_release);
    if (reply->bytes > FX_SERVICE_BYTES) {
        reply->bytes = 0u;
        return FX_BOUNDS;
    }
    return result;
}

static FxResult provider_enum(FxExtensionDomain *d, uint64_t after_token, FxServiceReply *a) {
    if (!fxi_ext_lock(&d->lock))
        return FX_BUSY;
    Provider *selected = 0;
    for (Provider *p = d->providers; p; p = p->next)
        if (p->token > after_token && p->owner->phase == FX_OWNER_RUNNING &&
            atomic_load(&p->active) && (!selected || p->token < selected->token))
            selected = p;
    FxResult r = selected ? FX_OK : FX_EMPTY;
    if (selected) {
        FxProviderInfo info;
        provider_info(selected, &info);
        memcpy(a->data, &info, sizeof(info));
        a->bytes = sizeof(info);
        a->value[0] = selected->token;
    }
    fxi_ext_unlock(&d->lock);
    return r;
}

FxResult fxi_ext_handle_providers(FxExtensionDomain *d, FxPlatformOwner *o, Client *c,
                                  const FxServiceRequest *q, FxServiceReply *a, int *unlocked_out) {
    if (q->arg[2] == FX_PROVIDER_LOOKUP && q->bytes == sizeof(FxProviderLookup) && !q->arg[3]) {
        FxProviderLookup lookup;
        FxProviderInfo info;
        memcpy(&lookup, q->data, sizeof(lookup));
        FxResult r = fx_provider_lookup(d, &lookup, &info);
        if (r == FX_OK) {
            memcpy(a->data, &info, sizeof(info));
            a->bytes = sizeof(info);
        }
        return r;
    }
    if (q->arg[2] == FX_PROVIDER_REMOVE && !q->bytes)
        return fx_provider_remove(d, o, q->arg[3]);
    if (q->arg[2] == FX_PROVIDER_ENUM && !q->bytes)
        return provider_enum(d, q->arg[3], a);
    if (q->arg[2] == FX_PROVIDER_CALL && q->bytes >= sizeof(FxProviderRequest) && !q->arg[3]) {
        FxProviderRequest p;
        memcpy(&p, q->data, sizeof(p));
        /* Never hold client/domain locks while calling extension code. */
        fxi_ext_unlock(&c->lock);
        *unlocked_out = 1;
        return fx_provider_call(d, o, p.token, p.operation, q->data + sizeof(p),
                                q->bytes - (uint32_t)sizeof(p), a);
    }
    if (q->arg[2] == FX_PROVIDER_QUERY && !q->bytes && !q->arg[3]) {
        if (!fxi_ext_lock(&d->lock))
            return FX_BUSY;
        a->value[0] = FX_PROVIDER_ABI;
        a->value[1] = d->budget;
        a->value[2] = atomic_load_explicit(&d->used, memory_order_acquire);
        a->value[3] = atomic_load(&d->revision);
        fxi_ext_unlock(&d->lock);
        return FX_OK;
    }
    return FX_ARGUMENT;
}
