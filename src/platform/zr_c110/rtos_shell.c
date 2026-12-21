/* Legacy entry names; all camera targets execute the shared retained-job engine. */
#include "fenestra_c110_rtos.h"
#include "fenestra_nor_cpu_native.h"
#define FN(a,t) ((t)(uintptr_t)(a))
static int32_t zr_rtos_mmu_protect(uint64_t va,uint64_t bytes,uint32_t attr) {
    FxNativeMmuContext *src=(FxNativeMmuContext *)(uintptr_t)UINT64_C(0xa059aa3a0);
    int32_t (*spin_try)(void *)=FN(UINT64_C(0x40173c60),int32_t (*)(void *));
    int32_t (*spin_unlock)(void *)=FN(UINT64_C(0x40173d04),int32_t (*)(void *));
    int32_t (*ctx_protect)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t)=
        FN(UINT64_C(0x401731c0),int32_t (*)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t));
    return fx_native_mmu_protect_all_roots(src,spin_try,spin_unlock,ctx_protect,va,bytes,attr);
}
static int32_t zr_rtos_mmu_attributes(uint64_t va,uint32_t *attr) {
    FxNativeMmuContext *src=(FxNativeMmuContext *)(uintptr_t)UINT64_C(0xa059aa3a0);
    int32_t (*spin_try)(void *)=FN(UINT64_C(0x40173c60),int32_t (*)(void *));
    int32_t (*spin_unlock)(void *)=FN(UINT64_C(0x40173d04),int32_t (*)(void *));
    int32_t (*ctx_attributes)(void *,uint64_t,uint32_t *,int32_t)=
        FN(UINT64_C(0x40173104),int32_t (*)(void *,uint64_t,uint32_t *,int32_t));
    return fx_native_mmu_query_attr_locked(src,spin_try,spin_unlock,ctx_attributes,va,attr);
}
const FxNativeRtosProfile fx_native_rtos_profile={
    fx_c110_menu_rtos,fx_c110_menu_ptp,
    FN(UINT64_C(0x40e018a8),void (*)(const char *,char *)),
    FN(UINT64_C(0x4016a918),int32_t (*)(char *,uint64_t,const char *,const void *)),
    FN(UINT64_C(0x4018507c),int32_t (*)(const FxRtosNativeTask *)),
    FN(UINT64_C(0x401855f8),int32_t (*)(int32_t)),
    FN(UINT64_C(0x40187b18),int32_t (*)(uint32_t)),
    FN(UINT64_C(0x40f41084),void *(*)(uint32_t,uint32_t)),
    FN(UINT64_C(0x40f410c4),void (*)(void *)),
    zr_rtos_mmu_attributes,
    zr_rtos_mmu_protect,
    FN(UINT64_C(0x4016f1d0),void (*)(void))};
void fx_c110_rtos_tick(uint64_t session,uint32_t generation,int enabled) {(void)session;(void)generation;(void)enabled;}
void fx_c110_rtos_revoke(void) {fx_rtos_revoke();}
int fx_c110_rtos_quiesced(void) {return fx_rtos_quiesced();}
uint32_t fx_c110_rtos_vprintf(const char *f,const void *a,uintptr_t sp) {return fx_rtos_vprintf(f,a,sp);}
uint32_t fx_c110_rtos_request(const uint8_t *in,uint32_t b,uint8_t *out,uint32_t *n) {return fx_rtos_request(in,b,out,n);}
