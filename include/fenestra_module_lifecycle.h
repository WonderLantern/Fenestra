#ifndef FENESTRA_MODULE_LIFECYCLE_H
#define FENESTRA_MODULE_LIFECYCLE_H
#include "fenestra_module.h"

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

#endif
