#ifndef FENESTRA_NOR_H
#define FENESTRA_NOR_H
#include "fenestra_overlay_ranges.h"
#include "fenestra_overlay.h"
#include <stdatomic.h>

/* A Port supplies a stable read window and its access operation. There is no
 * controller initialization, command, erase, program or mapping operation in
 * this interface. Offsets refer to the source, not to CPU virtual addresses. */
typedef struct {
    uint64_t mapped,physical,offset,bytes;
} FxNorGeometry;
typedef struct {
    void *context;
    /* Synchronous, aligned 32-bit reads. OK completes all words. The Port
     * checks the live mapping and serializes with controller mode changes. */
    FxResult (*words)(void *,uint64_t mapped,uint64_t physical,uint32_t *,uint32_t count);
} FxNorAccess;
typedef struct {FxNorGeometry geometry;FxNorAccess access;} FxNorWindow;
FxResult fx_nor_window_read(void *,uint64_t offset,void *,uint32_t bytes,uint32_t *actual);

/* The original request mutex stays held until its worker finishes restoring
 * the read mapping. Poll it once; never sleep with a Core owner lock held.
 * A failed unlock is uncertain ownership, not a retriable read. */
typedef struct {
    const volatile int32_t *mutex;
    int32_t (*try_lock)(int32_t),(*unlock)(int32_t);
    FxNorAccess access;
} FxNorGuard;
FxResult fx_nor_guarded_words(void *,uint64_t,uint64_t,uint32_t *,uint32_t);

/* Immutable snapshot of any number of independently owned range recipes.
 * Caller supplies descriptor storage; there is no global module/slot limit.
 * Owners retain recipe bytes, original backing, view and fragment storage for
 * every reader of this snapshot. Build a new snapshot for a changed selection;
 * an open consumer keeps its old snapshot until its own completion. */
typedef struct {
    uint64_t offset;
    uint32_t bytes,recipe_bytes;
    const uint8_t *data,*recipe;
} FxNorFragment;
typedef struct {
    FxOverlayRangeIO original;
    uint64_t offset,bytes;
    const FxNorFragment *fragments;
    uint32_t count;
} FxNorView;
FxResult fx_nor_view_init(FxNorView *,FxOverlayRangeIO,uint64_t offset,uint64_t bytes,
    const uint8_t application[32],const FxOverlayRangeView *const *,uint32_t count,
    FxNorFragment *,uint32_t capacity,uint32_t *required);
/* Read all requested bytes or report a completed prefix on provider failure.
 * Reads outside the source fail before touching the destination. */
FxResult fx_nor_view_read(const FxNorView *,uint64_t offset,void *,uint32_t bytes,uint32_t *actual);
/* For an existing synchronous reader: call after it has copied original data
 * into an owned RAM buffer. Only replacement fragments in [offset,offset+n)
 * are copied. Never pass the original NOR mapping as the destination. */
FxResult fx_nor_view_apply(const FxNorView *,uint64_t offset,void *,uint32_t bytes);

/* Consumer-facing publication. A store has one source and any number of
 * caller-owned snapshots/leases, without a compiled module or reader limit.
 * Initialize an unpublished store once; other objects start zeroed, with
 * snapshot.view set. Do not copy, move or reinitialize attached objects.
 * Views, fragments, recipes and their backing providers remain owned until
 * collect succeeds. A copied lease is invalid, not another reader reference.
 * Calls sharing one lease must be serialized by its consumer. */
typedef struct FxNorStore FxNorStore;
typedef struct FxNorSnapshot FxNorSnapshot;
struct FxNorSnapshot {
    const FxNorView *view;
    _Atomic(FxNorStore *) store;
    FxNorSnapshot *previous,*next;
    uint32_t readers;
};
struct FxNorStore {
    _Atomic uint32_t gate;
    FxOverlayRangeIO original;
    uint64_t offset,bytes,revision;
    FxNorSnapshot *current,*snapshots;
};
typedef struct FxNorReadLease FxNorReadLease;
struct FxNorReadLease {
    FxNorReadLease *self;
    FxNorStore *store;
    FxNorSnapshot *snapshot;
};
FxResult fx_nor_store_init(FxNorStore *,FxOverlayRangeIO,uint64_t offset,uint64_t bytes);
/* NULL restores original resolution for future opens. Existing leases retain
 * their snapshot. expected_revision prevents lost changes by other publishers.
 * BUSY performs no state change; callers retry from a worker, never spin. */
FxResult fx_nor_store_publish(FxNorStore *,uint64_t expected_revision,FxNorSnapshot *,uint64_t *revision);
/* EMPTY alone permits the original path. BUSY is not absence of an overlay. */
FxResult fx_nor_store_open(FxNorStore *,FxNorReadLease *);
FxResult fx_nor_lease_read(const FxNorReadLease *,uint64_t,void *,uint32_t,uint32_t *);
FxResult fx_nor_lease_apply(const FxNorReadLease *,uint64_t,void *,uint32_t);
/* Keep the lease through native async/DMA completion. A busy close retains it. */
FxResult fx_nor_store_close(FxNorReadLease *);
/* Only an unpublished snapshot with no consumers can return to its owner.
 * No allocation is freed by the store; successful collection permits cleanup. */
FxResult fx_nor_store_collect(FxNorStore *,FxNorSnapshot *);

/* Native pointer consumers can materialize just the range they need. The
 * provided allocator owns RAM and alignment; no flash or MMU writer is used.
 * One borrowed image represents one native lifetime. finish is called only
 * after that consumer (including its asynchronous readers) has completed. */
enum {FX_NOR_IMAGE_EMPTY,FX_NOR_IMAGE_COPYING,FX_NOR_IMAGE_READY,
      FX_NOR_IMAGE_BORROWED,FX_NOR_IMAGE_FAILED,FX_NOR_IMAGE_CLOSING,FX_NOR_IMAGE_UNCERTAIN};
typedef struct {
    FxNorReadLease lease;
    FxOverlayMemory memory;
    FxOverlayAllocation allocation;
    uint64_t offset;
    uint32_t bytes,copied,phase;
    FxResult failure;
} FxNorImage;
FxResult fx_nor_image_begin(FxNorImage *,FxNorStore *,uint64_t offset,uint32_t bytes,FxOverlayMemory);
FxResult fx_nor_image_step(FxNorImage *,uint32_t budget);
FxResult fx_nor_image_borrow(FxNorImage *,const uint8_t **,uint32_t *);
/* cancel cannot release a borrowed image. finish acknowledges actual native
 * completion, then releases RAM and its snapshot. BUSY retains pending close;
 * a failed allocator release is uncertain and is never repeated automatically. */
FxResult fx_nor_image_cancel(FxNorImage *);
FxResult fx_nor_image_finish(FxNorImage *);
#endif
