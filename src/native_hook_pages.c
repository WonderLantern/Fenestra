/* Original RTOS heap backing; no private module mapping or Flash mutation.
 * Serialize with the other managed MMU writers. Original independent table
 * writers remain an external platform constraint, as for rtos.mappings. */
#include "fenestra_hooks.h"
#include "fenestra_machine.h"
#include "fenestra_memory.h"
#include "fenestra_native_mapping.h"
#include "fenestra_mmu_context.h"
#include "fenestra_nor_cpu_native.h"
static uintptr_t hook_function(FxPlatformOwner *o,const char *name) {
    const FxNamedBinding *b=fx_platform_find(o,name);
    return b && b->kind==FX_BIND_FUNCTION && b->abi==FX_CALL_U64_8?(uintptr_t)b->address:0u;
}
static void hook_commit_alloc(FxNativeMmuContext *source,const uint8_t *before,const FxNativeMmuContext *view) {
    for(uint32_t w=0u;w<(uint32_t)sizeof(source->allocated);++w) {
        uint8_t added=(uint8_t)(view->allocated[w]&~before[w]);
        if(added)__atomic_fetch_or(&source->allocated[w],added,__ATOMIC_RELEASE);
    }
}
FxResult fx_native_hook_page(FxPlatformOwner *o,uint8_t *code,FxHookCell *cells,uint32_t *retained) {
    *retained=0u;
    const FxNamedBinding *binding=fx_platform_find(o,"rtos.mmu.context");
    uintptr_t protect=hook_function(o,"rtos.mmu.context.protect"),attributes=hook_function(o,"rtos.mmu.context.attributes"),
        translate=hook_function(o,"rtos.mmu.context.translate"),invalidate=hook_function(o,"rtos.mmu.invalidate-all"),
        spin_try=hook_function(o,"rtos.spinlock.try-lock"),spin_unlock=hook_function(o,"rtos.spinlock.unlock");
    FxNativeMappingRegistry *registry=fx_native_mappings();
    if(!binding || binding->kind!=FX_BIND_TABLE || binding->bytes<sizeof(FxNativeMmuContext) ||
       !protect || !attributes || !translate || !invalidate || !o->platform->io.cache || !registry)return FX_CAPABILITY;
    if((uintptr_t)code&4095u)return FX_ARGUMENT;
    FxResult result;
    uint32_t zero=0u;
    if(!atomic_compare_exchange_strong_explicit(&registry->lock,&zero,1u,memory_order_acquire,memory_order_relaxed))return FX_BUSY;
    FxNativeMmuContext *source=(void *)(uintptr_t)binding->address,view=*source;
    uint64_t roots[FX_NOR_CPU_MAX_ROOTS]={0u};uint32_t count=0u,old[FX_NOR_CPU_MAX_ROOTS]={0u},changed=0u;
    uint64_t physical[FX_NOR_CPU_MAX_ROOTS]={0u};
    uint64_t tok=0u;
#if defined(__aarch64__)
    if(spin_try && spin_unlock)tok=fx_native_mmu_lock_enter((int32_t (*)(void *))spin_try,source,&view);
#endif
    view=*source;
    uint8_t before_alloc[sizeof(source->allocated)];
    memcpy(before_alloc,view.allocated,sizeof(before_alloc));
    result=(tok>>63)?FX_IO:fx_native_mmu_collect_roots_locked(source,roots,&count);
    if(result==FX_OK) {
        result=FX_STATE;
        for(uint32_t i=0u;i<count;++i) {
            view.root=(uintptr_t)roots[i];view.private_roots=0u;view.pages=fx_native_mmu_view_pages(source);
            if(((int32_t (*)(void *,uint64_t,uint64_t *,int32_t))translate)(&view,(uintptr_t)code,&physical[i],-1) ||
               ((int32_t (*)(void *,uint64_t,uint32_t *,int32_t))attributes)(&view,(uintptr_t)code,&old[i],-1) ||
               (i && physical[i]!=physical[0]) || (old[i]&1u)) {
                result=FX_STATE;break;
            }
            if(i+1u==count)result=FX_OK;
        }
    }
    /* Remove execute permission on every root BEFORE writing code (W^X, under MMU lock). */
    if(result==FX_OK) {
        result=FX_IO;
        for(uint32_t i=0u;i<count;++i) {
            changed=i+1u;view.root=(uintptr_t)roots[i];view.private_roots=0u;view.pages=fx_native_mmu_view_pages(source);
            int32_t status=((int32_t (*)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t))protect)(
                &view,(uintptr_t)code,4096u,old[i]&~3u,0u,-1);
            uint32_t actual=0u;
            if(status || ((int32_t (*)(void *,uint64_t,uint32_t *,int32_t))attributes)(&view,(uintptr_t)code,&actual,-1) || actual!=(old[i]&~3u)) {
                result=FX_IO;break;
            }
            if(i+1u==count)result=FX_OK;
        }
    }
