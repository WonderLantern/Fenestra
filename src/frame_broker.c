#include "fenestra_frame_broker.h"
#include "fenestra_memory.h"

enum {
    SLOT_FREE = 0u,
    SLOT_WRITING = 1u,
    SLOT_PUBLISHED = 2u,
    SLOT_EVICTING = 3u
};

enum {
    CONSUMER_FREE = 0u,
    CONSUMER_CLAIMING = 1u,
    CONSUMER_READY = 2u,
    CONSUMER_UNSUBSCRIBING = 3u
};

#define GEN_STATE_MAX_GEN ((UINT64_C(1) << 62u) - UINT64_C(1))

static inline uint64_t pack_gen_state(uint64_t gen, uint32_t st) {
    return (gen << 2u) | ((uint64_t)(st & 3u));
}

static inline uint64_t gs_gen(uint64_t gs) { return gs >> 2u; }
static inline uint32_t gs_state(uint64_t gs) { return (uint32_t)(gs & 3u); }

static inline uint64_t pack_reg(uint64_t gen, uint32_t st) {
    return (gen << 2u) | ((uint64_t)(st & 3u));
}

static inline uint64_t reg_gen(uint64_t rs) { return rs >> 2u; }
static inline uint32_t reg_state_bits(uint64_t rs) { return (uint32_t)(rs & 3u); }

static int valid_broker(const FxFrameBroker *b) {
    return b && b->abi == FX_FRAME_BROKER_ABI &&
           b->bytes == (uint32_t)sizeof(*b) &&
           b->slot_count >= 1u && b->slot_count <= FX_FRAME_BROKER_MAX_SLOTS &&
           b->epoch != 0u;
}

static inline void op_enter(FxFrameBroker *b) {
    atomic_fetch_add_explicit(&b->active_ops, 1u, memory_order_seq_cst);
}

static inline void op_leave(FxFrameBroker *b) {
    atomic_fetch_sub_explicit(&b->active_ops, 1u, memory_order_seq_cst);
}

static uint64_t alloc_lease_token(FxFrameBroker *broker) {
    uint64_t cur = atomic_load_explicit(&broker->next_lease_token, memory_order_relaxed);
    for (;;) {
        if (cur >= UINT64_MAX - 1u)
            return 0u;
        uint64_t next = cur + 1u;
        if (atomic_compare_exchange_weak_explicit(&broker->next_lease_token, &cur, next,
                                                  memory_order_relaxed, memory_order_relaxed))
            return next;
    }
}

static int slot_has_lease_relaxed(const FxFrameSlot *slot) {
    for (uint32_t j = 0u; j < FX_FRAME_BROKER_MAX_LEASES; ++j) {
        if (atomic_load_explicit(&slot->leases[j], memory_order_relaxed) != 0u)
            return 1;
    }
    return 0;
}

static void unpin_slot_lease(FxFrameSlot *slot, uint32_t lease_slot, uint64_t tok) {
    uint64_t expected = tok;
    (void)atomic_compare_exchange_strong_explicit(&slot->leases[lease_slot], &expected, 0u,
                                                  memory_order_seq_cst, memory_order_relaxed);
}

static int slot_evict_try(FxFrameSlot *slot, uint64_t gs, uint64_t *new_gen_out) {
    uint64_t gen = gs_gen(gs);
    if (gen >= GEN_STATE_MAX_GEN)
        return 0;
    uint64_t evicting = pack_gen_state(gen, SLOT_EVICTING);
    /* (P1) Dekker seq_cst publish-eviction barrier paired with acquire (A1)/(A2). */
    if (!atomic_compare_exchange_strong_explicit(&slot->gen_state, &gs, evicting,
                                                 memory_order_seq_cst, memory_order_acquire))
        return 0;
    /* (P2) Verify every lease cell is zero in seq_cst total order. */
    for (uint32_t j = 0u; j < FX_FRAME_BROKER_MAX_LEASES; ++j) {
        if (atomic_load_explicit(&slot->leases[j], memory_order_seq_cst) != 0u) {
            /* Abort eviction preserving Dekker seq_cst total order across retries. */
            atomic_store_explicit(&slot->gen_state, pack_gen_state(gen, SLOT_PUBLISHED),
                                  memory_order_seq_cst);
            return 0;
        }
    }
    /* (P3) Exclusive ownership established: advance 62-bit generation into WRITING. */
    uint64_t next_gen = gen + 1u;
    atomic_store_explicit(&slot->gen_state, pack_gen_state(next_gen, SLOT_WRITING),
                          memory_order_seq_cst);
    *new_gen_out = next_gen;
    return 1;
}

