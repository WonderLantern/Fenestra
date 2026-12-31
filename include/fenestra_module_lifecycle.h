#ifndef FENESTRA_MODULE_LIFECYCLE_H
#define FENESTRA_MODULE_LIFECYCLE_H
#include "fenestra_module.h"
#include "fenestra_services.h"

/* Wave-6 compact EL1 service-dispatch stack defaults and declarative 4-tier
 * module lifecycle contract (lives outside the Frozen Card Loader closure). */
#define FX_MODULE_NATIVE_STACK_DEFAULT 32768u
#define FX_MODULE_NATIVE_STACK_COMPACT_MIN 16384u

static inline int fx_module_stacks_valid_v6(FxModuleStacks s) {
    return s.native_bytes >= FX_MODULE_NATIVE_STACK_COMPACT_MIN &&
           s.native_bytes <= FX_MODULE_STACK_MAX &&
           s.user_bytes >= FX_MODULE_USER_STACK_MIN &&
           s.user_bytes <= FX_MODULE_STACK_MAX &&
           !((s.native_bytes | s.user_bytes) & 4095u);
}

/* Advisory .wlm header_flags bit (upper 16 bits, backward-compatible with v1-v4:
 * default when unset is FX_MODULE_TIER_RESIDENT). Extended header bytes [160..168):
 *   +160: uint32_t lifecycle_tier  (0=RESIDENT, 1=ONESHOT, 2=ON_DEMAND, 3=DORMANT)
 *   +164: uint32_t trigger_mask    (FX_TRIGGER_* bits for ON_DEMAND) */
#define FX_MODULE_HEADER_EXT_LIFECYCLE 168u
#define FX_MODULE_HEADER_FLAG_LIFECYCLE (UINT32_C(1) << 18)

enum {
    FX_MODULE_TIER_RESIDENT  = 0u,
    FX_MODULE_TIER_ONESHOT   = 1u,
    FX_MODULE_TIER_ON_DEMAND = 2u,
    FX_MODULE_TIER_DORMANT   = 3u
};

enum {
    FX_TRIGGER_MENU_OPEN     = UINT32_C(1) << 0,
    FX_TRIGGER_PHOTO_MODE    = UINT32_C(1) << 1,
    FX_TRIGGER_VIDEO_MODE    = UINT32_C(1) << 2,
    FX_TRIGGER_USB_CONNECTED = UINT32_C(1) << 3,
    FX_TRIGGER_LIVE_VIEW     = UINT32_C(1) << 4,
    FX_TRIGGER_KNOWN_MASK    = UINT32_C(0x1f)
};

static inline uint32_t fx_module_header_lifecycle(const uint8_t *hdr, uint32_t hdr_avail,
                                                  uint32_t *trigger_mask_out) {
    if (trigger_mask_out) *trigger_mask_out = 0u;
    if (!hdr || hdr_avail < FX_MODULE_HEADER_EXT_LIFECYCLE) return FX_MODULE_TIER_RESIDENT;
    uint32_t hbytes = (uint32_t)hdr[12] | ((uint32_t)hdr[13] << 8) |
                      ((uint32_t)hdr[14] << 16) | ((uint32_t)hdr[15] << 24);
    if (hbytes < FX_MODULE_HEADER_EXT_LIFECYCLE || hbytes > FX_MODULE_HEADER_MAX)
        return FX_MODULE_TIER_RESIDENT;
    uint32_t flags = (uint32_t)hdr[136] | ((uint32_t)hdr[137] << 8) |
                     ((uint32_t)hdr[138] << 16) | ((uint32_t)hdr[139] << 24);
    if (!(flags & FX_MODULE_HEADER_FLAG_LIFECYCLE)) return FX_MODULE_TIER_RESIDENT;
    uint32_t tier = (uint32_t)hdr[160] | ((uint32_t)hdr[161] << 8) |
                    ((uint32_t)hdr[162] << 16) | ((uint32_t)hdr[163] << 24);
    uint32_t mask = (uint32_t)hdr[164] | ((uint32_t)hdr[165] << 8) |
                    ((uint32_t)hdr[166] << 16) | ((uint32_t)hdr[167] << 24);
    if (tier > FX_MODULE_TIER_DORMANT) return FX_MODULE_TIER_RESIDENT;
    if (trigger_mask_out) *trigger_mask_out = mask & FX_TRIGGER_KNOWN_MASK;
    return tier;
}

