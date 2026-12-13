#include "fenestra_frame_broker.h"
#include "fenestra_memory.h"

enum {
    SLOT_FREE = 0u,
    SLOT_WRITING = 1u,
    SLOT_PUBLISHED = 2u
};

#define REF_MASK UINT64_C(0x3fffffff)
#define STATE_SHIFT 30u
#define STATE_MASK UINT64_C(3)
#define GEN_SHIFT 32u

static inline uint64_t pack_word(uint32_t gen, uint32_t st, uint32_t refs) {
    return ((uint64_t)gen << GEN_SHIFT) | (((uint64_t)(st & 3u)) << STATE_SHIFT) | ((uint64_t)refs & REF_MASK);
}

static inline uint32_t word_gen(uint64_t w) { return (uint32_t)(w >> GEN_SHIFT); }
static inline uint32_t word_state(uint64_t w) { return (uint32_t)((w >> STATE_SHIFT) & STATE_MASK); }
static inline uint32_t word_refs(uint64_t w) { return (uint32_t)(w & REF_MASK); }

static int valid_broker(const FxFrameBroker *b) {
    return b && b->abi == FX_FRAME_BROKER_ABI &&
           b->bytes == (uint32_t)sizeof(*b) &&
           b->slot_count >= 1u && b->slot_count <= FX_FRAME_BROKER_MAX_SLOTS &&
           b->epoch != 0u;
}

static void release_slot_ref(FxFrameSlot *slot, uint32_t gen) {
    uint64_t cur = atomic_load_explicit(&slot->state_word, memory_order_acquire);
    while (word_gen(cur) == gen && word_refs(cur) > 0u) {
        uint64_t dec = pack_word(word_gen(cur), word_state(cur), word_refs(cur) - 1u);
        if (atomic_compare_exchange_weak_explicit(&slot->state_word, &cur, dec,
                                                  memory_order_seq_cst, memory_order_acquire))
            break;
    }
}

FxResult fx_frame_broker_init(FxFrameBroker *broker, uint32_t slot_count, uint64_t epoch) {
    if (!broker || !slot_count || slot_count > FX_FRAME_BROKER_MAX_SLOTS || !epoch)
        return FX_ARGUMENT;
    memset(broker, 0, sizeof(*broker));
    broker->abi = FX_FRAME_BROKER_ABI;
    broker->bytes = (uint32_t)sizeof(*broker);
    broker->slot_count = slot_count;
    broker->epoch = epoch;
    atomic_init(&broker->producer_busy, 0u);
    atomic_init(&broker->closed, 0u);
    atomic_init(&broker->sequence, 0u);
    atomic_init(&broker->published, 0u);
    atomic_init(&broker->dropped_publish, 0u);
    for (uint32_t i = 0u; i < FX_FRAME_BROKER_MAX_SLOTS; ++i) {
        atomic_init(&broker->slots[i].state_word, pack_word(1u, SLOT_FREE, 0u));
        atomic_init(&broker->slots[i].slot_seq, 0u);
    }
    for (uint32_t i = 0u; i < FX_FRAME_BROKER_CONSUMERS; ++i) {
        atomic_init(&broker->consumers[i].registered, 0u);
        atomic_init(&broker->consumers[i].policy, 0u);
        atomic_init(&broker->consumers[i].next_seq, 1u);
        atomic_init(&broker->consumers[i].acquired, 0u);
        atomic_init(&broker->consumers[i].dropped, 0u);
    }
    return FX_OK;
}

