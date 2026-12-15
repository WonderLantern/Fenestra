#include "fenestra_native_rtos.h"
#include "fenestra_nor_cpu_native.h"
#include "ptp.h"
#define FN(a,t) ((t)(uintptr_t)(a))
extern FxRtos *fx_z9_menu_rtos(void);
static int32_t z9_rtos_mmu_protect(uint64_t va,uint64_t bytes,uint32_t attr) {
    FxNativeMmuContext *src=(FxNativeMmuContext *)(uintptr_t)UINT64_C(0xa04e0cd00);
    int32_t (*spin_try)(void *)=FN(UINT64_C(0x40173c60),int32_t (*)(void *));
    int32_t (*spin_unlock)(void *)=FN(UINT64_C(0x40173d04),int32_t (*)(void *));
    int32_t (*ctx_protect)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t)=
        FN(UINT64_C(0x401731c0),int32_t (*)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t));
    return fx_native_mmu_protect_all_roots(src,spin_try,spin_unlock,ctx_protect,va,bytes,attr);
}
static int32_t z9_rtos_mmu_attributes(uint64_t va,uint32_t *attr) {
    FxNativeMmuContext *src=(FxNativeMmuContext *)(uintptr_t)UINT64_C(0xa04e0cd00);
    int32_t (*spin_try)(void *)=FN(UINT64_C(0x40173c60),int32_t (*)(void *));
    int32_t (*spin_unlock)(void *)=FN(UINT64_C(0x40173d04),int32_t (*)(void *));
    int32_t (*ctx_attributes)(void *,uint64_t,uint32_t *,int32_t)=
        FN(UINT64_C(0x40173104),int32_t (*)(void *,uint64_t,uint32_t *,int32_t));
    return fx_native_mmu_query_attr_locked(src,spin_try,spin_unlock,ctx_attributes,va,attr);
}
const FxNativeRtosProfile fx_native_rtos_profile={
    fx_z9_menu_rtos,fx_z9_menu_ptp,
    FN(UINT64_C(0x40c01890),void (*)(const char *,char *)),
    FN(UINT64_C(0x4016a918),int32_t (*)(char *,uint64_t,const char *,const void *)),
    FN(UINT64_C(0x40185064),int32_t (*)(const FxRtosNativeTask *)),
    FN(UINT64_C(0x401855e0),int32_t (*)(int32_t)),
    FN(UINT64_C(0x40187b00),int32_t (*)(uint32_t)),
    FN(UINT64_C(0x40d30458),void *(*)(uint32_t,uint32_t)),
    FN(UINT64_C(0x40d30498),void (*)(void *)),
    z9_rtos_mmu_attributes,
    z9_rtos_mmu_protect,
    FN(UINT64_C(0x4016f1d0),void (*)(void))};