/* Wave-6 mechanical fail-closed EL1 reclamation gate: returns 1 ONLY when
 * phase == FX_RESIDENT_STOPPED AND active_hooks == 0 && active_callbacks == 0
 * && extensions == 0 (never trusts module tier alone). */
struct FxResident;
struct FxHookRegistry;
int fx_resident_reclaim_eligible(const struct FxResident *, const struct FxHookRegistry *);
FxResult fx_resident_reclaim(struct FxResident *, const struct FxHookRegistry *);

/* Wave-7 validated A:\FENESTRA\INDEX.FXC v2 metadata cache (pure Layer-2 codec). */
#define FX_INDEX_CACHE_MAGIC       UINT32_C(0x43495846) /* "FXIC" */
#define FX_INDEX_CACHE_VERSION     2u
#define FX_INDEX_CACHE_MAX         128u
#define FX_INDEX_CACHE_FLAG_EARLY  (UINT32_C(1) << 0)
#define FX_INDEX_CACHE_FLAGS_KNOWN FX_INDEX_CACHE_FLAG_EARLY

static inline uint32_t fx_module_classify_boot_flags(const uint8_t *buf, uint32_t avail, const FxModule *meta) {
    if (!meta) return 0u;
    if (meta->entry_abi == FX_MODULE_ENTRY_NATIVE) return FX_INDEX_CACHE_FLAG_EARLY;
    if (((meta->required_capabilities | meta->optional_capabilities) & FX_SDK_NATIVE) != 0u)
        return FX_INDEX_CACHE_FLAG_EARLY;
    if (buf && meta->header_bytes >= FX_MODULE_HEADER && meta->segment_count > 0u &&
        meta->segment_count <= FX_MODULE_SEGMENTS) {
        uint64_t seg_end = (uint64_t)meta->header_bytes + (uint64_t)meta->segment_count * 24u;
        if (seg_end <= (uint64_t)avail) {
            for (uint32_t i = 0u; i < meta->segment_count; ++i) {
                const uint8_t *p = buf + meta->header_bytes + i * 24u;
                uint32_t sflags = (uint32_t)p[16] | ((uint32_t)p[17] << 8) |
                                  ((uint32_t)p[18] << 16) | ((uint32_t)p[19] << 24);
                if (sflags & FX_SEG_NOR_DECL) return FX_INDEX_CACHE_FLAG_EARLY;
            }
        }
    }
    return 0u;
}

typedef struct {
    uint32_t magic, version, header_bytes, entry_count;
    uint8_t target_sha256[32];
    uint64_t dir_fingerprint;
    uint32_t crc32, reserved;
} FxIndexCacheHeader;

typedef struct {
    char id[FX_MODULE_ID_BYTES];
    char file[FX_MODULE_FILE_BYTES];
    uint32_t bytes, image_bytes, entry_abi, required;
    uint32_t lifecycle_tier, trigger_mask, period_ms, budget_ms;
    uint64_t optional;
    FxModuleStacks stacks;
    uint32_t boot_flags, reserved;
} FxIndexCacheEntry;

_Static_assert(sizeof(FxIndexCacheHeader) == 64u, "INDEX.FXC header is 64 bytes");
_Static_assert(sizeof(FxIndexCacheEntry) == 152u, "INDEX.FXC v2 entry is 152 bytes");

uint64_t fx_index_cache_fingerprint(const FxDiscoveredModule *entries, uint32_t count);
FxResult fx_index_cache_encode(const FxIndexCacheEntry *entries, uint32_t count,
                               const uint8_t target_sha256[32], uint64_t dir_fingerprint,
                               uint8_t *out, uint32_t capacity, uint32_t *bytes_out);
FxResult fx_index_cache_decode(const uint8_t *buf, uint32_t bytes,
                               const uint8_t target_sha256[32], uint64_t expected_fingerprint,
                               FxIndexCacheEntry *out, uint32_t max_entries, uint32_t *count_out);
const FxIndexCacheEntry *fx_index_cache_find(const FxIndexCacheEntry *entries, uint32_t count,
                                             const char *file, uint32_t bytes);

#endif