FxResult fx_frame_broker_subscribe(FxFrameBroker *broker, uint32_t consumer_id, uint32_t policy) {
    if (!valid_broker(broker) || consumer_id >= FX_FRAME_BROKER_CONSUMERS ||
        (policy != FX_FRAME_POLICY_LATEST && policy != FX_FRAME_POLICY_ORDERED))
        return FX_ARGUMENT;
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst))
        return FX_STATE;
    FxFrameConsumer *c = &broker->consumers[consumer_id];
    uint32_t expected = 0u;
    /* Three-state claim (0 -> 1 claiming -> 2 ready) prevents acquire() from
     * observing uninitialized policy/next_seq concurrently (P0-12). */
    if (!atomic_compare_exchange_strong_explicit(&c->registered, &expected, 1u,
                                                 memory_order_acq_rel, memory_order_acquire))
        return FX_BUSY;
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst)) {
        atomic_store_explicit(&c->registered, 0u, memory_order_release);
        return FX_STATE;
    }
    uint64_t cur_seq = atomic_load_explicit(&broker->sequence, memory_order_acquire);
    atomic_store_explicit(&c->policy, policy, memory_order_relaxed);
    /* Start from next upcoming frame (or latest currently available if cur_seq > 0). */
    atomic_store_explicit(&c->next_seq, cur_seq ? cur_seq : 1u, memory_order_relaxed);
    atomic_store_explicit(&c->acquired, 0u, memory_order_relaxed);
    atomic_store_explicit(&c->dropped, 0u, memory_order_relaxed);
    atomic_store_explicit(&c->registered, 2u, memory_order_release);
    return FX_OK;
}

FxResult fx_frame_broker_unsubscribe(FxFrameBroker *broker, uint32_t consumer_id) {
    if (!valid_broker(broker) || consumer_id >= FX_FRAME_BROKER_CONSUMERS)
        return FX_ARGUMENT;
    FxFrameConsumer *c = &broker->consumers[consumer_id];
    uint32_t expected = 2u;
    if (!atomic_compare_exchange_strong_explicit(&c->registered, &expected, 0u,
                                                 memory_order_acq_rel, memory_order_acquire))
        return FX_STATE;
    atomic_store_explicit(&c->policy, 0u, memory_order_release);
    return FX_OK;
}

