#ifndef FENESTRA_C110_STARTUP_H
#define FENESTRA_C110_STARTUP_H
#include "fenestra_startup.h"
#include "fenestra_startup_files.h"
#include <stdatomic.h>
enum { FX_BOOT_AUTO_TOGGLE=1,FX_BOOT_DEMO_TOGGLE,FX_BOOT_INSPECT,FX_BOOT_RESET };
typedef struct {
    FxStartup journal;
    FxStartupIO io;
    FxStartupFiles files;
    _Atomic uint32_t phase,desired,activation,error,abnormal_flag,config_error,command,shutdown,shutdown_done;
    _Atomic uint32_t cleanup_window;
    _Atomic uint32_t inspect_requested;
    _Atomic uint32_t started;
    uint32_t automatic_attempted;
    _Atomic uint32_t boot_inspected;
    _Atomic uint32_t shutdown_cancelled;
    _Atomic uint32_t shutdown_epoch,shutdown_done_epoch;
    _Atomic int32_t task;
    void *context;
    FxResult (*activate)(void *,uint32_t);
    uint32_t (*core_phase)(void *);
    int (*stop)(void *);
    void (*refresh)(void *);
    uint8_t stack[32768] __attribute__((aligned(16)));
} FxC110Startup;
static inline int fx_c110_startup_shutting_down(const FxC110Startup *s) {
    if(!s)return 0;
    uint32_t ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
    return ep?(int)(ep&1u):(atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
}
static inline uint32_t fx_c110_startup_begin_shutdown(FxC110Startup *s) {
    uint32_t ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
    while(!(ep&1u)) {
        uint32_t gen=(ep&~3u)+4u;
        if(!gen)gen=4u;
        uint32_t next=gen|3u;
        if(atomic_compare_exchange_weak_explicit(&s->shutdown_epoch,&ep,next,
                memory_order_acq_rel,memory_order_acquire))
            return next;
    }
    return ep;
}
static inline int fx_c110_startup_cancel_shutdown(FxC110Startup *s) {
    uint32_t ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
    while(ep&1u) {
        uint32_t next=(ep&~3u)+4u;
        if(!next)next=4u;
        if(atomic_compare_exchange_weak_explicit(&s->shutdown_epoch,&ep,next,
                memory_order_acq_rel,memory_order_acquire))
            return atomic_load_explicit(&s->shutdown_done_epoch,memory_order_acquire)==(ep&~3u);
    }
    return 0;
}
static inline void fx_c110_startup_end_cleanup(FxC110Startup *s,uint32_t ep) {
    if(!ep)return;
    uint32_t expected=(ep&~3u)|3u;
    uint32_t closed=(ep&~3u)|1u;
    (void)atomic_compare_exchange_strong_explicit(&s->shutdown_epoch,&expected,closed,
        memory_order_acq_rel,memory_order_relaxed);
}
static inline int fx_c110_startup_shutdown_completed(const FxC110Startup *s,uint32_t ep) {
    if(!s)return 0;
    if(ep)return atomic_load_explicit(&s->shutdown_done_epoch,memory_order_acquire)==(ep&~3u);
    return atomic_load_explicit(&s->shutdown_done,memory_order_acquire)!=0u;
}
static inline int fx_c110_startup_cleanup_open(const FxC110Startup *s,uint32_t ep) {
    if(!s)return 0;
    if(ep) {
        uint32_t cur=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
        return (cur&~3u)==(ep&~3u) && (cur&3u)==3u;
    }
    return atomic_load_explicit(&s->cleanup_window,memory_order_acquire)!=0u;
}
void fx_c110_startup_init(FxC110Startup *);
FxResult fx_c110_startup_start(FxC110Startup *);
FxResult fx_c110_startup_request(FxC110Startup *,uint32_t);
void fx_c110_startup_shutdown(FxC110Startup *);
void fx_c110_startup_files(FxC110Startup *);
void fx_c110_menu_system_event(uint32_t,int);
void fx_c110_menu_wait_boot_ready(void);
int fx_c110_menu_nvm_poll(int force_all);
#endif
