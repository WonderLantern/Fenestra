#include "internal/extensions_internal.h"

static int stream_header_matches(const FxStreamInfo *info) {
    const volatile FxStream *live = (const volatile FxStream *)(uintptr_t)info->address;
    if (!live || ((uintptr_t)live & 63u))
        return 0;
    uint32_t abi = live->abi, bytes = live->bytes, slots = live->slots, stride = live->stride,
             payload = live->payload;
    uint64_t epoch = live->epoch;
    atomic_signal_fence(memory_order_acquire);
    uint32_t calc_bytes = 0u, calc_stride = 0u;
    if (abi != FX_STREAM_ABI || !epoch || epoch != info->epoch || slots != info->slots ||
        payload != info->payload || bytes != info->bytes ||
        fx_stream_layout(slots, payload, &calc_bytes, &calc_stride) != FX_OK ||
        calc_bytes != info->bytes || stride != calc_stride)
        return 0;
    const FxStream *as = (const FxStream *)(uintptr_t)info->address;
    if (atomic_load_explicit(&as->closed, memory_order_acquire) ||
        atomic_load_explicit(&as->fault, memory_order_acquire))
        return 0;
    return 1;
}

/* Caller holds d->lock. Checks name collision, token budget, and reusable slot. */
static FxResult stream_find_slot(FxExtensionDomain *d, FxPlatformOwner *owner, const char *name,
                                 Stream **slot_out, int *reused_out) {
    *slot_out = NULL;
    *reused_out = 0;
    for (Stream *cur = d->streams; cur; cur = cur->next) {
        if (cur->owner == owner && cur->info.active && fxi_ext_equal(cur->info.name, name))
            return FX_BUSY;
        if (!*slot_out && !cur->info.active) {
            *slot_out = cur;
            *reused_out = 1;
        }
    }
    return d->next == UINT64_MAX ? FX_BUDGET : FX_OK;
}

static FxResult stream_validate_registration(Client *c, const FxServiceRequest *q,
                                             FxStreamRegistration *p_out, FxStream *header_out,
                                             uint32_t *bytes_out) {
    if (q->bytes != sizeof(FxStreamRegistration) || q->arg[3])
        return FX_ARGUMENT;
    memcpy(p_out, q->data, sizeof(*p_out));
    if (!fxi_ext_name_valid(p_out->name) || !p_out->epoch || p_out->reserved ||
        (p_out->address & 63u) || p_out->bytes < sizeof(FxStream))
        return FX_ARGUMENT;
    /* Validate the ENTIRE shared range as module-owned writable data before
     * retaining a pointer. No per-frame copying and no executable text alias. */
    FxResult r = fx_platform_module_range(c->owner, p_out->address, p_out->bytes, 1u);
    if (r != FX_OK)
        return r;
    r = fx_platform_module_transfer(c->owner, p_out->address, header_out, sizeof(*header_out), 0u);
    if (r != FX_OK)
        return r;
    uint32_t bytes, stride;
    if (header_out->abi != FX_STREAM_ABI || !header_out->epoch || header_out->epoch != p_out->epoch ||
        !header_out->clock_id || !header_out->clock_hz ||
        atomic_load_explicit(&header_out->closed, memory_order_relaxed) ||
        atomic_load_explicit(&header_out->fault, memory_order_relaxed) ||
        fx_stream_layout(header_out->slots, header_out->payload, &bytes, &stride) != FX_OK ||
        bytes != p_out->bytes || header_out->bytes != bytes || header_out->stride != stride)
        return FX_INTEGRITY;
    *bytes_out = bytes;
    return FX_OK;
}

