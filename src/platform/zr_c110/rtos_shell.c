/* Legacy entry names; both targets execute the shared retained-job engine. */
#include "fenestra_c110_rtos.h"
#include "fenestra_nor_cpu_native.h"
#define FN(a,t) ((t)(uintptr_t)(a))
static int32_t zr_rtos_mmu_protect(uint64_t va,uint64_t bytes,uint32_t attr) {
    FxNativeMmuContext *src=(FxNativeMmuContext *)(uintptr_t)UINT64_C(0xa059aa3a0);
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
    fx_c110_menu_rtos,fx_c110_menu_ptp,
    FN(UINT64_C(0x40e018a8),void (*)(const char *,char *)),
    FN(UINT64_C(0x4016a918),int32_t (*)(char *,uint64_t,const char *,const void *)),
    FN(UINT64_C(0x4018507c),int32_t (*)(const FxRtosNativeTask *)),
    FN(UINT64_C(0x401855f8),int32_t (*)(int32_t)),
    FN(UINT64_C(0x40187b18),int32_t (*)(uint32_t)),
    FN(UINT64_C(0x40f41084),void *(*)(uint32_t,uint32_t)),
    FN(UINT64_C(0x40f410c4),void (*)(void *)),
    FN(UINT64_C(0x4016f0f4),int32_t (*)(uint64_t,uint32_t *)),
    zr_rtos_mmu_protect,
    FN(UINT64_C(0x4016f1d0),void (*)(void))};
void fx_c110_rtos_tick(uint64_t session,uint32_t generation,int enabled) {(void)session;(void)generation;(void)enabled;}
void fx_c110_rtos_revoke(void) {fx_rtos_revoke();}
int fx_c110_rtos_quiesced(void) {return fx_rtos_quiesced();}
uint32_t fx_c110_rtos_vprintf(const char *f,const void *a,uintptr_t sp) {return fx_rtos_vprintf(f,a,sp);}
uint32_t fx_c110_rtos_request(const uint8_t *in,uint32_t b,uint8_t *out,uint32_t *n) {return fx_rtos_request(in,b,out,n);}
