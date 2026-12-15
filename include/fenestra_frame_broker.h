#ifndef FENESTRA_FRAME_BROKER_H
#define FENESTRA_FRAME_BROKER_H
#include "fenestra.h"
#include <stdatomic.h>
#include <stdint.h>

/* Zero-copy multi-consumer frame broker / reference-counted buffer lease
 * library (ROAD-02). Sits alongside FxStream (SPSC) as an optional module-side
 * library in ordinary shared WB RAM without modifying SPSC semantics or Core.
 *
 * Ownership contract:
 *  - Producer completes DMA and cache maintenance BEFORE publish().
 *  - Broker never reuses a slot with any active lease; if all slots are leased,
 *    publish() increments dropped_publish and returns FX_BUSY.
 *  - Consumers hold explicit one-shot leases (identified by per-lease token
 *    within (epoch, slot, generation)) via acquire() and must call release().
 *    Duplicate release of a copied/stale lease fails with FX_STALE and cannot
 *    consume another consumer's active lease on the same slot.
 *  - Underlying frame backing memory remains owned/pinned until close() AND
 *    fx_frame_broker_quiesced() == 1 (all active leases == 0, no active
 *    publish, and zero in-flight broker API calls).
 *  - To destroy or reinitialize FxFrameBroker storage itself, the owner must
 *    first stop dispatching new API callers to the pointer, call close(), and
 *    wait until fx_frame_broker_quiesced() == 1.
 *  - Sequence UINT64_MAX is reserved as the terminal consumer cursor sentinel
 *    (valid published sequences are 1 .. UINT64_MAX - 1). */
#define FX_FRAME_BROKER_ABI        1u
#define FX_FRAME_BROKER_MAX_SLOTS  64u
#define FX_FRAME_BROKER_CONSUMERS  16u
#define FX_FRAME_BROKER_MAX_LEASES 32u

enum {
    FX_FRAME_POLICY_LATEST = 1u,  /* Live monitor / HUD / analyzer: jump to newest published frame */
    FX_FRAME_POLICY_ORDERED = 2u  /* Recorder / encoder: advance sequentially from oldest available */
};

typedef struct {
    uint64_t address;
    uint64_t timestamp;
    uint64_t sequence;
    uint64_t user_tag;
    uint32_t bytes;
    uint32_t width;
    uint32_t height;
    uint32_t stride;
    uint32_t format;
    uint32_t flags;
} FxFrameDescriptor;

typedef struct {
    _Alignas(64) _Atomic uint64_t state_word; /* [63:34]=gen (30b), [33:32]=state, [31:0]=active lease mask */
    _Atomic uint64_t slot_seq;                /* Atomic publication sequence matching desc.sequence */
    _Atomic uint64_t issued_word;             /* [63:32]=gen, [31:0]=monotonically issued lease bits in gen */
    FxFrameDescriptor desc;
} FxFrameSlot;

typedef struct {
    _Alignas(64) _Atomic uint64_t reg_state; /* [63:2]=reg_gen, [1:0]=0 free/1 claiming/2 ready/3 unsubscribing */
    _Atomic uint32_t policy;
    _Atomic uint32_t active_acquires;
    _Atomic uint64_t next_seq;
    _Atomic uint64_t acquired;
    _Atomic uint64_t dropped;
} FxFrameConsumer;

typedef struct {
    uint32_t abi;
    uint32_t bytes;
    uint32_t slot_count;
    uint32_t flags;
    uint64_t epoch;
    uint64_t reserved[5]; /* Explicit padding to 64 B cache-line boundary */
    _Alignas(64) _Atomic uint32_t producer_busy;
    _Atomic uint32_t closed;
    _Atomic uint32_t active_ops;
    uint32_t reserved_cl1;
    _Atomic uint64_t sequence;
    _Atomic uint64_t published;
    _Atomic uint64_t dropped_publish;
    FxFrameSlot slots[FX_FRAME_BROKER_MAX_SLOTS];
    FxFrameConsumer consumers[FX_FRAME_BROKER_CONSUMERS];
} FxFrameBroker;

typedef struct {
    uint32_t slot;
    uint32_t consumer_id;
    uint32_t generation;
    uint32_t lease_token; /* Unique one-shot bitmask within (epoch, slot, generation) */
    uint64_t epoch;
    FxFrameDescriptor desc;
} FxFrameLease;

_Static_assert(sizeof(FxFrameDescriptor) == 56u, "FxFrameDescriptor ABI");
_Static_assert(sizeof(FxFrameSlot) == 128u, "FxFrameSlot cache-line isolation");
_Static_assert(sizeof(FxFrameConsumer) == 64u, "FxFrameConsumer cache-line isolation");
_Static_assert(sizeof(FxFrameLease) == 80u, "FxFrameLease ABI");

FxResult fx_frame_broker_init(FxFrameBroker *broker, uint32_t slot_count, uint64_t epoch);
FxResult fx_frame_broker_subscribe(FxFrameBroker *broker, uint32_t consumer_id, uint32_t policy);
FxResult fx_frame_broker_unsubscribe(FxFrameBroker *broker, uint32_t consumer_id);
FxResult fx_frame_broker_publish(FxFrameBroker *broker, const FxFrameDescriptor *desc, uint64_t *sequence_out);
FxResult fx_frame_broker_acquire(FxFrameBroker *broker, uint32_t consumer_id, FxFrameLease *lease_out);
FxResult fx_frame_broker_release(FxFrameBroker *broker, FxFrameLease *lease);
void fx_frame_broker_close(FxFrameBroker *broker);
int fx_frame_broker_quiesced(const FxFrameBroker *broker);

#endif
