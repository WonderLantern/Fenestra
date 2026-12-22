#include "fenestra_native_linux.h"
#include "zr_target_addrs.h"
#define FN(a,t) ((t)(uintptr_t)(a))
#include "fenestra_c110_usb.h"
extern FxPtp *fx_c110_menu_ptp(void);
const FxNativeLinuxProfile fx_native_linux_profile={
    fx_c110_menu_usb,fx_c110_menu_ptp,
    FN(FX_ZR_U64(FX_ZR_USB_READY_PTR),const volatile uint8_t *),
    FN(FX_ZR_U64(FX_ZR_USB_ADDR_PTR),const volatile uint64_t *),
    FN(FX_ZR_U64(FX_ZR_USB_STATE_PTR),const volatile uint32_t *),
    FN(FX_ZR_U64(FX_ZR_USB_CHAN_PTR),_Atomic uintptr_t *),
    FN(FX_ZR_U64(FX_ZR_USB_BASE_PTR),const volatile uintptr_t *),
    FX_ZR_U64(FX_ZR_USB_IPC_START),FX_ZR_U64(FX_ZR_USB_IPC_END),0xfff000u,FX_ZR_USB_VER_STR,
    FN(FX_ZR_U64(FX_ZR_USB_SEND_FN),uint32_t (*)(uint32_t,const uint8_t *)),
    FN(FX_ZR_U64(FX_ZR_USB_ALLOC_FN),uint8_t *(*)(uint32_t)),
    FN(FX_ZR_U64(FX_ZR_USB_FREE_FN),void (*)(void *)),
    FN(FX_ZR_U64(FX_ZR_USB_SUBMIT_FN),int32_t (*)(const void *)),
    FN(FX_ZR_U64(FX_ZR_USB_HELPER1_FN),int32_t (*)(void *)),
    FN(FX_ZR_U64(FX_ZR_USB_HELPER2_FN),int32_t (*)(void *)),
    FN(FX_ZR_U64(FX_ZR_USB_HELPER3_FN),int32_t (*)(uintptr_t,const void *,uint32_t)),
    FN(FX_ZR_U64(FX_ZR_USB_HELPER4_FN),int32_t (*)(uintptr_t)),
    4u,
    0u, /* Original offset-free returns without freeing offset zero. */
};
void fx_c110_usb_tick(uint64_t s,uint32_t g,int e){fx_linux_tick(s,g,e);}
void fx_c110_usb_revoke(void){fx_linux_revoke();}
uint32_t fx_c110_usb_ready(void){return fx_linux_ready();}
uint32_t fx_c110_usb_request(const uint8_t *i,uint32_t n,uint8_t *o,uint32_t *c){return fx_linux_request(i,n,o,c);}
int fx_c110_usb_quiesced(void){return fx_linux_quiesced();}