static uint32_t claim_publish_slot(FxFrameBroker *broker, uint64_t *new_gen_out, int *gen_exhausted_out) {
    *gen_exhausted_out = 0;
    /* Pass 1: claim an unused FREE slot. */
    for (uint32_t i = 0u; i < broker->slot_count; ++i) {
        uint64_t gs = atomic_load_explicit(&broker->slots[i].gen_state, memory_order_acquire);
        if (gs_state(gs) != SLOT_FREE)
            continue;
        uint64_t gen = gs_gen(gs);
        if (gen >= GEN_STATE_MAX_GEN) {
            *gen_exhausted_out = 1;
            continue;
        }
        uint64_t next_gen = gen + 1u;
        uint64_t writing = pack_gen_state(next_gen, SLOT_WRITING);
        if (atomic_compare_exchange_strong_explicit(&broker->slots[i].gen_state, &gs, writing,
                                                     memory_order_seq_cst, memory_order_acquire)) {
            *new_gen_out = next_gen;
            return i;
        }
    }

    /* Pass 2: evict the oldest PUBLISHED slot holding zero active leases. */
    uint64_t tried_mask = 0u;
    for (uint32_t attempt = 0u; attempt < broker->slot_count; ++attempt) {
        uint32_t best = UINT32_MAX;
        uint64_t best_seq = UINT64_MAX;
        uint64_t best_gs = 0u;
        for (uint32_t i = 0u; i < broker->slot_count; ++i) {
            if (tried_mask & (UINT64_C(1) << i))
                continue;
            uint64_t gs = atomic_load_explicit(&broker->slots[i].gen_state, memory_order_acquire);
            if (gs_state(gs) != SLOT_PUBLISHED)
                continue;
            if (gs_gen(gs) >= GEN_STATE_MAX_GEN) {
                *gen_exhausted_out = 1;
                tried_mask |= (UINT64_C(1) << i);
                continue;
            }
            if (slot_has_lease_relaxed(&broker->slots[i]))
                continue;
            uint64_t seq = atomic_load_explicit(&broker->slots[i].slot_seq, memory_order_acquire);
            if (best == UINT32_MAX || seq < best_seq) {
                best_seq = seq;
                best = i;
                best_gs = gs;
            }
        }
        if (best == UINT32_MAX)
            break;
        tried_mask |= (UINT64_C(1) << best);
        if (slot_evict_try(&broker->slots[best], best_gs, new_gen_out))
            return best;
    }
    return UINT32_MAX;
}

static uint32_t select_acquire_slot(FxFrameBroker *broker, uint32_t policy, uint64_t want_seq,
                                    uint64_t *best_seq_out, uint64_t *best_gs_out,
                                    int *saw_evicting_out) {
    uint32_t best = UINT32_MAX;
    uint64_t best_seq = (policy == FX_FRAME_POLICY_LATEST) ? 0u : UINT64_MAX;
    uint64_t best_gs = 0u;
    int saw_evicting = 0;

    for (uint32_t i = 0u; i < broker->slot_count; ++i) {
        uint64_t gs = atomic_load_explicit(&broker->slots[i].gen_state, memory_order_acquire);
        uint32_t st = gs_state(gs);
        if (st == SLOT_EVICTING) {
            saw_evicting = 1;
            continue;
        }
        if (st != SLOT_PUBLISHED)
            continue;
        uint64_t seq = atomic_load_explicit(&broker->slots[i].slot_seq, memory_order_acquire);
        /* Confirm slot did not recycle around slot_seq load. */
        if (atomic_load_explicit(&broker->slots[i].gen_state, memory_order_seq_cst) != gs) {
            saw_evicting = 1;
            continue;
        }
        if (seq < want_seq)
            continue;
        if (policy == FX_FRAME_POLICY_LATEST) {
            if (best == UINT32_MAX || seq > best_seq) {
                best = i;
                best_seq = seq;
                best_gs = gs;
            }
        } else {
            if (best == UINT32_MAX || seq < best_seq) {
                best = i;
                best_seq = seq;
                best_gs = gs;
            }
        }
    }
    *best_seq_out = best_seq;
    *best_gs_out = best_gs;
    *saw_evicting_out = saw_evicting;
    return best;
}

