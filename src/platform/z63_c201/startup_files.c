#include "fenestra_startup_files.h"
#include "platform_port_profile.h"
#include "fenestra_port_card_shim.h"
#define FN(a,t) ((t)(uintptr_t)(a))
/* C2.01 wrappers independently exercised against the pinned original MAIN.
 * Per-firmware-tag paths preserve all other models/versions on a shared card. */
const FxStartupFileProfile fx_z63_startup_file_profile={
    fx_port_card_open,
    FN(FX_PORT_CARD_READ,uint32_t (*)(int32_t,void *,uint32_t,uint32_t *)),
    FN(FX_PORT_CARD_WRITE,uint32_t (*)(int32_t,const void *,uint32_t,uint32_t *,void *)),
    FN(FX_PORT_CARD_CLOSE,uint32_t (*)(int32_t)),
    fx_port_card_unlink,
    {FX_TARGET_BOOT_FLAG_PATH,FX_TARGET_STARTUP_SLOT0_PATH,FX_TARGET_STARTUP_SLOT1_PATH},
    UINT32_C(0x80000010)
};
