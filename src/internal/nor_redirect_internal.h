#ifndef FENESTRA_INTERNAL_NOR_REDIRECT_INTERNAL_H
#define FENESTRA_INTERNAL_NOR_REDIRECT_INTERNAL_H
#include "fenestra_nor_redirect_port.h"
#include "fenestra_memory.h"

enum { FXI_SPAN_OFF = 0u, FXI_SPAN_LIVE = 1u, FXI_SPAN_UNCERTAIN = 2u };
enum { FXI_NOR_SPAN_NOR = 0u, FXI_NOR_SPAN_LIVE_DATA = 1u };
enum { FXI_PAGE_ORIGINAL = 0u, FXI_PAGE_SHADOW = 1u, FXI_PAGE_UNCERTAIN = 2u };
enum { FXI_NOR_SCRATCH_BYTES = 1024u, FXI_NOR_CLEAN_STEP = 65536u, FXI_NOR_VERIFY_STEP = 65536u };
enum { FXI_NOR_MAX_RESOURCES_LIMIT = 65535u };

struct FxNorRetired {
    FxNorRetired *retired_next;
    void (*free_fn)(void *);
    uint32_t alloc_bytes, reserved;
};

typedef struct FxNorDdrMeta {
    FxNorRetired retired;
    uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
    uint32_t root_count, page_count, bytes, reserved;
    uint8_t *orig_bytes;
    uint64_t page_pa[];
} FxNorDdrMeta;

struct FxNorGlobalSpan {
    FxNorRetired retired;
    _Atomic(FxNorGlobalSpan *) next;
    FxPlatformOwner *owner;
    uint64_t va;
    uint32_t bytes, linked;
    _Atomic uint32_t enabled;
    uint32_t kind;
    _Atomic uint64_t hits;
    _Atomic(FxNorDdrMeta *) ddr_meta;
    uint32_t has_orig_sha, orig_pad;
    uint8_t orig_sha256[32];
    /* Cache-line relative alignment for data[] while keeping _Alignof == 8u. */
    uint8_t pad[8];
    uint8_t data[];
};
_Static_assert(offsetof(FxNorDdrMeta, retired) == 0u, "FxNorDdrMeta retired header offset");
_Static_assert(offsetof(FxNorGlobalSpan, retired) == 0u, "FxNorGlobalSpan retired header offset");
_Static_assert(_Alignof(FxNorGlobalSpan) == 8u, "FxNorGlobalSpan matches 8-byte allocator");
_Static_assert(_Alignof(FxNorDdrMeta) == 8u, "FxNorDdrMeta matches 8-byte allocator");
_Static_assert((offsetof(FxNorGlobalSpan, data) & 63u) == 0u, "FxNorGlobalSpan data relative 64-byte offset");

struct FxNorShadowPage {
    FxNorShadowPage *next;
    uint64_t va;
    uint64_t roots[FX_NOR_CPU_MAX_ROOTS];
    uint64_t orig_pa[FX_NOR_CPU_MAX_ROOTS];
    uint64_t orig_pte[FX_NOR_CPU_MAX_ROOTS];
    uint32_t orig_attr[FX_NOR_CPU_MAX_ROOTS];
    uint32_t root_count, has_orig_pte;
    _Atomic uint32_t mapped;
    uint64_t active_pa;
    uint8_t *active_raw;
    void (*active_raw_free)(void *);
    uint8_t *active_image;
    uint8_t orig_page[FX_NOR_CPU_PAGE];
};

struct FxNorResourceOverride {
    uint64_t original_cache;
    uint64_t original_rom;
    uintptr_t latched_prev;
    uint8_t *data;
    uint32_t bytes, alloc_bytes;
};

struct FxNorResourceTable {
    uint32_t capacity, alloc_bytes;
    _Atomic(FxNorResourceOverride *) slots[];
};

typedef struct {
    uint64_t va;
    uint32_t bytes, reserved;
    FxNorGlobalSpan *span;
} FxNorSpanIndexEntry;

struct FxNorSpanTable {
    FxNorRetired retired;
    uint32_t count, reserved;
    FxNorSpanIndexEntry entries[];
};
_Static_assert(offsetof(FxNorSpanTable, retired) == 0u, "FxNorSpanTable retired header offset");
_Static_assert(_Alignof(FxNorSpanTable) == 8u, "FxNorSpanTable matches 8-byte allocator");