/* Pin unique 64-bit token into a free slot->leases[] cell using Dekker seq_cst
 * ordering paired with slot_evict_try(). Returns:
 *   FX_OK     - lease pinned at *lease_slot_out while slot remained in best_gs
 *   FX_EMPTY  - slot gen_state moved during pin (rolled back; caller retries)
 *   FX_BUDGET - all 32 lease cells simultaneously occupied on this slot */
static FxResult pin_slot_lease(FxFrameSlot *slot, uint64_t best_gs, uint64_t tok, uint32_t *lease_slot_out) {
    uint32_t claimed = UINT32_MAX;
    for (uint32_t j = 0u; j < FX_FRAME_BROKER_MAX_LEASES; ++j) {
        uint64_t cur = atomic_load_explicit(&slot->leases[j], memory_order_relaxed);
        if (cur != 0u)
            continue;
        /* (A1) Publish lease token in seq_cst total order. */
        if (atomic_compare_exchange_strong_explicit(&slot->leases[j], &cur, tok,
                                                    memory_order_seq_cst, memory_order_relaxed)) {
            claimed = j;
            break;
        }
    }
    /* (A2) Confirm gen_state stayed at (gen, SLOT_PUBLISHED) in seq_cst total order. */
    uint64_t gs2 = atomic_load_explicit(&slot->gen_state, memory_order_seq_cst);
    if (claimed == UINT32_MAX)
        return (gs2 != best_gs) ? FX_EMPTY : FX_BUDGET;
    if (gs2 != best_gs) {
        unpin_slot_lease(slot, claimed, tok);
        return FX_EMPTY;
    }
    *lease_slot_out = claimed;
    return FX_OK;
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
    atomic_init(&broker->active_ops, 0u);
    atomic_init(&broker->sequence, 0u);
    atomic_init(&broker->published, 0u);
    atomic_init(&broker->dropped_publish, 0u);
    atomic_init(&broker->next_lease_token, 0u);
    for (uint32_t i = 0u; i < FX_FRAME_BROKER_MAX_SLOTS; ++i) {
        atomic_init(&broker->slots[i].gen_state, pack_gen_state(1u, SLOT_FREE));
        atomic_init(&broker->slots[i].slot_seq, 0u);
        for (uint32_t j = 0u; j < FX_FRAME_BROKER_MAX_LEASES; ++j)
            atomic_init(&broker->slots[i].leases[j], 0u);
    }
    for (uint32_t i = 0u; i < FX_FRAME_BROKER_CONSUMERS; ++i) {
        atomic_init(&broker->consumers[i].reg_state, pack_reg(0u, CONSUMER_FREE));
        atomic_init(&broker->consumers[i].policy, 0u);
        atomic_init(&broker->consumers[i].acquire_busy, 0u);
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
    op_enter(broker);
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst)) {
        op_leave(broker);
        return FX_STATE;
    }
    FxFrameConsumer *c = &broker->consumers[consumer_id];
    uint64_t rs = atomic_load_explicit(&c->reg_state, memory_order_acquire);
    if (reg_state_bits(rs) != CONSUMER_FREE) {
        op_leave(broker);
        return FX_BUSY;
    }
    uint64_t next_gen = reg_gen(rs) + 1u;
    if (!next_gen) next_gen = 1u;
    uint64_t claiming = pack_reg(next_gen, CONSUMER_CLAIMING);
    /* Four-state claim (FREE -> CLAIMING -> READY -> UNSUBSCRIBING -> FREE) with
     * monotonic reg_gen prevents acquire() from observing uninitialized state and
     * prevents unsubscribe() from clobbering a subsequent subscribe(). */
    if (!atomic_compare_exchange_strong_explicit(&c->reg_state, &rs, claiming,
                                                 memory_order_seq_cst, memory_order_acquire)) {
        op_leave(broker);
        return FX_BUSY;
    }
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst)) {
        atomic_store_explicit(&c->reg_state, pack_reg(next_gen, CONSUMER_FREE), memory_order_seq_cst);
        op_leave(broker);
        return FX_STATE;
    }
    /* Defense-in-depth: confirm zero in-flight acquire() remains on this consumer slot. */
    if (atomic_load_explicit(&c->acquire_busy, memory_order_seq_cst) != 0u) {
        atomic_store_explicit(&c->reg_state, pack_reg(next_gen, CONSUMER_FREE), memory_order_seq_cst);
        op_leave(broker);
        return FX_BUSY;
    }
    uint64_t cur_seq = atomic_load_explicit(&broker->sequence, memory_order_acquire);
    atomic_store_explicit(&c->policy, policy, memory_order_relaxed);
    /* Start from latest currently available frame (or 1 before first publish). */
    atomic_store_explicit(&c->next_seq, cur_seq ? cur_seq : 1u, memory_order_relaxed);
    atomic_store_explicit(&c->acquired, 0u, memory_order_relaxed);
    atomic_store_explicit(&c->dropped, 0u, memory_order_relaxed);
    atomic_store_explicit(&c->reg_state, pack_reg(next_gen, CONSUMER_READY), memory_order_seq_cst);
    op_leave(broker);
    return FX_OK;
}

