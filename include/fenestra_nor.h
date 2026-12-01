#ifndef FENESTRA_NOR_H
#define FENESTRA_NOR_H
#include "fenestra_overlay_ranges.h"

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
#endif
