#ifndef FENESTRA_CARD_BOOT_NATIVE_H
#define FENESTRA_CARD_BOOT_NATIVE_H

#include "fenestra_card_payload.h"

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
#define FX_BOOT_ALIAS_ADDRESS   0x70000000
#endif
#define FX_BOOT_PAGE            4096u
#ifndef FX_BOOT_DRIVE
#define FX_BOOT_DRIVE           'A'
#endif

typedef struct {
    char drive;
    uintptr_t alias;
} FxCardBootDrive;

static inline char fx_boot_drive_unpack(uint32_t v) {
    if ((v & UINT32_C(0xffffff00)) != FX_BOOT_DRIVE_MAGIC) return 0;
    return ((char)(v & 0xffu) == FX_BOOT_DRIVE) ? (char)FX_BOOT_DRIVE : 0;
}

FxCardMountState fx_card_boot_mount_state(void *);
uint64_t fx_card_boot_clock_ms(void *);
FxResult fx_card_boot_wait_ms(void *,uint32_t);
void *fx_card_boot_allocate(void *,uint32_t);
void fx_card_boot_release(void *,void *);
int32_t fx_card_boot_open(void *,const char *,uint32_t);
uint32_t fx_card_boot_read_native(void *,int32_t,void *,uint32_t,uint32_t *);
uint32_t fx_card_boot_close(void *,int32_t);

/* Returns nonzero iff FX_BOOT_CONTROL_ADDRESS is currently mapped to DDR
 * (safe AT probe that never traps during concurrent BBM windows). */
int fx_card_boot_control_ready(void);
/* Select an unmapped 2 MiB-aligned alias VA window (default FX_BOOT_ALIAS_ADDRESS
 * first, falling back to probed unmapped windows if occupied on future targets). */
uintptr_t fx_card_boot_select_alias(void);
/* Return the active control-page writable alias VA recorded at CONTROL + 40
 * (falls back to FX_BOOT_ALIAS_ADDRESS before initialization). */
uintptr_t fx_card_boot_active_alias(void);

/* Return nonzero iff alias already maps the same writable DDR page as address. */
int fx_card_boot_alias_live(uintptr_t address,uintptr_t alias);
/* Only borrow writable aliases for application DDR. */
FxResult fx_card_boot_ensure_ddr(uintptr_t address,uint32_t bytes,uint32_t executable);
/* Direct-DDR migration with initial payload write: returns FX_OK if migrated
 * and written directly, FX_BUSY if destination was already DDR-backed. */
FxResult fx_card_boot_ensure_ddr_data(uintptr_t address,uint32_t bytes,uint32_t executable,
                                      const void *data,uint32_t data_bytes);
/* Copy-on-remap helper for XIP SOLID route pages (refuses MMU primitive pages). */
FxResult fx_card_boot_ensure_ddr_copy(uintptr_t address,uint32_t bytes,uint32_t executable);
/* Protect a PIE DDR image across all active MMU roots: [base, base+rx_bytes) RX
 * and [base+rx_bytes, base+rx_bytes+rw_bytes) RW+XN, with full cache/TLB sync. */
FxResult fx_card_boot_protect_rx(uintptr_t base,uint32_t rx_bytes,uint32_t rw_bytes);
FxResult fx_card_boot_map_alias(uintptr_t address,uintptr_t alias);
FxResult fx_card_boot_map_alias_raw(uintptr_t address,uintptr_t alias);
FxResult fx_card_boot_ensure_alias(uintptr_t address,uintptr_t alias);
FxResult fx_card_boot_unmap_alias(uintptr_t alias);
FxResult fx_card_boot_unmap_alias_raw(uintptr_t alias);
void fx_card_boot_invalidate_tlb(void);
void fx_card_boot_clean(uintptr_t alias,uint32_t bytes);
void fx_card_boot_sync_instructions(void);

/* Shared boot-control layout in FX_BOOT_CONTROL_ADDRESS (loader_abi = 3):
 *   +0  : _Atomic uint32_t phase        (0, STARTED=1, SKIPPED=2, HANDED_OFF=3, READY=4)
 *   +4  : _Atomic uint32_t gate         (FX_BOOT_GATE_* bitmask)
 *   +8  : _Atomic uintptr_t port_state  (early zero-.bss State* slot for Port)
 *   +16 : _Atomic uint32_t boot_drive   (fixed slot 0 compat field: FX_BOOT_DRIVE_MAGIC | drive)
 *   +20 : _Atomic uint32_t core_stage   (FX_BOOT_STAGE_*: distinguishes entry return vs Port install)
 *   +24 : _Atomic uint32_t core_result  (FxResult recorded at core_stage; 0 = FX_OK)
 *   +28 : _Atomic uint32_t loader_abi   (FX_BOOT_LOADER_ABI = 3u; 0 on pre-negotiation loaders)
 *   +32 : _Atomic uint32_t loader_flags (FX_CARD_BOOT_FLAG_* capability mask)
 *   +36 : _Atomic uint32_t progress_seq (monotonically bumped on forward I/O & boot steps, SL-10)
 *   +40 : _Atomic uint64_t alias_va     (active dynamically-selected control alias VA, SL-26) */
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