FxResult fx_frame_broker_unsubscribe(FxFrameBroker *broker, uint32_t consumer_id) {
    if (!valid_broker(broker) || consumer_id >= FX_FRAME_BROKER_CONSUMERS)
        return FX_ARGUMENT;
    op_enter(broker);
    FxFrameConsumer *c = &broker->consumers[consumer_id];
    uint64_t rs = atomic_load_explicit(&c->reg_state, memory_order_acquire);
    if (reg_state_bits(rs) != CONSUMER_READY) {
        op_leave(broker);
        return FX_STATE;
    }
    uint64_t gen = reg_gen(rs);
    uint64_t unsub = pack_reg(gen, CONSUMER_UNSUBSCRIBING);
    /* (U1) Fence READY -> UNSUBSCRIBING in seq_cst order before checking acquire_busy. */
    if (!atomic_compare_exchange_strong_explicit(&c->reg_state, &rs, unsub,
                                                 memory_order_seq_cst, memory_order_acquire)) {
        op_leave(broker);
        return FX_STATE;
    }
    /* (U2) Dekker seq_cst check paired with acquire()'s acquire_busy CAS -> reg_state load. */
    if (atomic_load_explicit(&c->acquire_busy, memory_order_seq_cst) != 0u) {
        atomic_store_explicit(&c->reg_state, pack_reg(gen, CONSUMER_READY), memory_order_seq_cst);
        op_leave(broker);
        return FX_BUSY;
    }
    /* Clear consumer state BEFORE publishing CONSUMER_FREE so a concurrent
     * subscribe() cannot race with our cleanup write (FB-04). */
    atomic_store_explicit(&c->policy, 0u, memory_order_relaxed);
    atomic_store_explicit(&c->reg_state, pack_reg(gen, CONSUMER_FREE), memory_order_seq_cst);
    op_leave(broker);
    return FX_OK;
}

