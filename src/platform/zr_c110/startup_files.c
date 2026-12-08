#include "fenestra_c110_startup.h"
#include "platform_port_profile.h"
#define FN(a,t) ((t)(uintptr_t)(a))
/* Per-firmware-tag startup paths allow ZR C1.10 and other targets/versions to
 * share one card without colliding on boot flags or startup journal slots. */
const FxStartupFileProfile fx_c110_startup_file_profile={
    FN(FX_PORT_CARD_OPEN,int32_t (*)(const char *,uint32_t,uint32_t)),
    FN(FX_PORT_CARD_READ,uint32_t (*)(int32_t,void *,uint32_t,uint32_t *)),
    FN(FX_PORT_CARD_WRITE,uint32_t (*)(int32_t,const void *,uint32_t,uint32_t *,void *)),
    FN(FX_PORT_CARD_CLOSE,uint32_t (*)(int32_t)),
    FN(FX_PORT_CARD_UNLINK,uint32_t (*)(const char *)),
    {FX_TARGET_BOOT_FLAG_PATH,FX_TARGET_STARTUP_SLOT0_PATH,FX_TARGET_STARTUP_SLOT1_PATH},
    UINT32_C(0x80000010)
};
void fx_c110_startup_files(FxC110Startup *s) {
    s->files=(FxStartupFiles){.profile=&fx_c110_startup_file_profile,.shutdown=&s->shutdown,.cleanup_window=&s->cleanup_window};
    (void)fx_startup_files(&s->io,&s->files);
}