typedef struct {
    FxNorShadowPage *sp;
    uint8_t *raw_alloc;
    uint8_t *aligned_img;
    uint64_t target_pa;
    uint32_t target_mapped;
    uint32_t touched_mask;
} FxNorPagePlan;

typedef struct {
    FxNorGlobalSpan *sp;
    FxNorDdrMeta *meta;
    uint32_t patched_bytes;
} FxNorDdrPlan;

typedef struct {
    uint32_t resource_id;
    uint32_t alloc_bytes;
    uintptr_t original_cache;
    uintptr_t original_rom;
    FxNorResourceOverride *ov;
} FxNorResPlan;

typedef struct {
    FxNorRedirectRegistry *registry;
    FxNorCpuPort *cpu;
    FxNorPagePlan *plans;
    uint32_t count;
    FxNorDdrPlan *ddr_plans;
    uint32_t ddr_count;
    int is_commit;
    uint64_t code_begin;
} FxNorBatchTxCtx;

typedef void (*FxNorDmaCacheOp)(uintptr_t addr, uint32_t bytes);

/* Pure Layer-2 span geometry, budget & sorted table builders (src/nor_redirect_spans.c). */
uint32_t fxi_nor_page_bucket(uint64_t page_va);
FxNorShadowPage *fxi_nor_shadow_find(const FxNorRedirectRegistry *r, uint64_t page_va);
int fxi_nor_range_overlaps(uint64_t a, uint32_t an, uint64_t b, uint32_t bn);
int fxi_nor_is_zero32(const uint8_t buf[32]);
int fxi_nor_reserve(FxNorRedirectRegistry *r, uint32_t bytes);
void *fxi_nor_alloc_budget(FxNorRedirectRegistry *r, void *(*alloc_fn)(uint32_t, uint32_t),
                           void (*free_fn)(void *), uint32_t bytes);
void fxi_nor_free_budget(FxNorRedirectRegistry *r, void (*free_fn)(void *), void *p, uint32_t bytes);
FxResult fxi_nor_ensure_resource_table(FxNorRedirectRegistry *r,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *), uint32_t need_cap,
    FxNorResourceTable **out);
FxResult fxi_nor_describe_resource(const FxNorRedirectPort *port, uint32_t resource,
                                   FxNorRedirectDescription *out);
FxResult fxi_nor_check_live_data_target(const FxNorRedirectPort *port, uint64_t va, uint32_t bytes);
FxResult fxi_nor_check_span_target(const FxNorRedirectPort *port, uint64_t va, uint32_t bytes);
int fxi_nor_span_in_list(const FxNorGlobalSpan *target, FxNorGlobalSpan *const *list, uint32_t count);
void fxi_nor_span_index_sort(FxNorSpanIndexEntry *items, uint32_t count);
FxResult fxi_nor_build_span_table(FxNorRedirectRegistry *r,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit, FxNorSpanTable **out);
int fxi_nor_overlay_span_into(uint64_t dst_va, uint8_t *dst, uint32_t dst_bytes, const FxNorGlobalSpan *sp);
int fxi_nor_resource_touched(const FxNorRedirectPort *port, uint32_t id,
    FxNorGlobalSpan *const *spans, uint32_t span_count, FxNorResourceInfo *info, uint64_t *rom_va);
int fxi_nor_block_already_split(const FxNorRedirectRegistry *r, uint64_t code_begin, uint64_t va);
void fxi_nor_mark_block_split(FxNorRedirectRegistry *r, uint64_t code_begin, uint64_t va);
FxResult fxi_nor_original_matches(const FxNorRedirectPort *port, const FxNorRedirectSpec *spec, uint32_t *kind_out);
FxResult fxi_nor_batch_validate_spans(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit, uint32_t *max_pages_out);
FxResult fxi_nor_batch_prepare_shadow_and_l3(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    FxNorCpuPort *cpu, void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit,
    FxNorPagePlan *plans, uint32_t page_count,
    const FxNorDdrPlan *ddr_plans, uint32_t ddr_count);
void fxi_nor_batch_sync_latched_slots(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    const FxNorResPlan *rp, FxNorResourceOverride *prev_ov, FxNorResourceOverride *next_ov);
void fxi_nor_batch_cleanup_failure(FxNorRedirectRegistry *r, void (*free_fn)(void *), FxResult result,
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit,
    FxNorPagePlan *plans, uint32_t page_count, FxNorDdrPlan *ddr_plans, uint32_t ddr_count,
    const FxNorResPlan *res_plans, uint32_t res_count, FxNorSpanTable *next_span_table);