FxResult fx_frame_broker_publish(FxFrameBroker *broker, const FxFrameDescriptor *desc, uint64_t *sequence_out) {
    if (!valid_broker(broker) || !desc || !desc->address || !desc->bytes)
        return FX_ARGUMENT;
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst))
        return FX_STATE;
    uint32_t expected = 0u;
    if (!atomic_compare_exchange_strong_explicit(&broker->producer_busy, &expected, 1u,
                                                 memory_order_seq_cst, memory_order_acquire))
        return FX_BUSY;
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst)) {
        atomic_store_explicit(&broker->producer_busy, 0u, memory_order_release);
        return FX_STATE;
    }
    if (atomic_load_explicit(&broker->sequence, memory_order_relaxed) == UINT64_MAX) {
        atomic_store_explicit(&broker->producer_busy, 0u, memory_order_release);
        return FX_BUDGET;
    }

    uint32_t chosen = UINT32_MAX;
    uint64_t chosen_word = 0u;
    /* Pass 1: claim an unused FREE slot. */
    for (uint32_t i = 0u; i < broker->slot_count; ++i) {
        uint64_t w = atomic_load_explicit(&broker->slots[i].state_word, memory_order_acquire);
        if (word_state(w) == SLOT_FREE && word_refs(w) == 0u) {
            uint32_t next_gen = word_gen(w) + 1u;
            if (!next_gen) next_gen = 1u;
            uint64_t writing = pack_word(next_gen, SLOT_WRITING, 0u);
            if (atomic_compare_exchange_strong_explicit(&broker->slots[i].state_word, &w, writing,
                                                         memory_order_acq_rel, memory_order_acquire)) {
                chosen = i;
                chosen_word = writing;
                break;
            }
        }
    }

    /* Pass 2: evict the oldest PUBLISHED slot that currently holds zero leases. */
    if (chosen == UINT32_MAX) {
        for (uint32_t attempt = 0u; attempt < broker->slot_count && chosen == UINT32_MAX; ++attempt) {
            uint32_t best = UINT32_MAX;
            uint64_t best_seq = UINT64_MAX;
            uint64_t best_w = 0u;
            for (uint32_t i = 0u; i < broker->slot_count; ++i) {
                uint64_t w = atomic_load_explicit(&broker->slots[i].state_word, memory_order_acquire);
                if (word_state(w) == SLOT_PUBLISHED && word_refs(w) == 0u) {
                    uint64_t seq = atomic_load_explicit(&broker->slots[i].slot_seq, memory_order_acquire);
                    if (best == UINT32_MAX || seq < best_seq) {
                        best_seq = seq;
                        best = i;
                        best_w = w;
                    }
                }
            }
            if (best == UINT32_MAX)
                break;
            uint32_t next_gen = word_gen(best_w) + 1u;
            if (!next_gen) next_gen = 1u;
            uint64_t writing = pack_word(next_gen, SLOT_WRITING, 0u);
            if (atomic_compare_exchange_strong_explicit(&broker->slots[best].state_word, &best_w, writing,
                                                         memory_order_acq_rel, memory_order_acquire)) {
                chosen = best;
                chosen_word = writing;
            }
        }
    }

    if (chosen == UINT32_MAX) {
        atomic_fetch_add_explicit(&broker->dropped_publish, 1u, memory_order_relaxed);
        atomic_store_explicit(&broker->producer_busy, 0u, memory_order_release);
        return FX_BUSY;
    }

    uint64_t seq = atomic_fetch_add_explicit(&broker->sequence, 1u, memory_order_relaxed) + 1u;
    FxFrameDescriptor stored = *desc;
    stored.sequence = seq;
    broker->slots[chosen].desc = stored;
    atomic_store_explicit(&broker->slots[chosen].slot_seq, seq, memory_order_release);
    uint64_t pub = pack_word(word_gen(chosen_word), SLOT_PUBLISHED, 0u);
    atomic_store_explicit(&broker->slots[chosen].state_word, pub, memory_order_release);
    atomic_fetch_add_explicit(&broker->published, 1u, memory_order_relaxed);
    atomic_store_explicit(&broker->producer_busy, 0u, memory_order_release);
    if (sequence_out)
        *sequence_out = seq;
    return FX_OK;
}

