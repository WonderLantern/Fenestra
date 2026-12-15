#ifndef FENESTRA_OVERLAY_RANGES_H
#define FENESTRA_OVERLAY_RANGES_H
#include "fenestra_sha256.h"

#define FX_RANGE_HEADER_BYTES 16u
#define FX_RANGE_VERSION_BYTES 120u
#define FX_RANGE_SEGMENT_BYTES 16u
#define FX_RANGE_V2_HEADER_BYTES 24u
#define FX_RANGE_V2_VERSION_BYTES 136u
#define FX_RANGE_V2_SEGMENT_BYTES 24u
#define FX_RANGE_VERIFY_STEP 65536u

typedef struct {
    const uint8_t *data;
    uint32_t bytes;
    uint64_t offset;
    uint8_t application_sha256[32];
} FxOverlayRangeOriginal;

typedef struct {
    const uint8_t *data;
    uint64_t bytes;
    uint64_t offset;
    uint8_t application_sha256[32];
} FxOverlayRangeOriginal64;

/* Read the original resource at an absolute byte offset in its address space.
 * OK accepts 1..requested bytes. BUSY/errors accept zero bytes and are safe to
 * retry. The provider owns access width/alignment, mapping and serialization.
 * Its backing bytes must remain immutable while a view is in use. */
typedef struct {
    void *context;
    FxResult (*read)(void *,uint64_t offset,void *,uint32_t bytes,uint32_t *actual);
} FxOverlayRangeIO;

/* Borrowed immutable recipe and original region (FNR1 and 64-bit FNR2). Retain
 * their owners until every consumer has finished. A view stores no patched
 * original bytes. initialize -> bounded verification -> read. */
typedef struct {
    const uint8_t *recipe,*original,*version;
    uint32_t recipe_bytes,bytes,verified,segments,segment_count;
    uint32_t verify_offset;
    FxSha256 original_hash,result_hash;
    uint64_t original_offset;
    FxOverlayRangeIO io;
    /* FNR2 64-bit fields (also populated for FNR1 for uniform internal logic). */
    uint64_t recipe_bytes64,bytes64,segments64,verify_offset64;
    uint32_t format_version;
} FxOverlayRangeView;

typedef struct {
    uint64_t offset;
    uint32_t bytes;
} FxOverlayRangeRegion;

typedef struct {
    uint64_t offset;
    uint64_t bytes;
} FxOverlayRangeRegion64;

/* Locate the region before constructing its read-only input view. A zero
 * result region accompanies any failure. Supports both FNR1 and FNR2 recipes. */
FxResult fx_overlay_ranges_region(const void *recipe,uint32_t bytes,
                                  const uint8_t application_sha256[32],FxOverlayRangeRegion *);
FxResult fx_overlay_ranges_region64(const void *recipe,uint64_t bytes,
                                    const uint8_t application_sha256[32],FxOverlayRangeRegion64 *);
FxResult fx_overlay_ranges_init(FxOverlayRangeView *,const void *recipe,uint32_t bytes,
                                 const FxOverlayRangeOriginal *);
FxResult fx_overlay_ranges_init64(FxOverlayRangeView *,const void *recipe,uint64_t bytes,
                                   const FxOverlayRangeOriginal64 *);
/* Callback-backed input uses source geometry/identity with source.data=NULL.
 * This permits provider-selected NOR/file/partition offsets without copying
 * a whole original region to RAM or imposing a Core address whitelist. */
FxResult fx_overlay_ranges_init_io(FxOverlayRangeView *,const void *recipe,uint32_t bytes,
    const FxOverlayRangeOriginal *,const FxOverlayRangeIO *);
FxResult fx_overlay_ranges_init_io64(FxOverlayRangeView *,const void *recipe,uint64_t bytes,
    const FxOverlayRangeOriginal64 *,const FxOverlayRangeIO *);
FxResult fx_overlay_ranges_verify(FxOverlayRangeView *);
/* Single-worker verification, at most min(scratch_bytes,VERIFY_STEP) source
 * bytes per call. BUSY leaves accepted progress available at verify_offset(64).
 * Scratch is borrowed for this call only. Reads can run concurrently after
 * verification; the provider serializes its own backend when required. */
FxResult fx_overlay_ranges_verify_io(FxOverlayRangeView *,void *scratch,uint32_t scratch_bytes);
FxResult fx_overlay_ranges_read(const FxOverlayRangeView *,uint32_t offset,
                                void *,uint32_t bytes,uint32_t *actual);
FxResult fx_overlay_ranges_read64(const FxOverlayRangeView *,uint64_t offset,
                                  void *,uint32_t bytes,uint32_t *actual);
/* Borrow one verified replacement fragment. Offsets are relative to the
 * selected region. The fragment stays valid for the lifetime of the recipe. */
FxResult fx_overlay_ranges_fragment(const FxOverlayRangeView *,uint32_t index,
    uint32_t *offset,const uint8_t **data,uint32_t *bytes);
FxResult fx_overlay_ranges_fragment64(const FxOverlayRangeView *,uint32_t index,
    uint64_t *offset,const uint8_t **data,uint64_t *bytes);
#endif
