#ifndef FENESTRA_MANIFEST_H
#define FENESTRA_MANIFEST_H
#include "fenestra.h"
#include <stdint.h>

/* Runtime identity & dependency diagnostic records (ROAD-01 / ROAD-04).
 * Decouples logical feature identity (`feature_id`, stable across camera
 * bodies) from on-card package filename stem (`package_id`, e.g. `raw_zr` vs
 * `raw_z9` on a shared multi-camera card) and runtime instance owner/generation.
 * Intended for module-bus publication and diagnostics; zero Core boot scan cost. */
#define FX_MANIFEST_ABI      1u
#define FX_FEATURE_ID_MAX    64u
#define FX_PACKAGE_ID_MAX    32u
#define FX_SERVICE_NAME_MAX  64u

enum {
    FX_DEP_OK = 0u,
    FX_DEP_MISSING = 1u,
    FX_DEP_VERSION_MISMATCH = 2u,
    FX_DEP_CONFLICT = 3u,
    FX_DEP_INCOMPATIBLE_TARGET = 4u,
    FX_DEP_OPTIONAL_ABSENT = 5u
};

enum {
    FX_DEP_FLAG_HAS_MIN = 1u,
    FX_DEP_FLAG_HAS_MAX = 2u,
    FX_DEP_FLAG_BY_SERVICE = 4u,
    FX_DEP_FLAG_BY_PACKAGE = 8u
};

typedef struct {
    uint32_t abi;
    uint32_t bytes;
    uint32_t owner;
    uint32_t generation;
    uint32_t version_major;
    uint32_t version_minor;
    uint32_t version_patch;
    uint32_t entry_abi;
    uint32_t flags; /* bit 0 = portable */
    uint32_t reserved;
    char package_id[FX_PACKAGE_ID_MAX];
    char feature_id[FX_FEATURE_ID_MAX];
    char primary_service[FX_SERVICE_NAME_MAX];
} FxModuleIdentityRecord;

typedef struct {
    uint32_t abi;
    uint32_t bytes;
    uint32_t status; /* FX_DEP_* */
    uint32_t optional;
    uint32_t min_major;
    uint32_t min_minor;
    uint32_t min_patch;
    uint32_t max_major;
    uint32_t max_minor;
    uint32_t max_patch;
    uint32_t observed_major;
    uint32_t observed_minor;
    uint32_t observed_patch;
    uint32_t flags; /* FX_DEP_FLAG_* */
    char package_id[FX_PACKAGE_ID_MAX];
    char feature_id[FX_FEATURE_ID_MAX];
    char service[FX_SERVICE_NAME_MAX];
} FxModuleDependencyStatus;

_Static_assert(sizeof(FxModuleIdentityRecord) == 200u, "FxModuleIdentityRecord ABI");
_Static_assert(sizeof(FxModuleDependencyStatus) == 216u, "FxModuleDependencyStatus ABI");

#endif