static FxResult stream_register(Client *c, const FxServiceRequest *q, FxServiceReply *a) {
    FxStreamRegistration p;
    FxStream header;
    uint32_t bytes = 0u;
    FxResult r = stream_validate_registration(c, q, &p, &header, &bytes);
    if (r != FX_OK)
        return r;
    FxExtensionDomain *d = c->domain;
    if (!fxi_ext_lock(&d->lock))
        return FX_BUSY;
    Stream *s = NULL;
    int reused = 0;
    r = stream_find_slot(d, c->owner, p.name, &s, &reused);
    Stream *fresh = NULL;
    if (r == FX_OK && !s) {
        fxi_ext_unlock(&d->lock);
        fresh = fxi_ext_allocate_unlocked(d, (uint32_t)sizeof(*fresh));
        if (!fresh)
            return FX_BUDGET;
        if (!fxi_ext_lock(&d->lock)) {
            fxi_ext_release_unlocked(d, fresh, (uint32_t)sizeof(*fresh));
            return FX_BUSY;
        }
        r = stream_find_slot(d, c->owner, p.name, &s, &reused);
        if (r == FX_OK && !s) {
            s = fresh;
            fresh = NULL;
        }
    }
    if (r == FX_OK && s) {
        Stream *saved_next = reused ? s->next : d->streams;
        s->owner = c->owner;
        s->info = (FxStreamInfo){.token = ++d->next,
                                 .address = p.address,
                                 .epoch = p.epoch,
                                 .bytes = bytes,
                                 .slots = header.slots,
                                 .payload = header.payload,
                                 .owner = c->owner->owner,
                                 .generation = c->owner->generation,
                                 .active = 1u,
                                 .clock_id = header.clock_id,
                                 .clock_hz = header.clock_hz};
        memcpy(s->info.name, p.name, 64u);
        s->next = saved_next;
        if (!reused) d->streams = s;
        memcpy(a->data, &s->info, sizeof(s->info));
        a->bytes = sizeof(s->info);
    }
    fxi_ext_unlock(&d->lock);
    fxi_ext_release_unlocked(d, fresh, (uint32_t)sizeof(*fresh));
    return r;
}

FxResult fx_extensions_stream(FxExtensionDomain *d, uint64_t token, FxStreamInfo *out) {
    if (!d || !out || !token)
        return FX_ARGUMENT;
    if (!fxi_ext_lock(&d->lock))
        return FX_BUSY;
    FxResult r = FX_STALE;
    FxStreamInfo found = {0};
    for (Stream *s = d->streams; s; s = s->next)
        if (s->info.token == token && s->info.active && s->owner &&
            s->owner->phase == FX_OWNER_RUNNING) {
            found = s->info;
            r = FX_OK;
            break;
        }
    if (r == FX_OK && !stream_header_matches(&found))
        r = FX_INTEGRITY;
    fxi_ext_unlock(&d->lock);
    if (r != FX_OK)
        return r;
    *out = found;
    return FX_OK;
}

FxResult fxi_ext_handle_streams(Client *c, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->arg[2] == FX_STREAM_REGISTER)
        return stream_register(c, q, a);
    if (q->bytes)
        return FX_ARGUMENT;
    if (q->arg[2] == FX_STREAM_QUERY) {
        if (q->arg[3])
            return FX_ARGUMENT;
        a->value[0] = FX_STREAM_ABI;
        a->value[1] = FX_STREAM_HEADER;
        a->value[2] = FX_STREAM_ALIGNMENT;
        return FX_OK;
    }
    if (q->arg[2] == FX_STREAM_LOOKUP) {
        FxStreamInfo info;
        FxResult r = fx_extensions_stream(c->domain, q->arg[3], &info);
        if (r == FX_OK) {
            memcpy(a->data, &info, sizeof(info));
            a->bytes = sizeof(info);
        }
        return r;
    }
    if (q->arg[2] != FX_STREAM_REMOVE)
        return FX_ARGUMENT;
    FxExtensionDomain *d = c->domain;
    if (!fxi_ext_lock(&d->lock))
        return FX_BUSY;
    FxResult r = FX_STALE;
    for (Stream *s = d->streams; s; s = s->next)
        if (s->info.token == q->arg[3] && s->owner == c->owner) {
            if (s->info.active) {
                s->info.active = 0u;
                fx_stream_close((void *)(uintptr_t)s->info.address);
            }
            r = FX_OK;
            break;
        }
    fxi_ext_unlock(&d->lock);
    return r;
}