FxResult fx_frame_broker_publish(FxFrameBroker *broker, const FxFrameDescriptor *desc, uint64_t *sequence_out) {
    if (!valid_broker(broker) || !desc || !desc->address || !desc->bytes)
        return FX_ARGUMENT;
    op_enter(broker);
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst)) {
        op_leave(broker);
        return FX_STATE;
    }
    uint32_t expected = 0u;
    if (!atomic_compare_exchange_strong_explicit(&broker->producer_busy, &expected, 1u,
                                                 memory_order_seq_cst, memory_order_acquire)) {
        op_leave(broker);
        return FX_BUSY;
    }
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst)) {
        atomic_store_explicit(&broker->producer_busy, 0u, memory_order_release);
        op_leave(broker);
        return FX_STATE;
    }
    /* Reserve UINT64_MAX as the terminal consumer cursor sentinel (FB-06). */
    if (atomic_load_explicit(&broker->sequence, memory_order_relaxed) >= UINT64_MAX - 1u) {
        atomic_store_explicit(&broker->producer_busy, 0u, memory_order_release);
        op_leave(broker);
        return FX_BUDGET;
    }

    uint64_t gen = 0u;
    int gen_exhausted = 0;
    uint32_t chosen = claim_publish_slot(broker, &gen, &gen_exhausted);
    if (chosen == UINT32_MAX) {
        atomic_fetch_add_explicit(&broker->dropped_publish, 1u, memory_order_relaxed);
        atomic_store_explicit(&broker->producer_busy, 0u, memory_order_release);
        op_leave(broker);
        return gen_exhausted ? FX_BUDGET : FX_BUSY;
    }

    uint64_t seq = atomic_fetch_add_explicit(&broker->sequence, 1u, memory_order_relaxed) + 1u;
    FxFrameDescriptor stored = *desc;
    stored.sequence = seq;
    broker->slots[chosen].desc = stored;
    atomic_store_explicit(&broker->slots[chosen].slot_seq, seq, memory_order_release);
    atomic_store_explicit(&broker->slots[chosen].gen_state, pack_gen_state(gen, SLOT_PUBLISHED),
                          memory_order_seq_cst);
    atomic_fetch_add_explicit(&broker->published, 1u, memory_order_relaxed);
    atomic_store_explicit(&broker->producer_busy, 0u, memory_order_release);
    if (sequence_out)
        *sequence_out = seq;
    op_leave(broker);
    return FX_OK;
}

FxResult fx_frame_broker_acquire(FxFrameBroker *broker, uint32_t consumer_id, FxFrameLease *lease_out) {
    if (!valid_broker(broker) || consumer_id >= FX_FRAME_BROKER_CONSUMERS || !lease_out)
        return FX_ARGUMENT;
    op_enter(broker);
    if (atomic_load_explicit(&broker->closed, memory_order_seq_cst)) {
        op_leave(broker);
        return FX_STATE;
    }
    FxFrameConsumer *c = &broker->consumers[consumer_id];
    /* Non-blocking per-consumer serialization (R260-261): eliminates duplicate
     * leases and dropped overcounts without spinlocks or priority inversion. */
    uint32_t expected_busy = 0u;
    if (!atomic_compare_exchange_strong_explicit(&c->acquire_busy, &expected_busy, 1u,
                                                 memory_order_seq_cst, memory_order_acquire)) {
        op_leave(broker);
        return FX_BUSY;
    }
    uint64_t rs = atomic_load_explicit(&c->reg_state, memory_order_seq_cst);
    if (reg_state_bits(rs) != CONSUMER_READY) {
        atomic_store_explicit(&c->acquire_busy, 0u, memory_order_seq_cst);
        op_leave(broker);
        return FX_STATE;
    }
    uint32_t policy = atomic_load_explicit(&c->policy, memory_order_acquire);
    uint64_t want_seq = atomic_load_explicit(&c->next_seq, memory_order_acquire);
    if (want_seq == UINT64_MAX) {
        atomic_store_explicit(&c->acquire_busy, 0u, memory_order_seq_cst);
        op_leave(broker);
        return FX_EMPTY;
    }
    uint32_t max_retries = broker->slot_count * 4u;
    if (max_retries < 16u) max_retries = 16u;

    FxResult rc = FX_BUSY;
    for (uint32_t retry = 0u; retry < max_retries; ++retry) {
        uint64_t best_seq = 0u;
        uint64_t best_gs = 0u;
        int saw_evicting = 0;
        uint32_t best = select_acquire_slot(broker, policy, want_seq, &best_seq, &best_gs, &saw_evicting);
        if (best == UINT32_MAX) {
            if (saw_evicting)
                continue;
            rc = FX_EMPTY;
            break;
        }

        uint64_t tok = alloc_lease_token(broker);
        if (!tok) {
            rc = FX_BUDGET;
            break;
        }

        FxFrameSlot *slot = &broker->slots[best];
        uint32_t lease_slot = UINT32_MAX;
        FxResult pin_rc = pin_slot_lease(slot, best_gs, tok, &lease_slot);
        if (pin_rc == FX_EMPTY)
            continue;
        if (pin_rc != FX_OK) {
            rc = pin_rc;
            break;
        }

        if (atomic_load_explicit(&broker->closed, memory_order_seq_cst) ||
            atomic_load_explicit(&c->reg_state, memory_order_seq_cst) != rs) {
            unpin_slot_lease(slot, lease_slot, tok);
            rc = FX_STATE;
            break;
        }

        FxFrameDescriptor snap = slot->desc;
        if (snap.sequence != best_seq) {
            unpin_slot_lease(slot, lease_slot, tok);
            continue;
        }
        if (best_seq > want_seq)
            atomic_fetch_add_explicit(&c->dropped, best_seq - want_seq, memory_order_relaxed);
        /* Exclusively owned while acquire_busy == 1 (best_seq <= UINT64_MAX - 1). */
        atomic_store_explicit(&c->next_seq, best_seq + 1u, memory_order_release);
        atomic_fetch_add_explicit(&c->acquired, 1u, memory_order_relaxed);
        memset(lease_out, 0, sizeof(*lease_out));
        lease_out->slot = best;
        lease_out->lease_slot = lease_slot;
        lease_out->consumer_id = consumer_id;
        lease_out->generation = gs_gen(best_gs);
        lease_out->lease_token = tok;
        lease_out->epoch = broker->epoch;
        lease_out->desc = snap;
        rc = FX_OK;
        break;
    }
    atomic_store_explicit(&c->acquire_busy, 0u, memory_order_seq_cst);
    op_leave(broker);
    return rc;
}

