#include "fenestra_c110_startup.h"
#include "fenestra_memory.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_ptp.h"
#include "fenestra_c110_rtos.h"
#include "platform_port_profile.h"
#ifdef FX_CARD_PORT_INPUTS
extern int fx_card_port_boot_aborted(void);
extern int fx_card_port_card_mounted(void);
#endif
#define FN(a,t) ((t)(uintptr_t)(a))
typedef struct {
    uint32_t attributes,reserved;uintptr_t context,entry;
    uint32_t priority,reserved2;uint64_t stack_bytes;uintptr_t stack;
    uint32_t processor,reserved3;
} Task;
_Static_assert(sizeof(Task)==56,"C1.10 task record");
extern int fx_c110_ptp_quiesced(void);
static void publish(FxC110Startup *s) {
    atomic_store(&s->desired,s->journal.desired);
    atomic_store(&s->activation,s->journal.activation);
    atomic_store(&s->error,(uint32_t)s->journal.error);
    atomic_store(&s->abnormal_flag,s->journal.abnormal_flag);
    atomic_store_explicit(&s->phase,s->journal.phase,memory_order_release);
    /* Avoid acquiring GUI_MUTEX from the shutdown worker (lock inversion with GUI task). */
    if(!fx_c110_startup_shutting_down(s))
        s->refresh(s->context);
}
static void activate(FxC110Startup *s) {
    if(s->journal.phase==FX_STARTUP_UNCHECKED || s->journal.phase==FX_STARTUP_IO_ERROR)
        (void)fx_startup_inspect(&s->journal,&s->io);
    if(fx_c110_startup_shutting_down(s))return;
    if(s->journal.phase==FX_STARTUP_ARMED && s->core_phase(s->context)==9u) {
        FxResult retry=s->activate(s->context,s->journal.activation);
        if(retry!=FX_OK)s->journal.error=retry;
        return;
    }
    if(s->journal.phase!=FX_STARTUP_READY)return;
    uint64_t counter;__asm__ volatile("mrs %0,cntpct_el0":"=r"(counter));
    FxResult r=fx_startup_arm(&s->journal,&s->io,counter?counter:1u);
    if(r==FX_OK && !fx_c110_startup_shutting_down(s))r=s->activate(s->context,s->journal.activation);
    else if(r==FX_OK)r=FX_STATE;
    if(r!=FX_OK)s->journal.error=r;
}
static void worker(void *argument) {
    FxC110Startup *s=argument;
    /* Readiness notifications can precede card mounting. A bounded read-only
     * retry window covers normal startup; no repeated module activation. */
    for(uint32_t attempt=0;attempt<500u && !fx_c110_startup_shutting_down(s);++attempt) {
#ifdef FX_CARD_PORT_INPUTS
        if(fx_card_port_boot_aborted())break;
#endif
        FxResult r=fx_startup_inspect(&s->journal,&s->io);
        if(r!=FX_OK || !(s->journal.desired&FX_STARTUP_AUTO))publish(s);
        if(r==FX_OK || r!=FX_IO)break;
        (void)FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(10u);
    }
    s->automatic_attempted=1u;
    if(!fx_c110_startup_shutting_down(s) && s->journal.phase==FX_STARTUP_READY &&
       (s->journal.desired&FX_STARTUP_AUTO))
        activate(s);
    publish(s);
    atomic_store_explicit(&s->boot_inspected,1u,memory_order_release);
    uint32_t last_nvm=(uint32_t)fx_port_nvm_guard_active();
    uint32_t last_ptp_exec=0u,ptp_hot=0u,last_sd_ep=0u;
    int modules_stopped=0;
    for(;;) {
        /* Single persistent polling owner for USB Debug (decoupled from module
         * activation) and its RTOS / Linux bridge sub-services. Still depends
         * on the Nikon scheduler running; not a hardware watchdog. */
        fx_c110_ptp_poll(fx_c110_menu_demo());
        FxPtp *ptp=fx_c110_menu_ptp();
        uint32_t ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
        if(fx_sd_is_active_word(ep)) {
            if(!fx_sd_completed(&s->shutdown_done_epoch,ep)) {
                if(!modules_stopped) {
                    if(s->journal.phase==FX_STARTUP_ARMED) {
                        uint32_t core=s->core_phase(s->context);
                        if(core>=2u && core<=4u)fx_startup_running(&s->journal);
                    }
                    if(s->stop(s->context))modules_stopped=1;
                }
                if(modules_stopped && (!ptp || fx_c110_ptp_quiesced())) {
                    int cw_ok=fx_sd_cleanup_open(&s->shutdown_epoch,ep);
                    int nvm_polled=0,nvm_rc=FX_OK;
                    if(cw_ok) {
                        for(uint32_t i=0u;i<250u;++i) {
                            if(!fx_sd_cleanup_open(&s->shutdown_epoch,ep)){cw_ok=0;break;}
                            nvm_polled=1;
                            nvm_rc=fx_c110_menu_nvm_poll(1);
                            if(nvm_rc!=FX_BUSY)break;
                            (void)FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(2u);
                        }
                        if(cw_ok)cw_ok=fx_sd_cleanup_open(&s->shutdown_epoch,ep);
                    }
                    if(cw_ok && nvm_polled && nvm_rc==FX_OK && s->journal.phase==FX_STARTUP_RUNNING) {
                        fx_startup_files_set_clean_epoch(&s->io,ep);
                        (void)fx_startup_clean_shutdown(&s->journal,&s->io,1);
                        fx_startup_files_set_clean_epoch(&s->io,0u);
                    } else if(fx_sd_same_active(&s->shutdown_epoch,ep)) {
                        if(!cw_ok && s->journal.phase==FX_STARTUP_RUNNING)
                            s->journal.error=FX_TIMEOUT;
                        else if(nvm_polled && nvm_rc!=FX_OK)
                            s->journal.error=(nvm_rc==FX_BUSY)?FX_TIMEOUT:(FxResult)nvm_rc;
                    }
                    if(fx_sd_same_active(&s->shutdown_epoch,ep)) {
                        publish(s);
                        last_sd_ep=ep;
                        atomic_store_explicit(&s->shutdown_done_epoch,fx_sd_gen(ep),memory_order_release);
                    }
                }
            }
        } else {
            int ep_changed=(ep!=last_sd_ep);
            last_sd_ep=ep;
            uint32_t command=atomic_load_explicit(&s->command,memory_order_acquire);
            uint32_t inspect=atomic_exchange_explicit(&s->inspect_requested,0u,memory_order_acquire);
            if((command==FX_BOOT_INSPECT || inspect) && (s->journal.phase==FX_STARTUP_UNCHECKED || s->journal.phase==FX_STARTUP_IO_ERROR))
                (void)fx_startup_inspect(&s->journal,&s->io);
            if(command==FX_BOOT_RESET && s->journal.phase==FX_STARTUP_IO_ERROR && s->journal.error==FX_INTEGRITY) {
                if(fx_startup_reset(&s->journal,&s->io,FX_STARTUP_DEMO)==FX_OK) {
                    s->automatic_attempted=1u;
                    atomic_store_explicit(&s->config_error,0u,memory_order_release);
                }
            }
            if(command==FX_BOOT_AUTO_TOGGLE || command==FX_BOOT_DEMO_TOGGLE) {
                FxResult cr=fx_startup_configure(&s->journal,&s->io,s->journal.desired^
                    (command==FX_BOOT_AUTO_TOGGLE?FX_STARTUP_AUTO:FX_STARTUP_DEMO));
                atomic_store_explicit(&s->config_error,(uint32_t)cr,memory_order_release);
            }
            if(s->journal.phase==FX_STARTUP_ARMED) {
                uint32_t phase=s->core_phase(s->context);
                if(phase>=2u && phase<=4u)fx_startup_running(&s->journal);
                else if(phase==5u || phase==6u)s->journal.error=FX_INTEGRITY;
            } else if(s->journal.phase==FX_STARTUP_RUNNING && s->core_phase(s->context)==5u)
                s->journal.error=FX_INTEGRITY;
#ifdef FX_CARD_PORT_INPUTS
            if(!ep || fx_card_port_card_mounted())
                (void)fx_c110_menu_nvm_poll(0);
#else
            (void)fx_c110_menu_nvm_poll(0);
#endif
            uint32_t cur_nvm=
#ifdef FX_CARD_PORT_INPUTS
                fx_card_port_nvm_status(0);
#else
                (uint32_t)fx_port_nvm_guard_active();
#endif
            if(ep_changed || command || inspect || cur_nvm!=last_nvm || atomic_load(&s->phase)!=s->journal.phase ||
               atomic_load(&s->error)!=(uint32_t)s->journal.error ||
               atomic_load(&s->abnormal_flag)!=s->journal.abnormal_flag) {
                last_nvm=cur_nvm;
                publish(s);
            }
            /* Keep s->command non-zero across journal I/O and publish() so Saving
             * reflects active I/O and overlapping presses return FX_BUSY (START-06). */
            if(command)atomic_store_explicit(&s->command,0u,memory_order_release);
        }
        uint32_t delay=33u;
        if(ptp && fx_c110_menu_ptp_active() &&
           atomic_load_explicit(&ptp->enabled,memory_order_acquire)) {
            uint32_t execs=ptp->executions;
            if(execs!=last_ptp_exec){last_ptp_exec=execs;ptp_hot=200u;}
            else if(ptp_hot)--ptp_hot;
            delay=ptp_hot?1u:10u;
        } else {
            ptp_hot=0u;
        }
        (void)FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(delay);
    }
}
void fx_c110_startup_init(FxC110Startup *s) {
    memset(s,0,sizeof(*s));fx_startup_init_profile(&s->journal,0,FX_TARGET_RECORD_IDENTITY);fx_c110_startup_files(s);
    atomic_store(&s->desired,FX_STARTUP_DEMO);
}
FxResult fx_c110_startup_start(FxC110Startup *s) {
    uint32_t empty=0;
    if(!atomic_compare_exchange_strong(&s->started,&empty,1u))return s->task>0?FX_OK:FX_BUSY;
    Task task={0,0,(uintptr_t)s,(uintptr_t)worker,28,0,sizeof(s->stack),(uintptr_t)s->stack,1,UINT32_MAX};
    s->task=FN(FX_PORT_TASK_CREATE,int32_t (*)(const Task *))(&task);
    if(s->task<=0 || FN(FX_PORT_TASK_RESUME,int32_t (*)(int32_t))(s->task)<0) {
        s->task=-1;atomic_store(&s->phase,FX_STARTUP_IO_ERROR);atomic_store(&s->error,FX_CAPABILITY);return FX_CAPABILITY;
    }
    return FX_OK;
}
FxResult fx_c110_startup_request(FxC110Startup *s,uint32_t command) {
    if(!s || s->task<=0 || fx_c110_startup_shutting_down(s) || command<1u || command>FX_BOOT_RESET)return FX_STATE;
    /* Card-ready notification must not be lost behind a pending UI command. */
    if(command==FX_BOOT_INSPECT){atomic_store_explicit(&s->inspect_requested,1u,memory_order_release);return FX_OK;}
    uint32_t empty=0;
    return atomic_compare_exchange_strong(&s->command,&empty,command)?FX_OK:FX_BUSY;
}
void fx_c110_startup_shutdown(FxC110Startup *s) {
    if(!s)return;
    /* Single-owner shutdown: always advance shutdown_epoch so PTP and startup
     * file gates close uniformly even if the worker never started. */
    uint32_t ep=fx_c110_startup_begin_shutdown(s);
    if(atomic_load_explicit(&s->started,memory_order_acquire) &&
       atomic_load_explicit(&s->task,memory_order_acquire)>0) {
        for(uint32_t i=0;i<60u && !fx_c110_startup_shutdown_completed(s,ep);++i) {
            if(!fx_sd_same_active(&s->shutdown_epoch,ep))break;
            (void)FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(33u);
        }
    }
    fx_c110_startup_end_cleanup(s,ep);
}
extern uint64_t fx_c110_system_original(void *,uint32_t);
extern void fx_c110_menu_try_attach(void);
#ifdef FX_CARD_PORT_INPUTS
extern void fx_card_port_wait_boot(void);
extern void fx_card_port_notify_shutdown(void);
extern void fx_card_port_cancel_shutdown(void);
#endif
uint64_t fx_c110_system_dispatch(void *event,uint32_t synchronous) {
    uint32_t id=event?*(const uint32_t *)((const uint8_t *)event+32u):UINT32_MAX;
    if(id==FX_PORT_EVT_SHUTDOWN) {
#ifdef FX_CARD_PORT_INPUTS
        fx_card_port_notify_shutdown();
#endif
        fx_c110_menu_system_event(id,1);
    } else if(id==FX_PORT_EVT_SHUTDOWN_CANCEL) {
#ifdef FX_CARD_PORT_INPUTS
        fx_card_port_cancel_shutdown();
#endif
        fx_c110_menu_system_event(id,0);
    }
#ifdef FX_CARD_PORT_INPUTS
    /* Block all non-card-mount-dependent Stage-4 boot events until card
     * mounting and Fenestra early boot (.wlm / .nor activation) finish.
     * Never block on Sysc mailbox card-mount worker events or shutdown. */
    if(id==FX_PORT_EVT_CREATE_2ND || id==FX_PORT_EVT_INIT_2ND ||
       id==FX_PORT_EVT_ALL_APP_READY || id==FX_PORT_EVT_APP_READY_SYNC ||
       id==FX_PORT_EVT_APP_READY)
        fx_card_port_wait_boot();
#endif
    uint64_t result=fx_c110_system_original(event,synchronous);
#ifdef FX_CARD_PORT_INPUTS
    if(id==FX_PORT_EVT_ALL_APP_READY || id==FX_PORT_EVT_APP_READY_SYNC || id==FX_PORT_EVT_APP_READY)
        fx_c110_menu_try_attach();
    else if(id==FX_PORT_EVT_CARD_MOUNT)fx_c110_menu_system_event(id,0);
#else
    if(id==FX_PORT_EVT_APP_READY || id==FX_PORT_EVT_CARD_MOUNT)fx_c110_menu_system_event(id,0);
#endif
    return result;
}