static FxResult logs_configure(Client *c, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[3] < FX_LOG_MIN_CAPACITY || q->arg[3] > FX_LOG_MAX_CAPACITY)
        return FX_ARGUMENT;
    uint32_t want = (uint32_t)q->arg[3];
    if (c->logs && want == c->log_capacity) {
        a->value[0] = c->log_capacity;
        return FX_OK;
    }
    uint32_t new_bytes = want * (uint32_t)sizeof(FxLogRecord);
    FxLogRecord *buf = fxi_ext_allocate_unlocked(c->domain, new_bytes);
    if (!buf)
        return FX_BUDGET;
    if (c->logs) {
        uint64_t oldest_cur = c->oldest_log;
        uint64_t keep_from = c->next_log > want ? c->next_log - want : 1u;
        if (keep_from < oldest_cur)
            keep_from = oldest_cur;
        if (keep_from > oldest_cur)
            c->dropped += (keep_from - oldest_cur);
        for (uint64_t seq = keep_from; seq < c->next_log; ++seq)
            buf[(seq - 1u) % want] = c->logs[(seq - 1u) % c->log_capacity];
        c->oldest_log = keep_from;
        fxi_ext_release_unlocked(c->domain, c->logs, c->log_capacity * (uint32_t)sizeof(FxLogRecord));
    }
    c->logs = buf;
    c->log_capacity = want;
    a->value[0] = want;
    return FX_OK;
}

FxResult fxi_ext_handle_logs(Client *c, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->arg[2] == FX_LOG_CONFIGURE)
        return logs_configure(c, q, a);
    if (!c->logs) {
        FxLogRecord *buf = fxi_ext_allocate_unlocked(c->domain, FX_LOG_DEFAULT_CAPACITY * (uint32_t)sizeof(FxLogRecord));
        if (!buf)
            return FX_BUDGET;
        c->log_capacity = FX_LOG_DEFAULT_CAPACITY;
        c->logs = buf;
    }
    uint64_t oldest = c->oldest_log;
    if (q->arg[2] == FX_LOG_QUERY) {
        if (q->bytes || q->arg[3])
            return FX_ARGUMENT;
        FxLogInfo info = {oldest, c->next_log, c->dropped, c->log_capacity, sizeof(FxLogRecord)};
        memcpy(a->data, &info, sizeof(info));
        a->bytes = sizeof(info);
        return FX_OK;
    }
    if (q->arg[2] == FX_LOG_WRITE) {
        if (q->bytes != sizeof(FxLogWrite) || q->arg[3])
            return FX_ARGUMENT;
        FxLogWrite p;
        memcpy(&p, q->data, sizeof(p));
        if (p.bytes > FX_LOG_TEXT || p.level > FX_LOG_ERROR)
            return FX_ARGUMENT;
        if (c->next_log == UINT64_MAX)
            return FX_BUDGET;
        if (c->next_log - c->oldest_log >= c->log_capacity) {
            ++c->dropped;
            ++c->oldest_log;
        }
        FxLogRecord *r = &c->logs[(c->next_log - 1u) % c->log_capacity];
        *r = (FxLogRecord){.sequence = c->next_log++,
                           .time_ms = c->owner->module_time_ms,
                           .owner = c->owner->owner,
                           .generation = c->owner->generation,
                           .level = p.level,
                           .bytes = p.bytes};
        memcpy(r->text, p.text, p.bytes);
        a->value[0] = r->sequence;
        return FX_OK;
    }
    if (q->arg[2] == FX_LOG_READ) {
        if (q->bytes)
            return FX_ARGUMENT;
        uint64_t at = q->arg[3] ? q->arg[3] : oldest;
        a->value[0] = oldest;
        a->value[1] = c->next_log;
        if (at < oldest)
            return FX_STALE;
        if (at >= c->next_log)
            return FX_EMPTY;
        memcpy(a->data, &c->logs[(at - 1u) % c->log_capacity], sizeof(FxLogRecord));
        a->bytes = sizeof(FxLogRecord);
        return FX_OK;
    }
    return FX_ARGUMENT;
}