FxResult fx_frame_broker_release(FxFrameBroker *broker, FxFrameLease *lease) {
    if (!valid_broker(broker) || !lease)
        return FX_ARGUMENT;
    op_enter(broker);
    if (lease->epoch != broker->epoch ||
        lease->slot >= broker->slot_count ||
        lease->lease_slot >= FX_FRAME_BROKER_MAX_LEASES ||
        !lease->generation ||
        !lease->lease_token) {
        op_leave(broker);
        return FX_STALE;
    }
    FxFrameSlot *s = &broker->slots[lease->slot];
    uint64_t gs = atomic_load_explicit(&s->gen_state, memory_order_acquire);
    if (gs_gen(gs) != lease->generation) {
        op_leave(broker);
        return FX_STALE;
    }
    uint64_t expected = lease->lease_token;
    if (!atomic_compare_exchange_strong_explicit(&s->leases[lease->lease_slot], &expected, 0u,
                                                 memory_order_seq_cst, memory_order_acquire)) {
        op_leave(broker);
        return FX_STALE;
    }
    lease->generation = 0u;
    lease->lease_token = 0u;
    op_leave(broker);
    return FX_OK;
}

void fx_frame_broker_close(FxFrameBroker *broker) {
    if (!valid_broker(broker))
        return;
    atomic_store_explicit(&broker->closed, 1u, memory_order_seq_cst);
}

int fx_frame_broker_quiesced(const FxFrameBroker *broker) {
    /* Fail closed on NULL or corrupt broker headers (P0-12 / FB-02). */
    if (!valid_broker(broker))
        return 0;
    if (!atomic_load_explicit(&broker->closed, memory_order_seq_cst))
        return 0;
    if (atomic_load_explicit(&broker->active_ops, memory_order_seq_cst) != 0u)
        return 0;
    if (atomic_load_explicit(&broker->producer_busy, memory_order_seq_cst))
        return 0;
    for (uint32_t i = 0u; i < FX_FRAME_BROKER_CONSUMERS; ++i) {
        if (atomic_load_explicit(&broker->consumers[i].acquire_busy, memory_order_seq_cst) != 0u)
            return 0;
    }
    for (uint32_t i = 0u; i < broker->slot_count; ++i) {
        uint64_t gs = atomic_load_explicit(&broker->slots[i].gen_state, memory_order_seq_cst);
        uint32_t st = gs_state(gs);
        if (st == SLOT_WRITING || st == SLOT_EVICTING)
            return 0;
        for (uint32_t j = 0u; j < FX_FRAME_BROKER_MAX_LEASES; ++j) {
            if (atomic_load_explicit(&broker->slots[i].leases[j], memory_order_seq_cst) != 0u)
                return 0;
        }
    }
    return 1;
}
