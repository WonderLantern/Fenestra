#include "fenestra_startup_files.h"
#include "platform_port_profile.h"
#define FN(a,t) ((t)(uintptr_t)(a))
/* C5.32 wrappers independently exercised against the pinned original MAIN.
 * Per-firmware-tag paths preserve all other models/versions on a shared card. */
const FxStartupFileProfile fx_z9_startup_file_profile={
    FN(FX_PORT_CARD_OPEN,int32_t (*)(const char *,uint32_t,uint32_t)),
    FN(FX_PORT_CARD_READ,uint32_t (*)(int32_t,void *,uint32_t,uint32_t *)),
    FN(FX_PORT_CARD_WRITE,uint32_t (*)(int32_t,const void *,uint32_t,uint32_t *,void *)),
    FN(FX_PORT_CARD_CLOSE,uint32_t (*)(int32_t)),
    FN(FX_PORT_CARD_UNLINK,uint32_t (*)(const char *)),
    {FX_TARGET_BOOT_FLAG_PATH,FX_TARGET_STARTUP_SLOT0_PATH,FX_TARGET_STARTUP_SLOT1_PATH},
    UINT32_C(0x80000010)
};
