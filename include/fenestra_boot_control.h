#ifndef FENESTRA_BOOT_CONTROL_H
#define FENESTRA_BOOT_CONTROL_H

#include "fenestra_card_payload.h"

/* Shared boot-control page contract between Layer-1 Frozen Card Loader
 * (src/card_boot_native.h) and Layer-3 Core (src/core_port.c).
 * Keeps Core free of Layer-1 internal header includes (Track A2 / R-ARCH-03). */
#ifndef FENESTRA_CARD_BOOT_NATIVE_H
#ifndef FX_BOOT_CONTROL_ADDRESS
#define FX_BOOT_CONTROL_ADDRESS 0x401ff000
#endif
#define FX_BOOT_DRIVE_ADDRESS        (FX_BOOT_CONTROL_ADDRESS + 16u)
#define FX_BOOT_STAGE_ADDRESS        (FX_BOOT_CONTROL_ADDRESS + 20u)
#define FX_BOOT_RESULT_ADDRESS       (FX_BOOT_CONTROL_ADDRESS + 24u)
#define FX_BOOT_LOADER_ABI_ADDRESS   (FX_BOOT_CONTROL_ADDRESS + 28u)
#define FX_BOOT_LOADER_FLAGS_ADDRESS (FX_BOOT_CONTROL_ADDRESS + 32u)
#define FX_BOOT_PROGRESS_ADDRESS     (FX_BOOT_CONTROL_ADDRESS + 36u)
#define FX_BOOT_ALIAS_SLOT_ADDRESS   (FX_BOOT_CONTROL_ADDRESS + 40u)
#define FX_BOOT_LOADER_ABI           3u
#define FX_BOOT_DRIVE_MAGIC          UINT32_C(0x46584400)
#ifndef FX_BOOT_ALIAS_ADDRESS
#define FX_BOOT_ALIAS_ADDRESS        0x70000000
#endif
#define FX_BOOT_PAGE                 4096u

enum {
    FX_BOOT_GATE_AFTER = 1u,
    FX_BOOT_GATE_ATTACHED = 2u,
    FX_BOOT_GATE_ABORT = 4u,
    FX_BOOT_GATE_READY = 8u,
    FX_BOOT_GATE_COMMITTING = 16u,
    FX_BOOT_GATE_COMMITTED = 32u,
    FX_BOOT_GATE_ROLLBACK_FAILED = 64u,
    FX_BOOT_GATE_COMMIT_UNCERTAIN = 128u,
    FX_BOOT_GATE_BARRIER_EXPIRED = 256u
};

enum {
    FX_BOOT_STAGE_NONE = 0u,
    FX_BOOT_STAGE_LOADER_READ = 1u,
    FX_BOOT_STAGE_CORE_ENTERED = 2u,
    FX_BOOT_STAGE_PORT_READ = 3u,
    FX_BOOT_STAGE_PORT_VALIDATE = 4u,
    FX_BOOT_STAGE_PORT_COPY = 5u,
    FX_BOOT_STAGE_PORT_INSTALL = 6u,
    FX_BOOT_STAGE_PORT_ATTACH = 7u,
    FX_BOOT_STAGE_COMPLETE = 8u,
    FX_BOOT_STAGE_ATTACH_DEFERRED = 9u
};
#endif

_Static_assert(FX_BOOT_LOADER_ABI == 3u, "Boot control loader ABI parity");
_Static_assert(FX_BOOT_STAGE_ATTACH_DEFERRED == 9u, "Boot stage enum parity");
_Static_assert(FX_BOOT_GATE_BARRIER_EXPIRED == 256u, "Boot gate enum parity");

#endif
