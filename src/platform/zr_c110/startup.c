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
    uint32_t last_ptp_exec=0u,ptp_hot=0u;
    int stop_done=0;
    for(;;) {
        /* Single persistent polling owner for USB Debug (decoupled from module
         * activation) and its RTOS / Linux bridge sub-services. Still depends
         * on the Nikon scheduler running; not a hardware watchdog. */
        fx_c110_ptp_poll(fx_c110_menu_demo());
        FxPtp *ptp=fx_c110_menu_ptp();
        uint32_t ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
        int sd_active=(ep&1u) || (ep==0u && atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
        int sd_done=ep?fx_c110_startup_shutdown_completed(s,ep)
                      :(atomic_load_explicit(&s->shutdown_done,memory_order_acquire)!=0u);
        if(sd_active && !sd_done) {
            if(!stop_done) {
                if(s->journal.phase==FX_STARTUP_ARMED) {
                    uint32_t core=s->core_phase(s->context);
                    if(core>=2u && core<=4u)fx_startup_running(&s->journal);
                }
                if(s->stop(s->context))stop_done=1;
            }
            if(stop_done) {
                uint32_t cur_ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
                int still_same=ep?((cur_ep&~3u)==(ep&~3u) && (cur_ep&1u)):(cur_ep==0u && atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
                int cw_ok=fx_c110_startup_cleanup_open(s,ep);
                if(still_same && cw_ok) {
                    for(uint32_t i=0u;i<250u;++i) {
                        cur_ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
                        still_same=ep?((cur_ep&~3u)==(ep&~3u) && (cur_ep&1u)):(cur_ep==0u && atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
                        cw_ok=fx_c110_startup_cleanup_open(s,ep);
                        if(!still_same || !cw_ok)break;
                        if(fx_c110_menu_nvm_poll(1)!=FX_BUSY)break;
                        (void)FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(2u);
                    }
                    cur_ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
                    still_same=ep?((cur_ep&~3u)==(ep&~3u) && (cur_ep&1u)):(cur_ep==0u && atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
                    cw_ok=fx_c110_startup_cleanup_open(s,ep);
                    if(still_same && cw_ok && s->journal.phase==FX_STARTUP_RUNNING)
                        (void)fx_startup_clean_shutdown(&s->journal,&s->io,1);
                }
                cur_ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
                still_same=ep?((cur_ep&~3u)==(ep&~3u) && (cur_ep&1u)):(cur_ep==0u && atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
                if(still_same) {
                    publish(s);
                    if(ep)atomic_store_explicit(&s->shutdown_done_epoch,ep&~3u,memory_order_release);
                    else atomic_store_explicit(&s->shutdown_done,1u,memory_order_release);
                }
                stop_done=0;
            }
        } else if(sd_active) {
            /* Do not spin nvm_poll(1) after shutdown completes and the card unmounts.
             * Only resume non-forced flushes if ExMCU cancelled shutdown while mounted. */
#ifdef FX_CARD_PORT_INPUTS
            if(atomic_load_explicit(&s->shutdown_cancelled,memory_order_acquire) &&
               fx_card_port_card_mounted())
                fx_c110_menu_nvm_poll(0);
#endif
        } else {
            stop_done=0;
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
            fx_c110_menu_nvm_poll(0);
            uint32_t cur_nvm=
#ifdef FX_CARD_PORT_INPUTS
                fx_card_port_nvm_status(0);
#else
                (uint32_t)fx_port_nvm_guard_active();
#endif
            if(command || inspect || cur_nvm!=last_nvm || atomic_load(&s->phase)!=s->journal.phase ||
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
    if(!s || !s->started || s->task<=0)return;
    uint32_t was_cancelled=atomic_exchange_explicit(&s->shutdown_cancelled,0u,memory_order_acq_rel);
    uint32_t ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
    int legacy_done=(ep==0u && was_cancelled && atomic_load_explicit(&s->shutdown_done,memory_order_acquire));
    if(legacy_done) {
        atomic_store_explicit(&s->cleanup_window,1u,memory_order_release);
        atomic_store_explicit(&s->shutdown,1u,memory_order_release);
    } else {
        ep=fx_c110_startup_begin_shutdown(s);
    }
    uint32_t done_ep=atomic_load_explicit(&s->shutdown_done_epoch,memory_order_acquire);
    if(legacy_done || (was_cancelled && (ep&~3u)>=12u && done_ep==((ep&~3u)-8u))) {
#ifdef FX_CARD_PORT_INPUTS
        if(fx_card_port_card_mounted()) {
            for(uint32_t i=0;i<250u;++i) {
                if(fx_c110_menu_nvm_poll(1)!=FX_BUSY)break;
                (void)FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(2u);
            }
        }
#endif
        if(legacy_done)atomic_store_explicit(&s->cleanup_window,0u,memory_order_release);
        else fx_c110_startup_end_cleanup(s,ep);
        return;
    }
    /* Bounded shutdown wait (SL-10): up to ~2 s so multi-module/NVM flushes finish cleanly. */
    for(uint32_t i=0;i<60u && !fx_c110_startup_shutdown_completed(s,ep);++i) {
        uint32_t cur_ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
        if((cur_ep&~3u)!=(ep&~3u) || !(cur_ep&1u))break;
        (void)FN(FX_PORT_TASK_DELAY,int32_t (*)(uint32_t))(33u);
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
