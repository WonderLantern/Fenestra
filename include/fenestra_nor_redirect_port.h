#ifndef FENESTRA_NOR_REDIRECT_PORT_H
#define FENESTRA_NOR_REDIRECT_PORT_H
#include "fenestra_nor_redirect.h"
#include "fenestra_nor_cpu.h"

/* Core/Port-internal NOR redirect registry & hardware copy/port contracts
 * (Track C5b: separated from public module wire header fenestra_nor_redirect.h). */

/* The independently verified original descriptor getter writes bytes 0..27.
 * Resource length and selected bank length are distinct 32-bit fields. */
typedef struct {
    uint64_t cache, rom;
    uint32_t offset, bytes, group_bytes, padding;
} FxNorResourceInfo;

typedef struct {
    uint32_t resource, reserved;
    uintptr_t slot_address;
} FxNorLatchedSlot;

typedef struct {
    const FxNorWindow *window;
    uint32_t (*describe)(uint32_t, FxNorResourceInfo *);
    uint32_t max_resource;
    FxNorCpuPort (*cpu_port)(const void *);
    const void *cpu_context;
    uint64_t code_begin, code_end;
    const FxNorLatchedSlot *latched_slots;
    uint32_t latched_count;
    FxResult (*bulk_read)(const void *, uint64_t, void *, uint32_t, uint32_t *);
    const void *bulk_context;
} FxNorRedirectPort;

typedef struct FxNorRetired FxNorRetired;
typedef struct FxNorGlobalSpan FxNorGlobalSpan;
typedef struct FxNorShadowPage FxNorShadowPage;
typedef struct FxNorResourceOverride FxNorResourceOverride;
typedef struct FxNorResourceTable FxNorResourceTable;
typedef struct FxNorSpanTable FxNorSpanTable;
typedef struct {
    _Atomic(FxNorGlobalSpan *) global_spans;
    _Atomic(FxNorSpanTable *) span_table;
    FxNorRetired *retired;
    _Atomic(FxNorShadowPage *) shadow_head[FX_NOR_SHADOW_BUCKETS];
    _Atomic(FxNorResourceTable *) res_table;
    _Atomic uint32_t override_count;
    _Atomic uint32_t writer;
    _Atomic uint32_t active_copiers;
    _Atomic uint64_t used;
    _Atomic uint64_t revision;
    uint64_t split_blocks[4];
    uintptr_t latched_prev[FX_NOR_MAX_LATCHED];
} FxNorRedirectRegistry;

typedef struct FxNorCopyPort FxNorCopyPort;
struct FxNorCopyPort {
    void *(*allocate)(uint32_t, uint32_t);
    void (*release)(void *);
    FxResult (*source)(const FxNorCopyPort *, uintptr_t, uint32_t, uint64_t *, uint32_t *);
    FxResult (*destination)(const FxNorCopyPort *, uintptr_t, uint32_t);
    uint64_t ram_begin, ram_end, alt_ram_begin, alt_ram_end;
};
typedef struct {
    uint32_t (*submit)(uint32_t, uint64_t, uint64_t, uint32_t, void *);
    FxNorCopyPort base;
    uint64_t solid_begin, solid_end;
    uint32_t (*xlate)(uint32_t, uint32_t, uint64_t);
} FxNorCopySubmitPort;

uint32_t fx_nor_redirect_copy_submit(FxNorRedirectRegistry *, const FxNorCopySubmitPort *,
    uint32_t channel, uint64_t dst, uint64_t src, uint32_t bytes, void *desc);
uint32_t fx_native_nor_copy_submit(uint32_t channel, uint64_t dst, uint64_t src,
    uint32_t bytes, void *desc, const FxNorCopySubmitPort *);
FxResult fx_nor_redirect_read_original(FxNorRedirectRegistry *, uint64_t va,
    uint64_t expected_pa, void *out, uint32_t bytes);
FxResult fx_nor_redirect_describe_overlay(FxNorRedirectRegistry *, FxNorRedirectOverlayInfo *);
FxResult fx_native_nor_source(const FxNorCopyPort *, uintptr_t, uint32_t, uint64_t *, uint32_t *);
FxResult fx_native_nor_destination(const FxNorCopyPort *, uintptr_t, uint32_t);

/* Lock-free O(1) resource cache pointer override lookup. */
uintptr_t fx_nor_redirect_resolve(const FxNorRedirectRegistry *, uint32_t resource, uintptr_t original);
uintptr_t fx_native_nor_redirect_pointer(uint32_t resource, uintptr_t original);

FxResult fx_nor_redirect_resource(FxNorRedirectRegistry *, const FxNorRedirectPort *,
    uint32_t, FxPlatformOwner *, uint64_t, uint64_t *, const FxServiceRequest *, FxServiceReply *);
FxResult fx_native_nor_redirect_resource(const FxNorRedirectPort *, uint32_t,
    FxPlatformOwner *, uint64_t, uint64_t *, const FxServiceRequest *, FxServiceReply *);
#endif
