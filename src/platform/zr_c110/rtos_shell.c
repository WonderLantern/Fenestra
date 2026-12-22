/* Legacy entry names; all camera targets execute the shared retained-job engine. */
#include "fenestra_c110_rtos.h"
#include "fenestra_nor_cpu_native.h"
#include "zr_target_addrs.h"
#define FN(a,t) ((t)(uintptr_t)(a))
static int32_t zr_rtos_mmu_protect(uint64_t va,uint64_t bytes,uint32_t attr) {
    FxNativeMmuContext *src=(FxNativeMmuContext *)(uintptr_t)FX_ZR_U64(FX_ZR_MMU_CTX);
    int32_t (*spin_try)(void *)=FN(FX_ZR_U64(FX_ZR_SPIN_TRY),int32_t (*)(void *));
    int32_t (*spin_unlock)(void *)=FN(FX_ZR_U64(FX_ZR_SPIN_UNLOCK),int32_t (*)(void *));
    int32_t (*ctx_protect)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t)=
        FN(FX_ZR_U64(FX_ZR_MMU_CTX_PROTECT),int32_t (*)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t));
    return fx_native_mmu_protect_all_roots(src,spin_try,spin_unlock,ctx_protect,va,bytes,attr);
}
static int32_t zr_rtos_mmu_attributes(uint64_t va,uint32_t *attr) {
    FxNativeMmuContext *src=(FxNativeMmuContext *)(uintptr_t)FX_ZR_U64(FX_ZR_MMU_CTX);
    int32_t (*spin_try)(void *)=FN(FX_ZR_U64(FX_ZR_SPIN_TRY),int32_t (*)(void *));
    int32_t (*spin_unlock)(void *)=FN(FX_ZR_U64(FX_ZR_SPIN_UNLOCK),int32_t (*)(void *));
    int32_t (*ctx_attributes)(void *,uint64_t,uint32_t *,int32_t)=
        FN(FX_ZR_U64(FX_ZR_MMU_CTX_ATTR),int32_t (*)(void *,uint64_t,uint32_t *,int32_t));
    return fx_native_mmu_query_attr_locked(src,spin_try,spin_unlock,ctx_attributes,va,attr);
}
const FxNativeRtosProfile fx_native_rtos_profile={
    fx_c110_menu_rtos,fx_c110_menu_ptp,
    FN(FX_ZR_U64(FX_ZR_RTOS_PUTS),void (*)(const char *,char *)),
    FN(FX_ZR_U64(FX_ZR_RTOS_VSNPRINTF),int32_t (*)(char *,uint64_t,const char *,const void *)),
    FN(FX_ZR_U64(FX_ZR_TASK_CREATE),int32_t (*)(const FxRtosNativeTask *)),
    FN(FX_ZR_U64(FX_ZR_TASK_RESUME),int32_t (*)(int32_t)),
    FN(FX_ZR_U64(FX_ZR_TASK_DELAY),int32_t (*)(uint32_t)),
    FN(FX_ZR_U64(FX_ZR_HEAP_ALLOC),void *(*)(uint32_t,uint32_t)),
    FN(FX_ZR_U64(FX_ZR_HEAP_FREE),void (*)(void *)),
    zr_rtos_mmu_attributes,
    zr_rtos_mmu_protect,
    FN(FX_ZR_U64(FX_ZR_MMU_INVAL_ALL),void (*)(void))};
void fx_c110_rtos_tick(uint64_t session,uint32_t generation,int enabled) {(void)session;(void)generation;(void)enabled;}
void fx_c110_rtos_revoke(void) {fx_rtos_revoke();}
int fx_c110_rtos_quiesced(void) {return fx_rtos_quiesced();}
uint32_t fx_c110_rtos_vprintf(const char *f,const void *a,uintptr_t sp) {return fx_rtos_vprintf(f,a,sp);}
uint32_t fx_c110_rtos_request(const uint8_t *in,uint32_t b,uint8_t *out,uint32_t *n) {return fx_rtos_request(in,b,out,n);}
