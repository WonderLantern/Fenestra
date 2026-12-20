#ifndef FENESTRA_NOR_REDIRECT_H
#define FENESTRA_NOR_REDIRECT_H
#include "fenestra_nor_sdk.h"
#include "fenestra_nor_cpu.h"
#include "fenestra_nor_file.h"

/* camera.nor.redirect/v1. Unified rootless global SOLID + SNOR_USER + live DDR
 * .data transparent substitution:
 * - DDR-backed SOLID .text/cave and live DDR .data: byte-accurate in-place DDR
 *   patching (zero L3 splits, zero shadow pages, exact byte-range hook coexistence)
 * - True SPI NOR XIP: 4 KiB shadow pages backed by self-managed FxNativeL3Pool
 * - Unified synchronous DMA copy_submit (linear multi-segment + non-linear fallback)
 * - Dynamic growable resource pointer override table + latched BSS synchronization
 * - Automatic FNOR v1 & multi-target FNOR v2 activation on .wlm load (FND1)
 * - Interactive single-span and atomic multi-span batch sessions. */
enum {
    FX_NOR_REDIRECT_QUERY,
    FX_NOR_REDIRECT_BEGIN,
    FX_NOR_REDIRECT_FEED,
    FX_NOR_REDIRECT_VERIFY,
    FX_NOR_REDIRECT_COMMIT,
    FX_NOR_REDIRECT_RESTORE,
    FX_NOR_REDIRECT_CANCEL,
    FX_NOR_REDIRECT_STATUS,
    FX_NOR_REDIRECT_DESCRIBE,
    FX_NOR_REDIRECT_CODE_INFO,
    FX_NOR_REDIRECT_BEGIN_BATCH,
    FX_NOR_REDIRECT_ADD_SPAN,
    FX_NOR_REDIRECT_COMMIT_BATCH,
    FX_NOR_REDIRECT_DESCRIBE_OVERLAY
};
/* Resource selectors for dynamic sessions. */
#define FX_NOR_REDIRECT_CODE (UINT32_MAX - 1u)
#define FX_NOR_REDIRECT_SNOR_USER (UINT32_MAX - 2u)
#define FX_NOR_REDIRECT_LIVE_DATA (UINT32_MAX - 3u)

/* FxNorRedirectCodeInfo.flags bits. */
#define FX_NOR_CODE_FLAG_IN_PLACE_DDR 1u
#define FX_NOR_CODE_FLAG_LIVE_DATA    2u
#define FX_NOR_CODE_FLAG_BATCH        4u

enum {
    FX_NOR_REDIRECT_IDLE,
    FX_NOR_REDIRECT_UPLOADING,
    FX_NOR_REDIRECT_VERIFYING,
    FX_NOR_REDIRECT_READY,
    FX_NOR_REDIRECT_PUBLISHED,
    FX_NOR_REDIRECT_RESTORED,
    FX_NOR_REDIRECT_FAILED,
    FX_NOR_REDIRECT_UNCERTAIN,
    FX_NOR_REDIRECT_STAGING
};
#ifndef FX_NOR_REDIRECT_BUDGET
#define FX_NOR_REDIRECT_BUDGET (UINT64_C(256) * 1024u * 1024u)
#endif
#ifndef FX_NOR_SHADOW_BUCKETS
#define FX_NOR_SHADOW_BUCKETS 64u
#endif
#ifndef FX_NOR_MAX_RESOURCES
#define FX_NOR_MAX_RESOURCES 128u
#endif
#ifndef FX_NOR_MAX_LATCHED
#define FX_NOR_MAX_LATCHED 64u
#endif
_Static_assert(FX_NOR_SHADOW_BUCKETS &&
    !(FX_NOR_SHADOW_BUCKETS & (FX_NOR_SHADOW_BUCKETS - 1u)), "NOR shadow buckets must be a power of two");

typedef struct {
    uint64_t caller, original_pointer, source_offset;
    uint32_t resource, bytes;
    uint8_t original_sha256[32], replacement_sha256[32];
} FxNorRedirectSpec;
typedef struct { uint32_t offset, bytes; } FxNorRedirectFeed;
typedef struct { uint32_t value, reserved; } FxNorRedirectIndex;
typedef struct {
    uint64_t original_pointer, source_offset;
    uint32_t resource, bytes;
} FxNorRedirectDescription;
typedef struct {
    uint64_t code_begin, code_end;
    uint32_t page_bytes, flags;
} FxNorRedirectCodeInfo;
typedef struct {
    uint32_t abi, bytes, operations, max_feed;
    uint64_t budget, used;
} FxNorRedirectInfo;
typedef struct {
    uint32_t abi, bytes, phase, uploaded, verified, error;
    uint64_t hits;
} FxNorRedirectStatus;
typedef struct {
    uint32_t abi, bytes, live_spans, ddr_spans;
    uint32_t shadow_pages, resource_overrides;
    uint64_t revision, used_bytes, budget_bytes;
} FxNorRedirectOverlayInfo;
_Static_assert(sizeof(FxNorRedirectSpec) == 96u && sizeof(FxNorRedirectStatus) == 32u, "NOR redirect wire");
_Static_assert(sizeof(FxNorRedirectIndex) == 8u && sizeof(FxNorRedirectDescription) == 24u, "NOR redirect query wire");
_Static_assert(sizeof(FxNorRedirectCodeInfo) == 24u, "NOR redirect code info wire");
_Static_assert(sizeof(FxNorRedirectOverlayInfo) == 48u, "NOR redirect overlay info wire");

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

typedef struct FxNorGlobalSpan FxNorGlobalSpan;
typedef struct FxNorShadowPage FxNorShadowPage;
typedef struct FxNorResourceOverride FxNorResourceOverride;
typedef struct FxNorResourceTable FxNorResourceTable;
typedef struct FxNorSpanTable FxNorSpanTable;
typedef struct FxNorDdrMeta FxNorDdrMeta;
typedef struct {
    _Atomic(FxNorGlobalSpan *) global_spans;
    _Atomic(FxNorSpanTable *) span_table;
    FxNorSpanTable *retired_tables;
    FxNorDdrMeta *retired_metas;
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
FxResult fx_nor_redirect_read_original(const FxNorRedirectRegistry *, uint64_t va,
    uint64_t expected_pa, void *out, uint32_t bytes);
FxResult fx_nor_redirect_describe_overlay(const FxNorRedirectRegistry *, FxNorRedirectOverlayInfo *);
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
