#ifndef FENESTRA_CARD_BOOT_NATIVE_H
#define FENESTRA_CARD_BOOT_NATIVE_H

#include "fenestra_card_payload.h"

#define FX_BOOT_CONTROL_ADDRESS 0x401ff000
#define FX_BOOT_DRIVE_ADDRESS   (FX_BOOT_CONTROL_ADDRESS + 16u)
#define FX_BOOT_DRIVE_MAGIC     UINT32_C(0x46584400)
#define FX_BOOT_ALIAS_ADDRESS   0x70000000
#define FX_BOOT_PAGE            4096u

typedef struct {
    char drive;
} FxCardBootDrive;

static inline char fx_boot_drive_unpack(uint32_t v) {
    if ((v & UINT32_C(0xffffff00)) != FX_BOOT_DRIVE_MAGIC) return 0;
    char d = (char)(v & 0xffu);
    return (d == 'A' || d == 'B') ? d : 0;
}

FxCardMountState fx_card_boot_mount_state(void *);
uint64_t fx_card_boot_clock_ms(void *);
FxResult fx_card_boot_wait_ms(void *,uint32_t);
void *fx_card_boot_allocate(void *,uint32_t);
void fx_card_boot_release(void *,void *);
int32_t fx_card_boot_open(void *,const char *,uint32_t);
uint32_t fx_card_boot_read_native(void *,int32_t,void *,uint32_t,uint32_t *);
uint32_t fx_card_boot_close(void *,int32_t);

/* Only borrow writable aliases for application DDR. */
FxResult fx_card_boot_ensure_ddr(uintptr_t address,uint32_t bytes,uint32_t executable);
FxResult fx_card_boot_map_alias(uintptr_t address,uintptr_t alias);
FxResult fx_card_boot_ensure_alias(uintptr_t address,uintptr_t alias);
FxResult fx_card_boot_unmap_alias(uintptr_t alias);
void fx_card_boot_clean(uintptr_t alias,uint32_t bytes);
void fx_card_boot_sync_instructions(void);

/* Shared boot-control layout in FX_BOOT_CONTROL_ADDRESS (loader_abi = 2):
 *   +0  : _Atomic uint32_t phase (0, STARTED=1, SKIPPED=2, HANDED_OFF=3, READY=4)
 *   +4  : _Atomic uint32_t gate  (FX_BOOT_GATE_* monotonic bitmask)
 *   +8  : _Atomic uintptr_t port_state (early zero-.bss State* slot for Port)
 *   +16 : _Atomic uint32_t boot_drive (FX_BOOT_DRIVE_MAGIC | 'A'/'B' once B_<TAG6>.BIN is loaded; 0 before) */
enum {
    FX_BOOT_GATE_AFTER = 1u,
    FX_BOOT_GATE_ATTACHED = 2u,
    FX_BOOT_GATE_ABORT = 4u,
    FX_BOOT_GATE_READY = 8u
};
#endif
