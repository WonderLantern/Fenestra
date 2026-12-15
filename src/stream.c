#include "fenestra_memory.h"
#include "fenestra_stream.h"
FxResult fx_stream_layout(uint32_t slots, uint32_t payload, uint32_t *bytes, uint32_t *stride) {
    if (!bytes || !stride || !slots || (slots & (slots - 1u)) || !payload)
        return FX_ARGUMENT;
    if (payload > UINT32_MAX - 95u)
        return FX_BOUNDS;
    uint32_t step = (payload + 95u) & ~63u;
    if (slots > (UINT32_MAX - FX_STREAM_HEADER) / step)
        return FX_BOUNDS;
    *stride = step;
    *bytes = FX_STREAM_HEADER + slots * step;
    return FX_OK;
}
typedef struct {
    uint32_t bytes, slots, stride, payload;
    uint64_t epoch;
} StreamGeom;
static int snapshot_geometry(const FxStream *s, uint32_t max_bytes, StreamGeom *g) {
    if (!s || ((uintptr_t)s & 63u))
        return 0;
    const volatile FxStream *vs = s;
    uint32_t abi = vs->abi;
    uint32_t bytes = vs->bytes;
    uint32_t slots = vs->slots;
    uint32_t stride = vs->stride;
    uint32_t payload = vs->payload;
    uint64_t epoch = vs->epoch;
    atomic_signal_fence(memory_order_acquire);
    uint32_t calc_bytes = 0u, calc_stride = 0u;
    if (abi != FX_STREAM_ABI || !epoch ||
        fx_stream_layout(slots, payload, &calc_bytes, &calc_stride) != FX_OK ||
        bytes != calc_bytes || stride != calc_stride)
        return 0;
    if (max_bytes && bytes > max_bytes)
        return 0;
    if (g) *g = (StreamGeom){bytes, slots, stride, payload, epoch};
    return 1;
}
static int valid(const FxStream *s) {
    return snapshot_geometry(s, 0u, NULL);
}
FxResult fx_stream_init(void *memory, uint32_t capacity, uint32_t slots, uint32_t payload, uint64_t epoch) {
    uint32_t bytes, stride;
    FxResult r = fx_stream_layout(slots, payload, &bytes, &stride);
    if (r != FX_OK)
        return r;
    if (!memory || ((uintptr_t)memory & 63u) || !epoch || capacity < bytes)
        return FX_ARGUMENT;
    /* Init is before publication, or after EXTERNALLY proven full quiescence. */
    memset(memory, 0, bytes);
    FxStream *s = memory;
    s->abi = FX_STREAM_ABI;
    s->bytes = bytes;
    s->slots = slots;
    s->stride = stride;
    s->payload = payload;
    s->epoch = epoch;
    s->clock_id = FX_CLOCK_MONOTONIC_NS;
    s->clock_hz = 1000000000u;
    atomic_init(&s->written, 0u);
    atomic_init(&s->read, 0u);
    atomic_init(&s->dropped, 0u);
    atomic_init(&s->producer, 0u);
    atomic_init(&s->consumer, 0u);
    atomic_init(&s->closed, 0u);
    atomic_init(&s->fault, 0u);
    atomic_init(&s->producer_nonce, 0u);
    atomic_init(&s->consumer_nonce, 0u);
    return FX_OK;
}
static FxStreamFrame *frame_at(FxStream *s, const StreamGeom *g, uint64_t position) {
    return (void *)((uint8_t *)s + FX_STREAM_HEADER + (position & (g->slots - 1u)) * g->stride);
}
static FxResult fail(FxStream *s, FxResult r) {
    atomic_store_explicit(&s->fault, (uint32_t)r, memory_order_release);
    return r;
}
FxResult fx_stream_produce_bounded(FxStream *s, uint32_t max_bytes, FxStreamSpan *out) {
    StreamGeom g;
    if (!snapshot_geometry(s, max_bytes, &g) || !out)
        return FX_ARGUMENT;
    if (atomic_load_explicit(&s->closed, memory_order_seq_cst))
        return FX_STATE;
    uint32_t zero = 0u;
    /* Dekker StoreLoad pair with fx_stream_close()/fx_stream_quiesced() (P1-18). */
    if (!atomic_compare_exchange_strong_explicit(&s->producer, &zero, 1u, memory_order_seq_cst,
                                                 memory_order_relaxed))
        return FX_BUSY;
    uint64_t w = atomic_load_explicit(&s->written, memory_order_relaxed),
             r = atomic_load_explicit(&s->read, memory_order_acquire);
    uint64_t pnonce = atomic_load_explicit(&s->producer_nonce, memory_order_relaxed);
    FxResult result = FX_OK;
    if (atomic_load_explicit(&s->closed, memory_order_seq_cst))
        result = FX_STATE;
    else if (w < r || w - r > g.slots)
        result = fail(s, FX_INTEGRITY);
    else if (w == UINT64_MAX || pnonce == UINT64_MAX)
        result = fail(s, FX_BUDGET);
    else if (w - r == g.slots) {
        atomic_fetch_add_explicit(&s->dropped, 1u, memory_order_relaxed);
        result = FX_BUSY;
    }
    if (result != FX_OK) {
        atomic_store_explicit(&s->producer, 0u, memory_order_release);
        return result;
    }
    uint64_t next_nonce = pnonce + 1u;
    atomic_store_explicit(&s->producer_nonce, next_nonce, memory_order_relaxed);
    *out = (FxStreamSpan){.data = frame_at(s, &g, w) + 1,
                          .capacity = g.payload,
                          .position = w,
                          .epoch = g.epoch,
                          .nonce = next_nonce};
    return FX_OK;
}
FxResult fx_stream_produce(FxStream *s, FxStreamSpan *out) {
    return fx_stream_produce_bounded(s, 0u, out);
}
static int matches_geom(FxStream *s, uint32_t max_bytes, const FxStreamSpan *p, uint32_t producer, StreamGeom *g) {
    return snapshot_geometry(s, max_bytes, g) && p && p->epoch == g->epoch &&
           p->data == frame_at(s, g, p->position) + 1 && p->capacity == g->payload &&
           atomic_load_explicit(producer ? &s->producer : &s->consumer, memory_order_acquire) == 1u &&
           p->nonce == atomic_load_explicit(producer ? &s->producer_nonce : &s->consumer_nonce, memory_order_relaxed) &&
           p->position == atomic_load_explicit(producer ? &s->written : &s->read, memory_order_relaxed);
}
FxResult fx_stream_commit_bounded(FxStream *s, uint32_t max_bytes, const FxStreamSpan *p, uint32_t bytes,
                                  uint32_t flags, uint64_t timestamp) {
    StreamGeom g;
    if (!matches_geom(s, max_bytes, p, 1u, &g))
        return FX_STALE;
    if (bytes > g.payload)
        return FX_BOUNDS; /* Claim remains available for cancel/retry. */
    if (atomic_load_explicit(&s->closed, memory_order_acquire))
        return fx_stream_cancel_bounded(s, max_bytes, p) == FX_OK ? FX_STATE : FX_STALE;
    FxStreamFrame *f = frame_at(s, &g, p->position);
    *f = (FxStreamFrame){p->position, timestamp, bytes, flags, 0u};
    atomic_store_explicit(&s->written, p->position + 1u, memory_order_release);
    atomic_store_explicit(&s->producer, 0u, memory_order_release);
    return FX_OK;
}
FxResult fx_stream_commit(FxStream *s, const FxStreamSpan *p, uint32_t bytes, uint32_t flags,
                          uint64_t timestamp) {
    return fx_stream_commit_bounded(s, 0u, p, bytes, flags, timestamp);
}
FxResult fx_stream_cancel_bounded(FxStream *s, uint32_t max_bytes, const FxStreamSpan *p) {
    StreamGeom g;
    if (!matches_geom(s, max_bytes, p, 1u, &g))
        return FX_STALE;
    atomic_store_explicit(&s->producer, 0u, memory_order_release);
    return FX_OK;
}
FxResult fx_stream_cancel(FxStream *s, const FxStreamSpan *p) {
    return fx_stream_cancel_bounded(s, 0u, p);
}
FxResult fx_stream_consume_bounded(FxStream *s, uint32_t max_bytes, FxStreamSpan *out) {
    StreamGeom g;
    if (!snapshot_geometry(s, max_bytes, &g) || !out)
        return FX_ARGUMENT;
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong_explicit(&s->consumer, &zero, 1u, memory_order_acquire,
                                                 memory_order_relaxed))
        return FX_BUSY;
    uint64_t r = atomic_load_explicit(&s->read, memory_order_relaxed),
             w = atomic_load_explicit(&s->written, memory_order_acquire);
    uint64_t cnonce = atomic_load_explicit(&s->consumer_nonce, memory_order_relaxed);
    FxStreamFrame *f = frame_at(s, &g, r);
    FxResult result = FX_OK;
    if (w < r || w - r > g.slots)
        result = fail(s, FX_INTEGRITY);
    else if (w == r)
        result = FX_EMPTY;
    else if (cnonce == UINT64_MAX)
        result = fail(s, FX_BUDGET);
    else if (f->sequence != r || f->bytes > g.payload)
        result = fail(s, FX_INTEGRITY);
    if (result != FX_OK) {
        atomic_store_explicit(&s->consumer, 0u, memory_order_release);
        return result;
    }
    uint64_t next_nonce = cnonce + 1u;
    atomic_store_explicit(&s->consumer_nonce, next_nonce, memory_order_relaxed);
    *out = (FxStreamSpan){.data = f + 1,
                          .capacity = g.payload,
                          .bytes = f->bytes,
                          .flags = f->flags,
                          .position = r,
                          .epoch = g.epoch,
                          .timestamp = f->timestamp,
                          .nonce = next_nonce};
    return FX_OK;
}
FxResult fx_stream_consume(FxStream *s, FxStreamSpan *out) {
    return fx_stream_consume_bounded(s, 0u, out);
}
FxResult fx_stream_release_bounded(FxStream *s, uint32_t max_bytes, const FxStreamSpan *p) {
    StreamGeom g;
    if (!matches_geom(s, max_bytes, p, 0u, &g))
        return FX_STALE;
    atomic_store_explicit(&s->read, p->position + 1u, memory_order_release);
    atomic_store_explicit(&s->consumer, 0u, memory_order_release);
    return FX_OK;
}
FxResult fx_stream_release(FxStream *s, const FxStreamSpan *p) {
    return fx_stream_release_bounded(s, 0u, p);
}
FxResult fx_stream_set_clock(FxStream *s, uint32_t clock_id, uint32_t frequency) {
    if (!valid(s) || !clock_id || !frequency)
        return FX_ARGUMENT;
    /* Before publication only; an empty stream is not proof of no readers. */
    if (atomic_load(&s->written) || atomic_load(&s->read) || atomic_load(&s->producer) ||
        atomic_load(&s->consumer) || atomic_load(&s->closed))
        return FX_STATE;
    s->clock_id = clock_id;
    s->clock_hz = frequency;
    return FX_OK;
}
void fx_stream_close(FxStream *s) {
    if (valid(s))
        atomic_store_explicit(&s->closed, 1u, memory_order_seq_cst);
}
int fx_stream_quiesced(const FxStream *s) {
    return valid(s) && !atomic_load_explicit(&s->producer, memory_order_seq_cst) &&
           !atomic_load_explicit(&s->consumer, memory_order_seq_cst);
}
