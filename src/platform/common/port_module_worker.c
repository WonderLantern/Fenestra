#include "port_worker.h"
#include "fenestra_memory.h"
#include "fenestra_platform.h"
#include "fenestra_native_ui_callbacks.h"
#include "fenestra_resources.h"
#include "fenestra_extensions.h"
#include "fenestra_worker_wait.h"
#include "fenestra_worker_pace.h"
#include "fenestra_native_scene.h"
#include "port_hal.h"
#include "fenestra_port_card_shim.h"
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
#include "fenestra_core_port.h"
#endif
#include <stdatomic.h>
extern const uint8_t __fx_core_code_begin[],__fx_core_code_end[];
#define MAGIC UINT32_C(0x46504d57)
struct FxPortModuleWorker {
    uint32_t magic;_Atomic uint32_t phase,error,shutdown,action;
    FxPortTaskScope task;FxPortModuleSession *session;FxPortSessionBuffers buffers;
    FxDiscoveredModule entry;FxServiceOwner service;
    char native_path[96],logical_path[80];uint64_t next_due,stop_deadline;
    int32_t module_result;
    uint32_t return_valid;
    FxWorkerWait wait;uint64_t tick_due;FxWorkerPace pace;
    uint32_t stop_notified,stop_steps;uint64_t stop_grace_deadline;
    FxWorkerWait *ready_wait;
    uint8_t *preloaded;uint32_t preloaded_capacity;FxIndexMemory preloaded_mem;
};
const uint32_t fx_native_load_owner_metadata[]={0x46584c4fu,1u,offsetof(FxPortModuleWorker,session)};
static uint64_t clock_ms(void) {
#if defined(__aarch64__)
    uint64_t n,hz;__asm__ volatile("mrs %0,cntpct_el0; mrs %1,cntfrq_el0":"=r"(n),"=r"(hz));
    return hz && hz<=UINT32_MAX?n/hz*1000u+n%hz*1000u/hz:UINT64_MAX;
#else
    return 1000u;
#endif
}
static int native_ram(const void *p,uint32_t n) {
    const FxPortBoardProfile *b=fx_port_board();
    uintptr_t a=(uintptr_t)p;
    return b && p && !(a&7u) && a>=b->ddr_min && a<=b->ddr_max-n;
}
static int overlap(const void *a,uint32_t an,const void *b,uint32_t bn) {
    return (uintptr_t)a<(uintptr_t)b+bn && (uintptr_t)b<(uintptr_t)a+an;
}
static int callback(uintptr_t a){
    if(a&3u)return 0;
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    FxImageBounds b={0};
    fx_core_image_bounds(&b);
    return (a>=b.port_rx_begin && a<b.port_rx_end) || (a>=b.core_rx_begin && a<b.core_rx_end);
#else
    return a>=(uintptr_t)__fx_core_code_begin && a<(uintptr_t)__fx_core_code_end;
#endif
}
static void drop_preloaded(FxPortModuleWorker *w) {
    if(w && w->preloaded) {
        uint8_t *buf=w->preloaded;FxIndexMemory mem=w->preloaded_mem;
        w->preloaded=0;w->preloaded_capacity=0u;
        if(mem.release)mem.release(mem.context,buf);
    }
}
static void fault_worker(FxPortModuleWorker *w,FxResult result) {
    drop_preloaded(w);
    if(atomic_load_explicit(&w->phase,memory_order_acquire)==FX_PORT_WORKER_FAULT)return;
    if(result==FX_OK)result=FX_INTEGRITY;
    uint32_t zero=0u;atomic_compare_exchange_strong(&w->error,&zero,(uint32_t)result);
    atomic_store_explicit(&w->shutdown,1u,memory_order_release);
    /* The architecture gate has already restored original tables/context.
     * Close native hardware admission before recording the public phase. */
    fx_service_fault(&w->service);(void)fx_port_session_close(w->session);
    atomic_store_explicit(&w->phase,FX_PORT_WORKER_FAULT,memory_order_release);
    if(w->ready_wait)fx_worker_wait_signal(w->ready_wait);
}
static void park(FxPortModuleWorker *w,uint64_t ticket,uint32_t ticks) {
    uint32_t expired=0u;FxResult r=fx_worker_wait_step(&w->wait,ticket,ticks,&expired);
    if(r!=FX_OK)(void)fx_port_task_delay_ticks(ticks==UINT32_MAX?100u:ticks>1000u?1000u:ticks);
}
static uint32_t worker_period_ms(const FxPortModuleWorker *w,const FxPlatformOwner *owner) {
    uint32_t live=owner?atomic_load_explicit(&owner->period_ms,memory_order_acquire):0u;
    return live?live:(w->entry.period_ms?w->entry.period_ms:FX_MODULE_PERIOD_DEFAULT);
}
static uint32_t worker_budget_ms(const FxPortModuleWorker *w,const FxPlatformOwner *owner) {
    uint32_t live=owner?atomic_load_explicit(&owner->budget_ms,memory_order_acquire):0u;
    return live?live:(w->entry.budget_ms?w->entry.budget_ms:FX_MODULE_BUDGET_DEFAULT);
}
static int worker_init_session(FxPortModuleWorker *w,FxPlatformOwner *platform) {
    if(platform->accounting) {
        FxPortServices *services=w->service.backend.context;
        FxResult account=fx_port_session_account(w->session,&services->accounting.source);
        if(account!=FX_OK){fault_worker(w,account);return 0;}
    }
    (void)fx_worker_wait_profile(&w->wait,platform->platform);
    FxResult r=fx_worker_wait_bind(platform,&w->wait);
    if(r!=FX_OK){fault_worker(w,r);return 0;}
    r=fx_port_session_file_observer(w->session,fx_capacity_file_observer(platform->capacity));
    if(r!=FX_OK){fault_worker(w,r);return 0;}
    if(w->preloaded) {
        uint8_t *buf=w->preloaded;uint32_t cap=w->preloaded_capacity;FxIndexMemory mem=w->preloaded_mem;
        w->preloaded=0;w->preloaded_capacity=0u;
        r=fx_port_session_load_preloaded(w->session,w->native_path,w->logical_path,w->entry.bytes,
                                         w->entry.preflight_only?NULL:w->entry.digest,w->service.capabilities,
                                         buf,cap,mem);
    } else {
        r=fx_port_session_load(w->session,w->native_path,w->logical_path,w->entry.bytes,
                               w->entry.preflight_only?NULL:w->entry.digest,w->service.capabilities);
    }
    if(r==FX_OK && w->buffers.module->entry_abi!=FX_MODULE_ENTRY_SERVICES)r=FX_CAPABILITY;
    if(r==FX_OK)r=fx_platform_bind_module(platform,w->buffers.module,w->buffers.image,w->buffers.image_bytes);
    if(r!=FX_OK)fault_worker(w,r);
    else if(fx_service_event(&w->service,FX_EVENT_INIT,0u)!=FX_OK)fault_worker(w,FX_BUSY);
    else {
        w->next_due=clock_ms();w->tick_due=w->next_due;
        atomic_store_explicit(&w->phase,FX_PORT_WORKER_ACTIVE,memory_order_release);
        if(w->ready_wait)fx_worker_wait_signal(w->ready_wait);
    }
    return 1;
}
static int worker_stop_grace_step(FxPortModuleWorker *w,uint32_t cur_phase,uint64_t now) {
    /* SL-18 + R15-05: Deliver bounded priority FX_EVENT_STOP graceful shutdown
     * notice before closing services (retrying enqueue if ever non-OK). */
    if((cur_phase!=FX_PORT_WORKER_ACTIVE && cur_phase!=FX_PORT_WORKER_STOPPING) ||
       w->stop_notified>=2u || !w->service.active || w->service.fault)return 0;
    if(!w->stop_notified) {
        if(fx_service_event(&w->service,FX_EVENT_STOP,0u)!=FX_OK) {
            (void)fx_port_task_delay_ticks(1u);
            return 1;
        }
        w->stop_notified=1u;w->stop_steps=0u;w->stop_grace_deadline=now+200u;
        if(!fx_port_session_pending(w->session) && w->buffers.exchange)
            memset(&((FxServiceExchange *)w->buffers.exchange)->reply,0,sizeof(FxServiceReply));
    }
    if(w->stop_steps>=16u || now>=w->stop_grace_deadline){w->stop_notified=2u;return 0;}
    FxServiceModule *api=w->buffers.api;
    FxServiceExchange *exchange=w->buffers.exchange;
    if(!fx_port_session_pending(w->session)) {
        ++w->stop_steps;
        memset(api,0,sizeof(*api));api->base.abi=FX_ABI;api->base.bytes=sizeof(*api);
        api->service_abi=FX_SERVICE_ABI;api->owner=w->service.owner;
        api->generation=w->service.generation;api->capabilities=w->service.capabilities;
        api->time_ms=now;api->exchange=exchange;api->event=FX_EVENT_STOP;
    }
    uint32_t prev_seq=w->service.last_sequence;
    int stop_res=0;FxResult r=fx_port_session_invoke_grace(w->session,w->stop_grace_deadline,&stop_res);
    if(r==FX_OK) {
        if(stop_res){fault_worker(w,FX_INTEGRITY);return 1;}
        FxServiceRequest req;fx_ram_copy(&req,&exchange->request,sizeof(req));
        if(req.sequence && req.sequence!=prev_seq) {
            FxServiceReply rep;fx_ram_zero(&rep,sizeof(rep));
            w->service.time_ms=now;
            (void)fx_service_dispatch(&w->service,&req,&rep);
            fx_ram_copy(&exchange->reply,&rep,sizeof(rep));
            if((rep.result==FX_OK && req.operation==FX_S_LIFECYCLE && req.arg[0]==FX_LIFE_FINISH) ||
               (req.operation==FX_S_EVENT && rep.result==FX_EMPTY && w->service.events_count==0u))
                w->stop_notified=2u;
            if(w->service.fault){fault_worker(w,FX_INTEGRITY);return 1;}
        }
    } else if(r==FX_TIMEOUT){w->stop_notified=2u;}
    else if(r!=FX_INTERRUPTED){fault_worker(w,r);return 1;}
    if(w->stop_notified<2u){(void)fx_port_task_delay_ticks(1u);return 1;}
    return 0;
}
static void drain_scene_bounded(FxPlatformOwner *owner) {
    for(uint32_t k=0u;k<200u && fx_native_scene_needs_poll(owner);++k) {
        fx_native_scene_poll(owner);
        (void)fx_port_task_delay_ticks(1u);
    }
    fx_native_scene_poll(owner);
}
static int worker_step_shutdown(FxPortModuleWorker *w,FxPlatformOwner *owner,uint32_t auto_reclaim) {
    w->wait.armed=0u;w->wait.resumed=0u;w->wait.timed_out=0u;
    uint32_t cur_phase=atomic_load_explicit(&w->phase,memory_order_acquire);
    atomic_store_explicit(&w->phase,FX_PORT_WORKER_STOPPING,memory_order_release);
    uint64_t now=clock_ms();
    if(now==UINT64_MAX || now>UINT64_MAX-2000u){fault_worker(w,FX_CAPABILITY);return 0;}
    if(!w->stop_deadline)w->stop_deadline=now+2000u;
    if(now>=w->stop_deadline){fault_worker(w,FX_TIMEOUT);return 0;}
    if(worker_stop_grace_step(w,cur_phase,now))return 0;
    FxResult r=fx_service_stop(&w->service);
    if(r==FX_OK) {
        (void)fx_port_session_close(w->session);
        atomic_store_explicit(&w->phase,FX_PORT_WORKER_QUIESCED,memory_order_release);
        if(w->ready_wait)fx_worker_wait_signal(w->ready_wait);
        if(auto_reclaim){drain_scene_bounded(owner);return 1;}
        for(;;) {
            fx_native_scene_poll(owner);
            park(w,fx_worker_wait_ticket(&w->wait),fx_native_scene_needs_poll(owner)?1u:UINT32_MAX);
        }
    }
    if(r!=FX_BUSY)fault_worker(w,r);
    else if(fx_port_task_delay_ticks(1u)!=FX_OK)fault_worker(w,FX_IO);
    return 0;
}
static uint32_t worker_step_invoke(FxPortModuleWorker *w,FxPlatformOwner *owner,uint64_t now,uint32_t period_ms,uint32_t budget_ms) {
    int pending=fx_port_session_pending(w->session);
    if(!pending && !w->wait.resumed && now<w->next_due)return FX_WORKER_POLL;
    FxServiceModule *api=w->buffers.api;
    FxServiceExchange *exchange=w->buffers.exchange;
    if(!pending) {
        w->wait.resumed=0u;
        uint32_t action=atomic_load_explicit(&w->action,memory_order_acquire);
        if(action && fx_service_event(&w->service,FX_EVENT_ACTION,action)==FX_OK)
            (void)atomic_compare_exchange_strong(&w->action,&action,0u);
        memset(api,0,sizeof(*api));api->base.abi=FX_ABI;api->base.bytes=sizeof(*api);
        if(now>=w->tick_due){fx_platform_pulse(owner,now);w->tick_due=now+period_ms;}
        api->service_abi=FX_SERVICE_ABI;api->owner=w->service.owner;
        api->generation=w->service.generation;api->capabilities=w->service.capabilities;
        api->time_ms=now;api->exchange=exchange;api->event=FX_EVENT_TICK;
    }
    w->module_result=INT32_MIN;w->return_valid=0u;
    int result=0;FxResult r=fx_port_session_invoke(w->session,budget_ms,&result);
    if(r==FX_OK) {
        w->module_result=result;w->return_valid=1u;
        if(result){fault_worker(w,FX_INTEGRITY);return FX_WORKER_CONTINUE;}
        /* Neither request pointers nor a native callback can be supplied by EL0.
         * Copy only after its complete return. */
        FxServiceRequest request;fx_ram_copy(&request,&exchange->request,sizeof(request));
        FxServiceReply reply;fx_ram_zero(&reply,sizeof(reply));
        w->service.time_ms=now;
        uint64_t previous=w->service.last_sequence;
        (void)fx_service_dispatch(&w->service,&request,&reply);
        uint32_t pacing=fx_worker_pace_reply(&w->pace,previous,request.sequence,&reply);
        fx_ram_copy(&exchange->reply,&reply,sizeof(reply));
        if(reply.result==FX_OK && request.operation==FX_S_LIFECYCLE && request.arg[0]==FX_LIFE_FINISH)
            atomic_store_explicit(&w->phase,FX_PORT_WORKER_FINISHED,memory_order_release);
        if(w->service.fault){fault_worker(w,FX_INTEGRITY);return FX_WORKER_CONTINUE;}
        w->next_due=pacing==FX_WORKER_POLL?now+worker_period_ms(w,owner):now;
        return pacing;
    }
    if(r!=FX_INTERRUPTED){fault_worker(w,r);return FX_WORKER_CONTINUE;}
    return FX_WORKER_POLL;
}
static int finish_reclaim_stop(FxPortModuleWorker *w,FxPlatformOwner *owner) {
    if(fx_port_owner_has_persistent_state(owner) || fx_native_scene_needs_poll(owner)) {
        /* Keep persistent .nor overlays, hooks, bindings, extensions, UI, or
         * scene layers live until camera shutdown; still close the EL0 session
         * and unbind worker/image pointers so worker+session RAM is reclaimed 100%. */
        (void)fx_port_session_close(w->session);
        fx_port_owner_unbind_worker(owner);
        drain_scene_bounded(owner);
        if(w->ready_wait)fx_worker_wait_signal(w->ready_wait);
        return 1;
    }
    for(uint32_t tries=0u;tries<200u;++tries) {
        FxResult r=fx_service_stop(&w->service);
        if(r==FX_OK) {
            (void)fx_port_session_close(w->session);
            drain_scene_bounded(owner);
            if(w->ready_wait)fx_worker_wait_signal(w->ready_wait);
            return 1;
        }
        if(r!=FX_BUSY){fault_worker(w,r);return 0;}
        if(fx_port_task_delay_ticks(1u)!=FX_OK){fault_worker(w,FX_IO);return 0;}
    }
    fault_worker(w,FX_TIMEOUT);
    return 0;
}
void fx_port_worker_run_inline(FxPortModuleWorker *w,uint32_t auto_reclaim) {
    if(!w || w->magic!=MAGIC)return;
    FxPlatformOwner *platform=&((FxPortServices *)w->service.backend.context)->platform;
    if(!worker_init_session(w,platform)) {
        if(auto_reclaim) {
            for(uint32_t k=0u;k<200u && __atomic_load_n(&w->service.stop_state,__ATOMIC_ACQUIRE)==FX_SERVICE_STOP_FAULT_PENDING;++k) {
                fx_service_fault_poll(&w->service);(void)fx_port_task_delay_ticks(1u);
            }
            drain_scene_bounded(platform);
        }
        return;
    }
    for(;;) {
        uint64_t loop_ticket=fx_worker_wait_ticket(&w->wait);
        if(atomic_load_explicit(&platform->extensions,memory_order_acquire))fx_extensions_pulse(platform,clock_ms());
        fx_service_fault_poll(&w->service);
        FxPlatformOwner *owner=&((FxPortServices *)w->service.backend.context)->platform;
        fx_native_scene_poll(owner);
        if(atomic_load_explicit(&owner->phase,memory_order_acquire)==FX_OWNER_FAULT && atomic_load(&w->phase)!=FX_PORT_WORKER_FAULT) {
            uint32_t err=atomic_load_explicit(&owner->first_error,memory_order_acquire);
            if(!err){(void)fx_port_task_delay_ticks(1u);err=atomic_load_explicit(&owner->first_error,memory_order_acquire);}
            fault_worker(w,err?(FxResult)err:FX_INTEGRITY);
        }
        if(atomic_load_explicit(&w->phase,memory_order_acquire)==FX_PORT_WORKER_FAULT) {
            w->wait.armed=0u;
            if(__atomic_load_n(&w->service.stop_state,__ATOMIC_ACQUIRE)==FX_SERVICE_STOP_FAULT_PENDING)(void)fx_port_task_delay_ticks(auto_reclaim?1u:100u);
            else if(auto_reclaim){drain_scene_bounded(owner);return;}
            else park(w,loop_ticket,fx_native_scene_needs_poll(owner)?1u:UINT32_MAX);
            continue;
        }
        if(atomic_load_explicit(&w->shutdown,memory_order_acquire)){if(worker_step_shutdown(w,owner,auto_reclaim))return;continue;}
        uint64_t now=clock_ms();
        uint32_t period_ms=worker_period_ms(w,owner);
        uint32_t budget_ms=worker_budget_ms(w,owner);
        if(atomic_load_explicit(&w->phase,memory_order_acquire)==FX_PORT_WORKER_FINISHED) {
            w->wait.armed=0u;
            if(auto_reclaim){if(finish_reclaim_stop(w,owner))return;continue;}
            park(w,loop_ticket,fx_native_scene_needs_poll(owner)?1u:UINT32_MAX);continue;
        }
        if(w->wait.armed) {
            uint32_t tick=atomic_load_explicit(&owner->tick_subscriptions,memory_order_acquire);
            if(tick && now>=w->tick_due){fx_platform_pulse(owner,now);w->tick_due=now+period_ms;}
            (void)fx_worker_wait_continue(&w->wait,tick || fx_native_scene_needs_poll(owner)?1u:0u,w->buffers.exchange?&((FxServiceExchange *)w->buffers.exchange)->reply:0,&w->service);
            continue;
        }
        if(now==UINT64_MAX || now>UINT64_MAX-period_ms){fault_worker(w,FX_CAPABILITY);continue;}
        uint32_t pacing=worker_step_invoke(w,owner,now,period_ms,budget_ms);
        if(w->wait.armed || atomic_load(&w->phase)==FX_PORT_WORKER_FINISHED || pacing==FX_WORKER_CONTINUE)continue;
        /* Preserve the legacy native-delay path; do not add flag create/clear/
         * wait calls to each tick of a periodic module such as an animation. */
        if(fx_port_task_delay_ticks(1u)!=FX_OK)fault_worker(w,FX_IO);
    }
}
static void run(void *context) { fx_port_worker_run_inline(context,0u); }
uint32_t fx_port_worker_bytes(void){return (uint32_t)sizeof(FxPortModuleWorker);}
static int worker_entry_valid(const FxDiscoveredModule *entry,uint32_t capabilities) {
    if(!entry || !entry->enabled || !fx_module_stacks_valid_v6(entry->stacks) ||
       entry->bytes<=128u || entry->bytes>FX_NATIVE_MODULE_PACKAGE_LIMIT ||
       !entry->image_bytes || entry->image_bytes>FX_NATIVE_MODULE_IMAGE_LIMIT)return 0;
    if(entry->period_ms<FX_MODULE_PERIOD_MIN || entry->period_ms>FX_MODULE_PERIOD_MAX ||
       !entry->budget_ms || entry->budget_ms>FX_MODULE_BUDGET_MAX ||
       (entry->required&~capabilities) || !fx_service_name(entry->file,sizeof(entry->file),1))return 0;
    return 1;
}
static int worker_args_valid(void *allocation,uint32_t bytes,void *session_allocation,uint32_t session_bytes,
                             const FxDiscoveredModule *entry,uint32_t owner,uint32_t generation,
                             FxServiceBackend backend,FxWorkerWait *ready_wait,FxPortModuleWorker **out) {
    if(!out || __atomic_load_n(out,__ATOMIC_ACQUIRE) || !owner || owner>65535u || !generation || !backend.call || !backend.stop ||
       !callback((uintptr_t)backend.call) || !callback((uintptr_t)backend.stop))return 0;
    if(!native_ram(allocation,bytes) || bytes<sizeof(FxPortModuleWorker) ||
       !native_ram(session_allocation,session_bytes) ||
       overlap(allocation,bytes,session_allocation,session_bytes))return 0;
    if(overlap(allocation,bytes,entry,sizeof(*entry)) || overlap(session_allocation,session_bytes,entry,sizeof(*entry)) ||
       overlap(allocation,bytes,out,sizeof(*out)) || overlap(session_allocation,session_bytes,out,sizeof(*out)))return 0;
    if(ready_wait && (overlap(allocation,bytes,ready_wait,sizeof(*ready_wait)) ||
                      overlap(session_allocation,session_bytes,ready_wait,sizeof(*ready_wait))))return 0;
    return 1;
}
FxResult fx_port_worker_init_pooled(void *allocation,uint32_t bytes,void *session_allocation,uint32_t session_bytes,
                                    const FxDiscoveredModule *entry,uint32_t owner,uint32_t generation,uint32_t capabilities,
                                    FxServiceBackend backend,FxWorkerWait *ready_wait,uint8_t *preloaded,
                                    uint32_t preloaded_capacity,FxIndexMemory preloaded_mem,FxPortModuleWorker **out) {
    if(!worker_entry_valid(entry,capabilities) ||
       !worker_args_valid(allocation,bytes,session_allocation,session_bytes,entry,owner,generation,backend,ready_wait,out) ||
       (preloaded && (!preloaded_mem.release || preloaded_capacity<entry->bytes ||
                      overlap(allocation,bytes,preloaded,preloaded_capacity) ||
                      overlap(session_allocation,session_bytes,preloaded,preloaded_capacity)))) {
        if(preloaded && preloaded_mem.release)preloaded_mem.release(preloaded_mem.context,preloaded);
        return FX_ARGUMENT;
    }
    uint32_t n=0;while(n<sizeof(entry->file) && entry->file[n])++n;
    if(n<5u || n>=sizeof(entry->file) || memcmp(entry->file+n-4u,".wlm",4u)) {
        if(preloaded && preloaded_mem.release)preloaded_mem.release(preloaded_mem.context,preloaded);
        return FX_ARGUMENT;
    }
    FxPortModuleWorker *w=allocation;
    if(w->magic==MAGIC) {
        if(preloaded && preloaded_mem.release)preloaded_mem.release(preloaded_mem.context,preloaded);
        return FX_BUSY;
    }
    memset(w,0,sizeof(*w));w->magic=MAGIC;w->entry=*entry;w->module_result=INT32_MIN;w->ready_wait=ready_wait;
    w->preloaded=preloaded;w->preloaded_capacity=preloaded_capacity;w->preloaded_mem=preloaded_mem;
    w->native_path[0]=fx_port_active_drive();
    memcpy(w->native_path+1u,":\\FENESTRA\\",11u);memcpy(w->native_path+12u,entry->file,n+1u);
    memcpy(w->logical_path,"FENESTRA/",9u);memcpy(w->logical_path+9u,entry->file,n+1u);
    (void)fx_worker_wait_init(&w->wait,0,entry->period_ms);
    fx_service_init(&w->service,owner,generation,capabilities,backend);
    w->service.wake_context=&w->wait;w->service.wake_callback=fx_worker_wait_signal;
    FxResult r=fx_port_session_init_stacks(session_allocation,session_bytes,entry->bytes,entry->image_bytes,entry->stacks,&w->session,&w->buffers);
    if(r!=FX_OK){fault_worker(w,r);return r;}
    atomic_store_explicit(&w->phase,FX_PORT_WORKER_LOADING,memory_order_release);__atomic_store_n(out,w,__ATOMIC_RELEASE);
    return FX_OK;
}
FxResult fx_port_worker_launch_standalone(FxPortModuleWorker *w) {
    if(!w || w->magic!=MAGIC)return FX_ARGUMENT;
    FxResult r=fx_port_task_start(&w->task,run,w,w->buffers.kernel_stack,w->buffers.stack_bytes);
    if(r!=FX_OK)fault_worker(w,r);
    return r;
}
FxResult fx_port_worker_start_preloaded(void *allocation,uint32_t bytes,void *session_allocation,uint32_t session_bytes,
                                        const FxDiscoveredModule *entry,uint32_t owner,uint32_t generation,uint32_t capabilities,
                                        FxServiceBackend backend,FxWorkerWait *ready_wait,uint8_t *preloaded,
                                        uint32_t preloaded_capacity,FxIndexMemory preloaded_mem,FxPortModuleWorker **out) {
    FxResult r=fx_port_worker_init_pooled(allocation,bytes,session_allocation,session_bytes,entry,owner,generation,
                                          capabilities,backend,ready_wait,preloaded,preloaded_capacity,preloaded_mem,out);
    if(r!=FX_OK)return r;
    return fx_port_worker_launch_standalone(__atomic_load_n(out,__ATOMIC_ACQUIRE));
}
void *fx_port_worker_stack_top(const FxPortModuleWorker *w) {
    return (w && w->magic==MAGIC && w->buffers.kernel_stack)
        ? (uint8_t *)w->buffers.kernel_stack+w->buffers.stack_bytes : 0;
}
void fx_port_worker_clear_magic(FxPortModuleWorker *w){if(w)w->magic=0u;}
FxResult fx_port_worker_start_wait(void *allocation,uint32_t bytes,void *session_allocation,uint32_t session_bytes,
                                   const FxDiscoveredModule *entry,uint32_t owner,uint32_t generation,uint32_t capabilities,
                                   FxServiceBackend backend,FxWorkerWait *ready_wait,FxPortModuleWorker **out) {
    return fx_port_worker_start_preloaded(allocation,bytes,session_allocation,session_bytes,entry,owner,generation,
                                          capabilities,backend,ready_wait,0,0u,(FxIndexMemory){0},out);
}
FxResult fx_port_worker_start(void *allocation,uint32_t bytes,void *session_allocation,uint32_t session_bytes,
                              const FxDiscoveredModule *entry,uint32_t owner,uint32_t generation,uint32_t capabilities,
                              FxServiceBackend backend,FxPortModuleWorker **out) {
    return fx_port_worker_start_wait(allocation,bytes,session_allocation,session_bytes,entry,owner,generation,capabilities,backend,0,out);
}
FxResult fx_port_worker_action(FxPortModuleWorker *w,uint32_t action) {
    if(!w || w->magic!=MAGIC || !action)return FX_ARGUMENT;
    if(atomic_load_explicit(&w->phase,memory_order_acquire)!=FX_PORT_WORKER_ACTIVE ||
       atomic_load_explicit(&w->shutdown,memory_order_acquire))return FX_STATE;
    uint32_t zero=0u;
    if(!atomic_compare_exchange_strong_explicit(&w->action,&zero,action,memory_order_release,memory_order_relaxed))return FX_BUSY;
    fx_worker_wait_signal(&w->wait);return FX_OK;
}
void fx_port_worker_shutdown(FxPortModuleWorker *w){if(w && w->magic==MAGIC){if(!atomic_exchange_explicit(&w->shutdown,1u,memory_order_acq_rel))fx_worker_wait_signal(&w->wait);}}
int fx_port_worker_quiesced(const FxPortModuleWorker *w) {
    if(!w || w->magic!=MAGIC)return 1;
    uint32_t phase=atomic_load_explicit(&w->phase,memory_order_acquire);
    if(phase==FX_PORT_WORKER_QUIESCED)return 1;
    return phase==FX_PORT_WORKER_FAULT && __atomic_load_n(&w->service.stop_state,__ATOMIC_ACQUIRE)!=FX_SERVICE_STOP_FAULT_PENDING;
}
uint32_t fx_port_worker_phase(const FxPortModuleWorker *w){return w && w->magic==MAGIC?atomic_load_explicit(&w->phase,memory_order_acquire):FX_PORT_WORKER_EMPTY;}
uint32_t fx_port_worker_error(const FxPortModuleWorker *w){return w && w->magic==MAGIC?atomic_load_explicit(&w->error,memory_order_acquire):FX_ARGUMENT;}
const char *fx_port_worker_identity(const FxPortModuleWorker *w){return w && w->magic==MAGIC?w->entry.id:0;}
const FxPortExecDiagnostics *fx_port_worker_diagnostics(const FxPortModuleWorker *w) {
    return (w && w->magic==MAGIC && w->session)?fx_port_session_diagnostics(w->session):0;
}
int fx_port_worker_image_region(const FxPortModuleWorker *w,const uint8_t **start,uint32_t *size,
                                uint32_t *entry_offset,uint32_t *package_bytes) {
    if(!w || w->magic!=MAGIC || !w->session)return 0;
    uint32_t ph=atomic_load_explicit(&w->phase,memory_order_acquire);
    if(ph!=FX_PORT_WORKER_ACTIVE && ph!=FX_PORT_WORKER_FINISHED)return 0;
    if(!w->buffers.image || !w->buffers.image_bytes || !w->buffers.module || !w->buffers.module->prepared)return 0;
    uint32_t mbytes=w->buffers.module->bytes;
    if(!mbytes || mbytes>w->buffers.image_bytes)return 0;
    if(start)*start=(const uint8_t *)w->buffers.image;
    if(size)*size=mbytes;
    if(entry_offset)*entry_offset=w->buffers.module->entry_offset;
    if(package_bytes)*package_bytes=w->entry.bytes;
    return 1;
}