FxResult fxi_nor_span_list_append(FxNorRedirectRegistry *r, void *(*alloc_fn)(uint32_t, uint32_t),
    void (*free_fn)(void *), FxNorGlobalSpan ***spans_io, uint32_t *count_io, uint32_t *cap_io,
    FxNorGlobalSpan *sp);
FxResult fxi_nor_query_common_info(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    uint64_t command, const FxServiceRequest *q, FxServiceReply *a);

/* Pure Layer-2 DMA descriptor checks, alignment & copy_submit engine (src/nor_redirect_dma.c). */
int fxi_nor_dma_linear_desc(const void *desc);
int fxi_nor_dma_forward_src_desc(const void *desc);
int fxi_nor_dma_xlate_contiguous(const FxNorCopySubmitPort *p, uint32_t channel, uint32_t is_dst,
                                 uint64_t addr, uint32_t len);
void fxi_nor_dma_adjust_beat_alignment(uint32_t local_desc[18], uint64_t d_addr, uint64_t s_addr, uint32_t len);
uint32_t fxi_nor_dma_copy_submit(FxNorRedirectRegistry *r, const FxNorCopySubmitPort *p,
    uint32_t channel, uint64_t dst, uint64_t src, uint32_t bytes, void *desc,
    FxNorDmaCacheOp dc_civac, FxNorDmaCacheOp dc_cvac);

/* Shadow page, DDR snapshot, deferred retire & MMU transaction engine (src/nor_redirect_shadow.c). */
void fxi_nor_yield(void);
void fxi_nor_dc_cvac_range(uintptr_t addr, uint32_t bytes);
void fxi_nor_dc_civac_range(uintptr_t addr, uint32_t bytes);
void fxi_nor_reader_enter(FxNorRedirectRegistry *r);
void fxi_nor_reader_leave(FxNorRedirectRegistry *r);
void fxi_nor_retire_push(FxNorRedirectRegistry *r, FxNorRetired *node);
void fxi_nor_retire_drain_if_quiesced(FxNorRedirectRegistry *r);
FxResult fxi_nor_read_live_data_va(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
                                   uint64_t va, void *dst, uint32_t bytes);
FxResult fxi_nor_read_unmodified_va(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
                                    uint64_t va, void *dst, uint32_t bytes);
FxResult fxi_nor_read_unmodified_va_retry(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
                                          uint64_t va, void *dst, uint32_t bytes, uint32_t kind);
FxResult fxi_nor_shadow_ensure(FxNorRedirectRegistry *r, FxNorCpuPort *cpu,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    uint64_t page_va, FxNorShadowPage **out);
FxResult fxi_nor_ddr_snapshot_span(FxNorRedirectRegistry *r, FxNorCpuPort *cpu,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    const FxNorGlobalSpan *sp, FxNorDdrMeta **meta_out, int *is_ddr_out);
FxResult fxi_nor_clean_buffer_all(FxResult (*cache_fn)(void *, uint64_t, uint32_t, uint32_t),
                                  void *cache_ctx, const void *ptr, uint32_t bytes);
FxResult fxi_nor_batch_tx_body(void *ctx);

/* External FNOR v1/v2 loader & .wlm auto-apply lifecycle (src/nor_redirect_file.c). */
FxResult fxi_nor_auto_apply_module(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
                                   FxPlatformOwner *owner, uint64_t *cookie);
FxResult fxi_nor_auto_restore_module(FxNorRedirectRegistry *registry, const FxNorRedirectPort *port,
                                     FxPlatformOwner *owner, uint64_t *cookie);

/* Batch orchestrator & span lifecycle helpers (src/nor_redirect.c). */
uintptr_t fxi_nor_find_function(FxPlatformOwner *o, const char *name);
FxResult fxi_nor_global_apply_batch(FxNorRedirectRegistry *r, const FxNorRedirectPort *port,
    void *(*alloc_fn)(uint32_t, uint32_t), void (*free_fn)(void *),
    FxResult (*cache_fn)(void *, uint64_t, uint32_t, uint32_t), void *cache_ctx,
    FxNorGlobalSpan *const *spans, uint32_t span_count, int is_commit);
int fxi_nor_unlink_and_free_span(FxNorRedirectRegistry *r, void (*free_fn)(void *), FxNorGlobalSpan *sp);
#endif