static FxResult times_query(Client *c, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[3])
        return FX_ARGUMENT;
    a->value[0] = c->owner->module_time_ms;
    a->value[1] = 1000u;
    const FxNamedBinding *clock = fx_platform_find(c->owner, "core.context");
    if (clock && c->owner->platform->io.call) {
        uint64_t args[8] = {FX_CONTEXT_COUNTER}, counter = 0u, hz = 0u;
        FxPlatformIO io = c->owner->platform->io;
        if (io.call(io.context, clock, args, &counter) == FX_OK) {
            args[0] = FX_CONTEXT_FREQUENCY;
            if (io.call(io.context, clock, args, &hz) == FX_OK && hz) {
                a->value[2] = counter;
                a->value[3] = hz;
                if (hz <= UINT32_MAX)
                    (void)fx_time_scale(counter, (uint32_t)hz, 1000u, &a->value[0]);
            }
        }
    }
    return FX_OK;
}

static FxResult times_create(Client *c, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->bytes || q->arg[3])
        return FX_ARGUMENT;
    /* c->lock is already held by fx_extensions_resource(), so scanning
     * c->timers for a reusable slot first avoids speculative allocation. */
    Timer *t = c->timers;
    while (t && !t->released)
        t = t->next;
    Timer *fresh = NULL;
    if (!t) {
        fresh = fxi_ext_allocate_unlocked(c->domain, (uint32_t)sizeof(*fresh));
        if (!fresh)
            return FX_BUDGET;
    }
    if (!fxi_ext_lock(&c->domain->lock)) {
        fxi_ext_release_unlocked(c->domain, fresh, (uint32_t)sizeof(*fresh));
        return FX_BUSY;
    }
    if (c->domain->next == UINT64_MAX)
        t = 0;
    else if (!t) {
        t = fresh;
        fresh = NULL;
        t->next = c->timers;
        c->timers = t;
    }
    if (t) {
        t->released = 0u;
        t->info = (FxTimerInfo){.token = ++c->domain->next};
        a->value[0] = t->info.token;
    }
    fxi_ext_unlock(&c->domain->lock);
    fxi_ext_release_unlocked(c->domain, fresh, (uint32_t)sizeof(*fresh));
    return t ? FX_OK : FX_BUDGET;
}

FxResult fxi_ext_handle_times(Client *c, const FxServiceRequest *q, FxServiceReply *a) {
    if (q->arg[2] == FX_TIME_QUERY)
        return times_query(c, q, a);
    if (q->arg[2] == FX_TIME_CREATE)
        return times_create(c, q, a);
    FxTimerRequest p = {.token = q->arg[3]};
    if (q->arg[2] == FX_TIME_ARM) {
        if (q->bytes != sizeof(p) || q->arg[3])
            return FX_ARGUMENT;
        memcpy(&p, q->data, sizeof(p));
    } else if (q->bytes)
        return FX_ARGUMENT;
    Timer *t = c->timers;
    while (t && t->info.token != p.token)
        t = t->next;
    if (!t || t->released)
        return FX_STALE;
    if (q->arg[2] == FX_TIME_ARM) {
        if (!p.deadline_ms)
            return FX_ARGUMENT;
        if (!t->info.armed && !c->timers_armed++)
            atomic_fetch_add(&c->owner->tick_subscriptions, 1u);
        t->info.deadline_ms = p.deadline_ms;
        t->info.period_ms = p.period_ms;
        t->info.expirations = 0u;
        t->info.armed = 1u;
    } else if (q->arg[2] == FX_TIME_CANCEL || q->arg[2] == FX_TIME_RELEASE) {
        if (t->info.armed && !--c->timers_armed)
            atomic_fetch_sub(&c->owner->tick_subscriptions, 1u);
        t->info.armed = 0u;
        if (q->arg[2] == FX_TIME_RELEASE)
            t->released = 1u;
    } else if (q->arg[2] != FX_TIME_POLL)
        return FX_ARGUMENT;
    memcpy(a->data, &t->info, sizeof(t->info));
    a->bytes = sizeof(t->info);
    return FX_OK;
}
