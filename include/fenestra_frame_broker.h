#ifndef FENESTRA_FRAME_BROKER_H
#define FENESTRA_FRAME_BROKER_H
#include "fenestra.h"
#include <stdatomic.h>
#include <stdint.h>

/* Zero-copy multi-consumer frame broker / reference-counted buffer lease
 * library (ROAD-02, Wave 7D v2). Sits alongside FxStream (SPSC) as an optional
 * module-side library in ordinary shared WB RAM without modifying SPSC or Core.
 *
 * Ownership contract:
 *  - Producer completes DMA and cache maintenance BEFORE publish().
 *  - Broker never reuses a slot with any active lease; if all slots are leased,
 *    publish() increments dropped_publish and returns FX_BUSY.
 *  - Consumers hold explicit one-shot leases identified by a globally unique
 *    64-bit monotonic lease_token within (epoch, slot, 62-bit generation) via
 *    acquire() and must call release(). Sequential acquire/release reuse on an
 *    idle slot is unlimited; up to FX_FRAME_BROKER_MAX_LEASES (32) simultaneous
 *    active leases per slot are supported.
 *  - Duplicate release of a copied/stale lease fails with FX_STALE and cannot
 *    consume another consumer's active lease on the same slot.
 *  - Per-consumer acquire() is serialized via non-blocking acquire_busy CAS
 *    (returning FX_BUSY on concurrent same-consumer_id contention, zero spinlock).
 *  - Underlying frame backing memory remains owned/pinned until close() AND
 *    fx_frame_broker_quiesced() == 1 (all active leases == 0, no active
 *    publish/eviction, and zero in-flight broker API calls).
 *  - To destroy or reinitialize FxFrameBroker storage itself, the owner must
 *    first stop dispatching new API callers to the pointer, call close(), and
 *    wait until fx_frame_broker_quiesced() == 1.
 *  - Sequence UINT64_MAX is reserved as the terminal consumer cursor sentinel
 *    (valid published sequences are 1 .. UINT64_MAX - 1). */
#define FX_FRAME_BROKER_ABI        2u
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

/* Slot states packed into gen_state[1:0]:
 *   0 = SLOT_FREE, 1 = SLOT_WRITING, 2 = SLOT_PUBLISHED, 3 = SLOT_EVICTING
 * gen_state[63:2] = 62-bit strictly monotonic generation (1 .. 2^62 - 1). */
typedef struct {
    _Alignas(64) _Atomic uint64_t gen_state;
    _Atomic uint64_t slot_seq;
    FxFrameDescriptor desc;
    uint64_t reserved_pad[7];
    _Atomic uint64_t leases[FX_FRAME_BROKER_MAX_LEASES];
} FxFrameSlot;

typedef struct {
    _Alignas(64) _Atomic uint64_t reg_state; /* [63:2]=reg_gen, [1:0]=0 free/1 claiming/2 ready/3 unsubscribing */
    _Atomic uint32_t policy;
    _Atomic uint32_t acquire_busy;           /* Non-blocking exclusive per-consumer acquire claim (R260-261) */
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
    _Atomic uint64_t next_lease_token; /* Monotonic 64-bit globally unique lease token (1 .. UINT64_MAX-1) */
    FxFrameSlot slots[FX_FRAME_BROKER_MAX_SLOTS];
    FxFrameConsumer consumers[FX_FRAME_BROKER_CONSUMERS];
} FxFrameBroker;

typedef struct {
    uint32_t slot;
    uint32_t lease_slot;   /* Index 0..FX_FRAME_BROKER_MAX_LEASES-1 */
    uint32_t consumer_id;
    uint32_t reserved;
    uint64_t generation;   /* Full 62-bit slot generation (R360 eliminated) */
    uint64_t lease_token;  /* Globally unique 64-bit one-shot token (R15-06 lifted) */
    uint64_t epoch;
    FxFrameDescriptor desc;
} FxFrameLease;

_Static_assert(sizeof(FxFrameDescriptor) == 56u, "FxFrameDescriptor ABI");
_Static_assert(offsetof(FxFrameSlot, leases) == 128u, "FxFrameSlot leases cache-line alignment");
_Static_assert(sizeof(FxFrameSlot) == 384u, "FxFrameSlot cache-line isolation");
_Static_assert(sizeof(FxFrameConsumer) == 64u, "FxFrameConsumer cache-line isolation");
_Static_assert(sizeof(FxFrameLease) == 96u, "FxFrameLease v2 ABI");
_Static_assert(sizeof(FxFrameBroker) == 25728u, "FxFrameBroker v2 layout");

FxResult fx_frame_broker_init(FxFrameBroker *broker, uint32_t slot_count, uint64_t epoch);
FxResult fx_frame_broker_subscribe(FxFrameBroker *broker, uint32_t consumer_id, uint32_t policy);
FxResult fx_frame_broker_unsubscribe(FxFrameBroker *broker, uint32_t consumer_id);
FxResult fx_frame_broker_publish(FxFrameBroker *broker, const FxFrameDescriptor *desc, uint64_t *sequence_out);
FxResult fx_frame_broker_acquire(FxFrameBroker *broker, uint32_t consumer_id, FxFrameLease *lease_out);
FxResult fx_frame_broker_release(FxFrameBroker *broker, FxFrameLease *lease);
void fx_frame_broker_close(FxFrameBroker *broker);
int fx_frame_broker_quiesced(const FxFrameBroker *broker);

#endif