#if defined(__aarch64__)
    if(tok && !(tok>>63)) {
        int64_t ur=fx_native_mmu_lock_leave(tok,(int32_t (*)(void *))spin_unlock,source,&view);
        if(result==FX_OK && ur)result=FX_IO;
    } else if(!tok) {
        hook_commit_alloc(source,before_alloc,&view);
    }
#else
    (void)spin_try;(void)spin_unlock;(void)tok;
    hook_commit_alloc(source,before_alloc,&view);
#endif
    if(result!=FX_OK) {
        if(changed)goto rollback;
        goto done;
    }
    ((void (*)(void))invalidate)();
    fx_hook_page_encode(code,cells);
    result=o->platform->io.cache(o->platform->io.context,(uintptr_t)code,4096u,FX_MACHINE_INSTRUCTIONS);
    if(result!=FX_OK)goto rollback;
    view=*source;tok=0u;
#if defined(__aarch64__)
    if(spin_try && spin_unlock)tok=fx_native_mmu_lock_enter((int32_t (*)(void *))spin_try,source,&view);
#endif
    view=*source;
    memcpy(before_alloc,view.allocated,sizeof(before_alloc));
    result=(tok>>63)?FX_IO:FX_OK;
    if(result==FX_OK) {
        uint64_t live_roots[FX_NOR_CPU_MAX_ROOTS];uint32_t live_count=0u;
        if(fx_native_mmu_collect_roots_locked(source,live_roots,&live_count)!=FX_OK || live_count!=count)
            result=FX_STALE;
        else {
            for(uint32_t i=0u;i<count;++i)if(live_roots[i]!=roots[i])result=FX_STALE;
        }
    }
    for(uint32_t i=0u;i<count && result==FX_OK;++i) {
        view.root=(uintptr_t)roots[i];view.private_roots=0u;view.pages=fx_native_mmu_view_pages(source);
        int32_t status=((int32_t (*)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t))protect)(
            &view,(uintptr_t)code,4096u,old[i]|3u,0u,-1);
        uint32_t actual=0u;uint64_t pa=0u;
        if(status || ((int32_t (*)(void *,uint64_t,uint32_t *,int32_t))attributes)(&view,(uintptr_t)code,&actual,-1) ||
           ((int32_t (*)(void *,uint64_t,uint64_t *,int32_t))translate)(&view,(uintptr_t)code,&pa,-1) ||
           actual!=(old[i]|3u) || pa!=physical[i])
            result=FX_IO;
    }
#if defined(__aarch64__)
    if(tok && !(tok>>63)) {
        int64_t ur=fx_native_mmu_lock_leave(tok,(int32_t (*)(void *))spin_unlock,source,&view);
        if(result==FX_OK && ur)result=FX_IO;
    } else if(!tok) {
        hook_commit_alloc(source,before_alloc,&view);
    }
#else
    hook_commit_alloc(source,before_alloc,&view);
#endif
    if(result!=FX_OK)goto rollback;
    ((void (*)(void))invalidate)();goto done;
rollback:
    view=*source;tok=0u;
#if defined(__aarch64__)
    if(spin_try && spin_unlock)tok=fx_native_mmu_lock_enter((int32_t (*)(void *))spin_try,source,&view);
#endif
    view=*source;
    memcpy(before_alloc,view.allocated,sizeof(before_alloc));
    for(uint32_t i=0u;i<changed;++i) {
        view.root=(uintptr_t)roots[i];view.private_roots=0u;view.pages=fx_native_mmu_view_pages(source);
        int32_t status=(tok>>63)?(int32_t)(int64_t)tok:((int32_t (*)(void *,uint64_t,uint64_t,uint32_t,uint32_t,int32_t))protect)(
            &view,(uintptr_t)code,4096u,old[i],0u,-1);
        uint32_t actual=0u;
        if(status || ((int32_t (*)(void *,uint64_t,uint32_t *,int32_t))attributes)(&view,(uintptr_t)code,&actual,-1) || actual!=old[i])*retained=1u;
    }
#if defined(__aarch64__)
    if(tok && !(tok>>63)){int64_t ur=fx_native_mmu_lock_leave(tok,(int32_t (*)(void *))spin_unlock,source,&view);if(ur)*retained=1u;}
    else if(!tok)hook_commit_alloc(source,before_alloc,&view);
#else
    hook_commit_alloc(source,before_alloc,&view);
#endif
    ((void (*)(void))invalidate)();
done:
    atomic_store_explicit(&registry->lock,0u,memory_order_release);return result;
}
