#include "module_session.h"
#include "fenestra_exec.h"
#include "fenestra_services.h"
#include "fenestra_memory.h"
#include "fenestra_module_load_buffer.h"
#include "platform_port_profile.h"
#include "../../native_translation_impl.h"
#include "table_footprint.h"
#ifdef FX_CARD_PORT_INPUTS
#include "fenestra_core_port.h"
#endif
#define FN(a,t) ((t)(uintptr_t)(a))
#define PACKAGE FX_NATIVE_MODULE_PACKAGE_LIMIT
#define IMAGE FX_NATIVE_MODULE_IMAGE_LIMIT
#define EXCHANGE FX_SERVICE_EXCHANGE_BYTES
_Static_assert(sizeof(FxServiceExchange)<=FX_SERVICE_EXCHANGE_BYTES,"service wire fits copied exchange pages");
extern const uint8_t __fx_core_code_begin[],__fx_core_code_end[];
static uintptr_t align(uintptr_t n){return (n+4095u)&~(uintptr_t)4095u;}
#ifndef FX_CARD_PORT_INPUTS
static uintptr_t code_begin(void){return (uintptr_t)__fx_core_code_begin;}
static uintptr_t code_end(void){return align((uintptr_t)__fx_core_code_end);}
#endif
enum {EMPTY,STAGED,READY,FAILED,CLOSED};
struct FxZ63ModuleSession {
    FxZ63ExecContext exec;FxZ63ModuleStage stage;FxExecArena arena;
    FxZ63AddressSpace private_space,user_space;FxLease lease;
    uintptr_t base,end,private_root,user_root;
    uint8_t *api,*exchange,*native_stack,*user_stack,*image;
    FxModuleLoadBuffer load_buffer;
    uint64_t (*private_tables)[512],(*user_tables)[512];volatile uint64_t *image_leaf;
    FxExecLayout layout;
    uint64_t deadline;uint32_t phase,operation,busy,closed,retained,reserved;
    int module_result;
};
_Static_assert(offsetof(FxZ63ModuleSession,exec)==0,"trusted architecture context prefix");
FxResult fx_z63_session_account(FxZ63ModuleSession *s,FxAccountRow *row) {
    if(!s || s->busy)return FX_STATE;
    return fx_module_load_buffer_account(&s->load_buffer,row);
}
FxResult fx_z63_session_file_observer(FxZ63ModuleSession *s,FxFileObserver observer) {
    if(!s || s->busy || s->closed || s->phase!=EMPTY)return FX_STATE;
    s->stage.file_observer=observer;return FX_OK;
}
static int overlaps(uintptr_t a,size_t an,uintptr_t b,size_t bn) {
    return a>UINTPTR_MAX-an || b>UINTPTR_MAX-bn || (a<b+bn && b<a+an);
}
static uint64_t now(void) {
    uint64_t count,freq;
    __asm__ volatile("mrs %0,cntpct_el0; mrs %1,cntfrq_el0":"=r"(count),"=r"(freq));
    if(!freq || freq>UINT32_MAX)return UINT64_MAX;
    return count/freq*1000u+count%freq*1000u/freq;
}
static FxResult fail(FxZ63ModuleSession *s,FxResult error) {
    s->closed=1u;s->phase=FAILED;s->retained=1u;
    if(!s->exec.diagnostics.error)s->exec.diagnostics.error=(uint32_t)error;
    (void)fx_panic(&s->stage.loader.runtime,error,s->exec.diagnostics.elr);
    return error;
}
static int resolve_page(void *context,uintptr_t va,uint32_t flags,uint64_t *out_pa) {
    FxZ63ModuleSession *s=context;
    int is_heap=(va>=s->base && va<=s->end-4096u);
#ifdef FX_CARD_PORT_INPUTS
    FxImageBounds b={0};
    fx_core_image_bounds(&b);
    int is_rx=(!(flags&FX_Z63_MAP_WRITE) &&
               ((va>=b.core_rx_begin && va<b.core_rx_end) || (va>=b.port_rx_begin && va<b.port_rx_end)));
    int is_rw=(!(flags&FX_Z63_MAP_EXECUTE) && !(flags&FX_Z63_MAP_USER) &&
               ((va>=b.core_rw_begin && va<b.core_rw_end) || (va>=b.port_rw_begin && va<b.port_rw_end)));
    int is_code=is_rx || is_rw;
#else
    int is_code=(!(flags&FX_Z63_MAP_WRITE) && va>=code_begin() && va<code_end());
#endif
    if(!is_heap && !is_code)return 0;
    uint64_t par=fx_translation_probe(va,(flags&FX_Z63_MAP_WRITE)?FX_TRANSLATE_EL1_WRITE:FX_TRANSLATE_EL1_READ);
    if((par&1u) || (par>>56)!=255u)return 0;
    uint64_t pa=par&FX_EXEC_PA_MASK;
    if(is_heap && pa!=va)return 0;
    if(is_code && pa!=va && !(pa>=FX_PORT_DDR_MIN && pa<FX_PORT_DDR_MAX))return 0;
    if(out_pa)*out_pa=pa;
    return 1;
}
static int identity(void *context,uintptr_t va,uint32_t flags) {
    uint64_t pa=0u;
    return resolve_page(context,va,flags,&pa) && pa==va;
}
static volatile uint64_t *image_leaf(FxZ63ModuleSession *s) {
    uint64_t *table=s->private_tables[0];uintptr_t va=(uintptr_t)s->image;
    for(uint32_t shift=30u;shift>12u;shift-=9u) {
        uint64_t pte=table[(va>>shift)&511u];uintptr_t p=(uintptr_t)(pte&FX_EXEC_PA_MASK);
        if((pte&3u)!=3u || p<(uintptr_t)s->private_tables ||
           p>=(uintptr_t)s->private_tables+(uintptr_t)s->private_space.used*4096u)return 0;
        table=(uint64_t *)p;
    }
    volatile uint64_t *first=&table[(va>>12)&511u];
    /* The shared backend walks and validates every distinct L3 table. */
    return first;
}
FxResult fx_z63_session_layout(uint32_t package,uint32_t image,FxExecLayout *layout) {
    return fx_z63_session_layout_stacks(package,image,
        (FxModuleStacks){FX_MODULE_STACK_DEFAULT,FX_MODULE_STACK_DEFAULT},layout);
}
FxResult fx_z63_session_layout_stacks(uint32_t package,uint32_t image,FxModuleStacks stacks,FxExecLayout *layout) {
    if(!layout)return FX_ARGUMENT;
    if(package>PACKAGE || image>IMAGE)return FX_BOUNDS;
    /* Both views cover the session pages plus the Core/Port image ranges
     * mapped by map_z63_images(). Count the distinct blocks those ranges can
     * touch, then solve for the table count because the table bytes themselves
     * may cross one more 2 MiB boundary. */
    FxZ63TableFootprint f={{0},0u,{0},0u};
#ifdef FX_CARD_PORT_INPUTS
    FxImageBounds b={0};fx_core_image_bounds(&b);
    int bounded=b.core_rx_end>b.core_rx_begin && b.port_rx_end>b.port_rx_begin &&
        fx_z63_footprint_add(&f,b.core_rx_begin,b.core_rx_end) &&
        fx_z63_footprint_add(&f,b.core_rw_begin,b.core_rw_end) &&
        fx_z63_footprint_add(&f,b.port_rx_begin,b.port_rx_end) &&
        fx_z63_footprint_add(&f,b.port_rw_begin,b.port_rw_end);
#else
    uintptr_t cbegin=code_begin(),cend=code_end();
    int bounded=cend>cbegin && fx_z63_footprint_add(&f,cbegin,cend);
#endif
    bounded=bounded && fx_z63_footprint_window(&f,(uintptr_t)FX_PORT_DDR_MIN,(uintptr_t)FX_PORT_DDR_MAX);
    if(bounded) {
        uint32_t base=1u+f.g1_count+f.m2_count;
        for(uint32_t tables=base+1u;tables<=FX_Z63_TABLES;) {
            FxExecLayout p;
            FxResult r=fx_exec_layout_stacks_tables((uint32_t)sizeof(FxZ63ModuleSession),
                package,image,EXCHANGE,0u,stacks,tables,&p);
            if(r!=FX_OK)return r;
            /* Maximum 2 MiB blocks touched by a page-aligned range of p.bytes. */
            uint32_t spans=(p.bytes+2093055u)/2097152u+1u;
            uint32_t want=base+spans;
            if(want==tables){*layout=p;return FX_OK;}
            tables=want;
        }
        return FX_BUDGET;
    }
    return fx_exec_layout_stacks((uint32_t)sizeof(FxZ63ModuleSession),package,image,EXCHANGE,0u,stacks,layout);
}
FxResult fx_z63_session_init(void *allocation,uint32_t bytes,uint32_t package,uint32_t image,
                             FxZ63ModuleSession **out,FxZ63SessionBuffers *buffers) {
    return fx_z63_session_init_stacks(allocation,bytes,package,image,
        (FxModuleStacks){FX_MODULE_STACK_DEFAULT,FX_MODULE_STACK_DEFAULT},out,buffers);
}
FxResult fx_z63_session_init_stacks(void *allocation,uint32_t bytes,uint32_t package,uint32_t image,
                             FxModuleStacks stacks,FxZ63ModuleSession **out,FxZ63SessionBuffers *buffers) {
    FxExecLayout layout;FxResult planned=fx_z63_session_layout_stacks(package,image,stacks,&layout);
    if(planned!=FX_OK)return planned;
    if(!allocation || !out || *out || !buffers || bytes<layout.bytes+4096u || bytes>layout.bytes+8192u ||
       (uintptr_t)allocation<FX_PORT_DDR_MIN ||
       (uintptr_t)allocation>FX_PORT_DDR_MAX-bytes ||
       overlaps((uintptr_t)allocation,bytes,(uintptr_t)out,sizeof(*out)) ||
       overlaps((uintptr_t)allocation,bytes,(uintptr_t)buffers,sizeof(*buffers)) ||
       overlaps((uintptr_t)out,sizeof(*out),(uintptr_t)buffers,sizeof(*buffers)))return FX_ARGUMENT;
    uintptr_t base=align((uintptr_t)allocation),end=base+layout.bytes;
    if(end>(uintptr_t)allocation+bytes)return FX_BOUNDS;
    FxZ63ModuleSession *s=(FxZ63ModuleSession *)base;
    if(s->exec.diagnostics.magic==0x465a3653u && s->exec.diagnostics.version==1u)return FX_BUSY;
    memset(s,0,sizeof(*s));s->base=base;s->end=end;s->layout=layout;
    s->private_tables=(uint64_t (*)[512])(base+layout.private_tables);
    s->user_tables=(uint64_t (*)[512])(base+layout.user_tables);
    s->native_stack=(uint8_t *)(base+layout.native_stack);s->api=(uint8_t *)(base+layout.api);
    s->exchange=(uint8_t *)(base+layout.exchange);s->user_stack=(uint8_t *)(base+layout.user_stack);
    s->image=(uint8_t *)(base+layout.image);
    memset(s->api,0,4096u);memset(s->exchange,0,EXCHANGE);
    s->exec.diagnostics.magic=0x465a3653u;s->exec.diagnostics.version=1u;
    *buffers=(FxZ63SessionBuffers){s->api,s->exchange,s->native_stack,EXCHANGE,layout.native_stack_bytes,&s->stage.loader.module,s->image,layout.image_bytes};
    *out=s;return FX_OK;
}
static FxResult map_z63_images(FxZ63AddressSpace *space,uintptr_t trampoline) {
    FxResult r=FX_OK;
#ifdef FX_CARD_PORT_INPUTS
    FxImageBounds b={0};
    fx_core_image_bounds(&b);
    if(b.core_rx_end<=b.core_rx_begin || b.port_rx_end<=b.port_rx_begin)return FX_CAPABILITY;
    if(trampoline && ((trampoline&4095u) || trampoline<b.port_rx_begin || trampoline>b.port_rx_end-4096u))
        return FX_CAPABILITY;
    for(uintptr_t va=b.core_rx_begin;va<b.core_rx_end;va+=4096u) {
        r=fx_z63_space_map_resolved(space,va,4096u,FX_Z63_MAP_READ|FX_Z63_MAP_EXECUTE,resolve_page);
        if(r!=FX_OK)return r;
    }
    if(b.core_rw_end>b.core_rw_begin) {
        r=fx_z63_space_map_resolved(space,b.core_rw_begin,(uint32_t)(b.core_rw_end-b.core_rw_begin),
                                   FX_Z63_MAP_READ|FX_Z63_MAP_WRITE,resolve_page);
        if(r!=FX_OK)return r;
    }
    for(uintptr_t va=b.port_rx_begin;va<b.port_rx_end;va+=4096u) {
        uint32_t flags=FX_Z63_MAP_READ|FX_Z63_MAP_EXECUTE;
        if(trampoline && va==trampoline)flags|=FX_Z63_MAP_USER;
        r=fx_z63_space_map_resolved(space,va,4096u,flags,resolve_page);
        if(r!=FX_OK)return r;
    }
    if(b.port_rw_end>b.port_rw_begin) {
        r=fx_z63_space_map_resolved(space,b.port_rw_begin,(uint32_t)(b.port_rw_end-b.port_rw_begin),
                                   FX_Z63_MAP_READ|FX_Z63_MAP_WRITE,resolve_page);
        if(r!=FX_OK)return r;
    }
    return FX_OK;
#else
    uintptr_t cbegin=code_begin(),cend=code_end();
    if(cend<=cbegin)return FX_CAPABILITY;
    if(trampoline && ((trampoline&4095u) || trampoline<cbegin || trampoline>cend-4096u))return FX_CAPABILITY;
    for(uintptr_t va=cbegin;va<cend;va+=4096u) {
        uint32_t flags=FX_Z63_MAP_READ|FX_Z63_MAP_EXECUTE;
        if(trampoline && va==trampoline)flags|=FX_Z63_MAP_USER;
        r=fx_z63_space_map_resolved(space,va,4096u,flags,resolve_page);
        if(r!=FX_OK)return r;
    }
    return FX_OK;
#endif
}
static FxResult user_view(FxZ63ModuleSession *s) {
    FxResult r=fx_z63_space_init(&s->user_space,s->user_tables,s->layout.tables,s,identity);
    if(r!=FX_OK)return r;
    uintptr_t trampoline=(uintptr_t)fx_z63_user_return;
    if(trampoline&4095u)return FX_CAPABILITY;
    for(uintptr_t va=s->base;va<s->end;va+=4096u) {
        uint32_t flags=FX_Z63_MAP_READ|FX_Z63_MAP_WRITE;
        if(va==(uintptr_t)s->native_stack-4096u ||
           va==(uintptr_t)s->user_stack-4096u ||
           va==(uintptr_t)s->user_stack+s->layout.user_stack_bytes)continue;
        if(va==(uintptr_t)s->api)flags=FX_Z63_MAP_READ|FX_Z63_MAP_USER;
        else if((va>=(uintptr_t)s->exchange && va<(uintptr_t)s->exchange+EXCHANGE) ||
                (va>=(uintptr_t)s->user_stack && va<(uintptr_t)s->user_stack+s->layout.user_stack_bytes))flags|=FX_Z63_MAP_USER;
        else if(va>=(uintptr_t)s->image && va<(uintptr_t)s->image+s->layout.image_bytes) {
            uint64_t pte=s->arena.expected[(va-(uintptr_t)s->image)/4096u];if(!pte)continue;
            flags=FX_Z63_MAP_READ|FX_Z63_MAP_USER;
            if(!(pte&(UINT64_C(1)<<7)))flags|=FX_Z63_MAP_WRITE;
            if(!(pte&FX_EXEC_PXN))flags|=FX_Z63_MAP_EXECUTE;
        }
        r=fx_z63_space_map(&s->user_space,va,4096u,flags);if(r!=FX_OK)return r;
    }
    r=map_z63_images(&s->user_space,trampoline);
    if(r!=FX_OK)return r;
    return fx_z63_space_seal(&s->user_space,&s->user_root);
}
static int operation(FxZ63ExecContext *context) {
    FxZ63ModuleSession *s=(FxZ63ModuleSession *)context;FxResult r;
    if(s->operation==0u) {
        r=fx_exec_bind(&s->arena,(uintptr_t)s->image,(uintptr_t)s->image,s->layout.image_bytes,s->image_leaf,
            (FxExecStorage){(uint64_t *)(s->base+s->layout.expected),(uint64_t *)(s->base+s->layout.staging),s->layout.image_bytes/4096u});
        if(r==FX_OK)r=fx_loader_activate_mapped(&s->stage.loader,&s->arena,now());
        if(r==FX_OK)r=user_view(s);
        if(r==FX_OK)r=fx_execution_idle(&s->stage.loader.runtime,now());
        return (int)r;
    }
    uint64_t clock=now();if(clock==UINT64_MAX)return FX_CAPABILITY;
    if(clock>=s->deadline)return FX_TIMEOUT;
    r=fx_exec_live(&s->arena);if(r!=FX_OK)return (int)r;
    r=fx_heartbeat(&s->stage.loader.runtime,clock);if(r!=FX_OK)return (int)r;
    s->module_result=fx_z63_user_call((uintptr_t)s->image+s->stage.loader.module.entry_offset,
        s->api,s->user_root,(uintptr_t)s->user_stack+s->layout.user_stack_bytes,&s->exec);
    if(s->exec.continuation[34])return FX_INTERRUPTED;
    clock=now();
    r=fx_release(&s->stage.loader.runtime,s->lease,clock);
    if(r==FX_OK)r=fx_execution_idle(&s->stage.loader.runtime,clock);
    return (int)r;
}
static int worker_stack(const FxZ63ModuleSession *s) {
    uintptr_t sp;__asm__ volatile("mov %0,sp":"=r"(sp));
    /* The private view contains only this owned native stack. Check while
     * the original tables are active, before entering the architectural gate.
     * Reserve room for nested plan/walk/exception frames, not just the SP. */
    return !(sp&15u) && sp>=(uintptr_t)s->native_stack+16384u &&
           sp<=(uintptr_t)s->native_stack+s->layout.native_stack_bytes;
}
static void *load_allocate(void *context,uint32_t bytes) {
    /* The original Heap pool (index 1) holds temporary, non-executable file
     * bytes. Retained sessions/images keep the separate General pool. */
    (void)context;return FN(UINT64_C(0x40d32d00),void *(*)(uint32_t,uint32_t))(bytes,1u);
}
static void load_release(void *context,void *data) {
    (void)context;FN(UINT64_C(0x40d32d40),void (*)(void *))(data);
}
FxResult fx_z63_session_load(FxZ63ModuleSession *s,const char *native_path,const char *logical_path,
                           uint32_t bytes,const uint8_t *digest,uint64_t caps) {
    if(!s || s->closed || s->busy || s->phase!=EMPTY)return FX_STATE;
    if(!worker_stack(s))return fail(s,FX_CAPABILITY);
    s->busy=1u;uint64_t clock=now();
    FxResult r=clock==UINT64_MAX?FX_CAPABILITY:fx_module_load_buffer_open(&s->load_buffer,
        (FxIndexMemory){0,load_allocate,load_release},s->layout.package_bytes);
    if(r==FX_OK)r=fx_z63_module_stage(&s->stage,native_path,logical_path,bytes,digest,caps,
        s->load_buffer.data,s->load_buffer.bytes,s->load_buffer.data,s->layout.package_bytes,s->image,s->layout.image_bytes,clock);
    FxResult cleanup=fx_module_load_buffer_finish(&s->load_buffer,&s->stage.file,&s->stage.loader.card,r);
    if(r==FX_OK)r=cleanup;
    if(r==FX_OK)r=fx_loader_source_released(&s->stage.loader);
    if(r==FX_OK && (s->stage.loader.module.stacks.native_bytes!=s->layout.native_stack_bytes ||
                   s->stage.loader.module.stacks.user_bytes!=s->layout.user_stack_bytes))r=FX_INTEGRITY;
    if(r==FX_OK)r=fx_z63_space_init(&s->private_space,s->private_tables,s->layout.tables,s,identity);
    if(r==FX_OK)r=fx_z63_space_map(&s->private_space,s->base,(uint32_t)((uintptr_t)s->native_stack-4096u-s->base),FX_Z63_MAP_READ|FX_Z63_MAP_WRITE);
    if(r==FX_OK)r=fx_z63_space_map(&s->private_space,(uintptr_t)s->native_stack,(uint32_t)(s->end-(uintptr_t)s->native_stack),FX_Z63_MAP_READ|FX_Z63_MAP_WRITE);
    if(r==FX_OK)r=map_z63_images(&s->private_space,0u);
    if(r==FX_OK) {s->image_leaf=image_leaf(s);if(!s->image_leaf)r=FX_CAPABILITY;}
    if(r==FX_OK)r=fx_z63_space_seal(&s->private_space,&s->private_root);
    s->exec.simd_enabled=(((s->stage.loader.module.required_capabilities|s->stage.loader.module.optional_capabilities)&caps&FX_SDK_SIMD)!=0u)?1u:0u;
    if(r==FX_OK){s->phase=STAGED;s->operation=0u;r=fx_z63_exec_call(&s->exec,s->private_root,operation);}
    if(r==FX_OK && !s->exec.diagnostics.faults)s->phase=READY;else r=fail(s,r==FX_OK?FX_INTEGRITY:r);
    s->busy=0u;return r;
}
static FxResult session_invoke_ex(FxZ63ModuleSession *s,uint32_t budget,uint64_t grace_deadline,int has_grace,int *result) {
    if(!s || !result || (!has_grace && (!budget || budget>FX_MODULE_BUDGET_MAX)))return FX_ARGUMENT;
    *result=0;if(s->closed || s->busy || s->phase!=READY)return FX_STATE;
    if(!worker_stack(s))return fail(s,FX_CAPABILITY);
    const FxModuleServices *api=(const FxModuleServices *)s->api;
    if(api->abi!=FX_ABI || api->bytes<sizeof(*api) || api->bytes>4096u || api->context || api->log)return fail(s,FX_ARGUMENT);
    uint64_t clock=now();if(clock==UINT64_MAX || (!has_grace && clock>UINT64_MAX-budget))return fail(s,FX_CAPABILITY);
    if(has_grace && clock>=grace_deadline)return FX_TIMEOUT;
    s->busy=1u;FxResult r=FX_OK;
    int acquired=0,op_entered=0;
    if(!s->exec.continuation[34]) {
        r=fx_execution_resume(&s->stage.loader.runtime,clock);
        if(r==FX_OK){r=fx_acquire(&s->stage.loader.runtime,s->stage.loader.runtime.generation,clock,&s->lease);acquired=(r==FX_OK);}
        s->deadline=has_grace?grace_deadline:clock+budget;
    } else if(has_grace) {
        s->deadline=grace_deadline;
    }
    s->operation=1u;
    if(r==FX_OK){op_entered=1;r=fx_z63_exec_call(&s->exec,s->private_root,operation);}
    if(r==FX_OK && s->exec.diagnostics.faults)r=FX_INTEGRITY;
    if(r==FX_OK)*result=s->module_result;
    else if(has_grace && op_entered && r==FX_TIMEOUT && s->stage.loader.runtime.phase!=FX_PANIC) {
        if(acquired && !s->exec.continuation[34]) {
            uint64_t rel_clock=now();
            FxResult cr=rel_clock==UINT64_MAX?FX_CAPABILITY:fx_release(&s->stage.loader.runtime,s->lease,rel_clock);
            if(cr==FX_OK)cr=fx_execution_idle(&s->stage.loader.runtime,rel_clock);
            if(cr!=FX_OK)r=fail(s,cr);
        }
    } else if(r!=FX_INTERRUPTED)r=fail(s,r);
    s->busy=0u;return r;
}
FxResult fx_z63_session_invoke(FxZ63ModuleSession *s,uint32_t budget,int *result) {
    return session_invoke_ex(s,budget,0u,0,result);
}
FxResult fx_z63_session_invoke_grace(FxZ63ModuleSession *s,uint64_t deadline_ms,int *result) {
    return session_invoke_ex(s,0u,deadline_ms,1,result);
}
int fx_z63_session_pending(const FxZ63ModuleSession *s){return s && s->exec.continuation[34]!=0;}
FxResult fx_z63_session_close(FxZ63ModuleSession *s) {
    if(!s)return FX_ARGUMENT;
    if(s->busy)return FX_BUSY;
    s->closed=1u;s->retained=1u;if(s->phase!=FAILED)s->phase=CLOSED;
    return FX_OK; /* Admission closed; native services/DMA still require their own stop ACK. */
}
const uint32_t fx_native_load_buffer_metadata[]={0x46584c42u,1u,
    offsetof(FxZ63ModuleSession,load_buffer),offsetof(FxModuleLoadBuffer,data),offsetof(FxModuleLoadBuffer,bytes),
    offsetof(FxModuleLoadBuffer,peak),offsetof(FxModuleLoadBuffer,released_bytes),offsetof(FxModuleLoadBuffer,releases),
    offsetof(FxModuleLoadBuffer,retained),offsetof(FxZ63ModuleSession,layout)+offsetof(FxExecLayout,bytes),
    offsetof(FxZ63ModuleSession,layout)+offsetof(FxExecLayout,package_bytes),sizeof(FxModuleLoadBuffer),
    offsetof(FxZ63ModuleSession,stage)+offsetof(FxZ63ModuleStage,loader)+offsetof(FxLoader,runtime)+offsetof(FxRuntime,reserved_bytes),
    offsetof(FxZ63ModuleSession,stage)+offsetof(FxZ63ModuleStage,loader)+offsetof(FxLoader,source_reserved),
    offsetof(FxZ63ModuleSession,stage)+offsetof(FxZ63ModuleStage,loader)+offsetof(FxLoader,card)+offsetof(FxCardReceipt,verified)};
const FxZ63ExecDiagnostics *fx_z63_session_diagnostics(const FxZ63ModuleSession *s){return s?&s->exec.diagnostics:0;}