FxResult fx_frame_broker_acquire(FxFrameBroker *broker, uint32_t consumer_id, FxFrameLease *lease_out) {
    if (!valid_broker(broker) || consumer_id >= FX_FRAME_BROKER_CONSUMERS || !lease_out)
        return FX_ARGUMENT;
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst))
        return FX_STATE;
    FxFrameConsumer *c = &broker->consumers[consumer_id];
    if (atomic_load_explicit(&c->registered, memory_order_acquire) != 2u)
        return FX_STATE;
    uint32_t policy = atomic_load_explicit(&c->policy, memory_order_acquire);
    uint64_t want_seq = atomic_load_explicit(&c->next_seq, memory_order_acquire);
    uint32_t max_retries = broker->slot_count * 4u;
    if (max_retries < 16u) max_retries = 16u;

    for (uint32_t retry = 0u; retry < max_retries; ++retry) {
        uint32_t best = UINT32_MAX;
        uint64_t best_seq = (policy == FX_FRAME_POLICY_LATEST) ? 0u : UINT64_MAX;
        uint64_t best_w = 0u;

        for (uint32_t i = 0u; i < broker->slot_count; ++i) {
            uint64_t w = atomic_load_explicit(&broker->slots[i].state_word, memory_order_acquire);
            if (word_state(w) != SLOT_PUBLISHED)
                continue;
            uint64_t seq = atomic_load_explicit(&broker->slots[i].slot_seq, memory_order_acquire);
            /* Confirm slot did not recycle around slot_seq load. */
            if (word_gen(atomic_load_explicit(&broker->slots[i].state_word, memory_order_seq_cst)) != word_gen(w))
                continue;
            if (seq < want_seq)
                continue;
            if (policy == FX_FRAME_POLICY_LATEST) {
                if (best == UINT32_MAX || seq > best_seq) {
                    best = i;
                    best_seq = seq;
                    best_w = w;
                }
            } else {
                if (best == UINT32_MAX || seq < best_seq) {
                    best = i;
                    best_seq = seq;
                    best_w = w;
                }
            }
        }
        if (best == UINT32_MAX)
            return FX_EMPTY;

        uint32_t refs = word_refs(best_w);
        if (refs >= (uint32_t)REF_MASK)
            return FX_BUDGET;
        uint64_t leased = pack_word(word_gen(best_w), SLOT_PUBLISHED, refs + 1u);
        /* Dekker seq_cst pair with fx_frame_broker_close()/quiesced() (P0-12). */
        if (!atomic_compare_exchange_strong_explicit(&broker->slots[best].state_word, &best_w, leased,
                                                     memory_order_seq_cst, memory_order_acquire))
            continue;

        if (atomic_load_explicit(&broker->closed, memory_order_seq_cst)) {
            release_slot_ref(&broker->slots[best], word_gen(leased));
            return FX_STATE;
        }

        FxFrameDescriptor snap = broker->slots[best].desc;
        if (snap.sequence != best_seq) {
            release_slot_ref(&broker->slots[best], word_gen(leased));
            continue;
        }
        if (best_seq > want_seq)
            atomic_fetch_add_explicit(&c->dropped, best_seq - want_seq, memory_order_relaxed);
        atomic_store_explicit(&c->next_seq, best_seq == UINT64_MAX ? UINT64_MAX : best_seq + 1u, memory_order_release);
        atomic_fetch_add_explicit(&c->acquired, 1u, memory_order_relaxed);
        memset(lease_out, 0, sizeof(*lease_out));
        lease_out->slot = best;
        lease_out->consumer_id = consumer_id;
        lease_out->generation = word_gen(leased);
        lease_out->epoch = broker->epoch;
        lease_out->desc = snap;
        return FX_OK;
    }
    return FX_BUSY;
}

FxResult fx_frame_broker_release(FxFrameBroker *broker, FxFrameLease *lease) {
    if (!valid_broker(broker) || !lease)
        return FX_ARGUMENT;
    if (lease->epoch != broker->epoch || lease->slot >= broker->slot_count || !lease->generation)
        return FX_STALE;
    FxFrameSlot *s = &broker->slots[lease->slot];
    uint64_t w = atomic_load_explicit(&s->state_word, memory_order_acquire);
    for (;;) {
        if (word_gen(w) != lease->generation || word_refs(w) == 0u)
            return FX_STALE;
        uint64_t next = pack_word(word_gen(w), word_state(w), word_refs(w) - 1u);
        if (atomic_compare_exchange_weak_explicit(&s->state_word, &w, next,
                                                  memory_order_seq_cst, memory_order_acquire)) {
            lease->generation = 0u;
            return FX_OK;
        }
    }
}

void fx_frame_broker_close(FxFrameBroker *broker) {
    if (!valid_broker(broker))
        return;
    atomic_store_explicit(&broker->closed, 1u, memory_order_seq_cst);
}

int fx_frame_broker_quiesced(const FxFrameBroker *broker) {
    /* Fail closed on NULL or corrupt broker headers (P0-12). */
    if (!valid_broker(broker))
        return 0;
    if (!atomic_load_explicit(&broker->closed, memory_order_seq_cst))
        return 0;
    if (atomic_load_explicit(&broker->producer_busy, memory_order_seq_cst))
        return 0;
    for (uint32_t i = 0u; i < broker->slot_count; ++i) {
        uint64_t w = atomic_load_explicit(&broker->slots[i].state_word, memory_order_seq_cst);
        if (word_state(w) == SLOT_WRITING || word_refs(w) != 0u)
            return 0;
    }
    return 1;
}
