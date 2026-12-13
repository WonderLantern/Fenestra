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
    uint64_t roots[4]={src->root};
    uint32_t count=1u;
    if(src->private_roots) {
        for(uint32_t i=0u;i<3u;++i) {
            uint64_t r=src->roots[i];
            if(!r || (r&4095u))continue;
            int seen=0;
            for(uint32_t j=0u;j<count;++j)if(roots[j]==r)seen=1;
            if(!seen)roots[count++]=r;
        }
    }
    uint32_t wanted=attr&UINT32_C(0x9fffffff);
    for(uint32_t i=0u;i<count;++i) {
        FxNativeMmuContext view=*src;
        view.root=roots[i];view.private_roots=0u;view.pages=fx_native_mmu_view_pages(src);
        uint64_t tok=fx_native_mmu_lock_enter(spin_try,src,&view);
        if(tok>>63)return (int32_t)(int64_t)tok;
        int32_t st=ctx_protect(&view,va,bytes,wanted,0u,-1);
        int64_t ur=fx_native_mmu_lock_leave(tok,spin_unlock,src,&view);
        if(st)return st;
        if(ur)return (int32_t)ur;
    }
    return 0;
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
    FN(UINT64_C(0x4016f0f4),int32_t (*)(uint64_t,uint32_t *)),
    z9_rtos_mmu_protect,
    FN(UINT64_C(0x4016f1d0),void (*)(void))};
