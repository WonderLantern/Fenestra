#ifndef FENESTRA_STARTUP_SERVICE_H
#define FENESTRA_STARTUP_SERVICE_H
#include "fenestra_startup.h"
#include <stdatomic.h>
#define FX_STARTUP_MAX_ATTEMPTS 600u
enum {FX_START_AUTO_ON=1,FX_START_AUTO_OFF,FX_START_RESET};
typedef struct {
    void *context;
    FxResult (*activate)(void *);
    /* OK = all started modules ready, BUSY = still loading. */
    FxResult (*health)(void *);
    /* Request native resource stop and return OK only once every owner ACKs. */
    FxResult (*stop)(void *);
    uint64_t (*token)(void *);
} FxStartupBackend;
typedef struct {
    FxStartup journal;FxStartupIO io;FxStartupBackend backend;
    _Atomic uint32_t command,shutdown,cleanup_window,shutdown_done,inspect_requested;
    /* Single-word atomic shutdown state machine (bits [31:2] = monotonic gen
     * stepping by 4, never 0 once started; bit 0 = ACTIVE; bit 1 = CLEANUP).
     * shutdown_done_epoch records the exact completed gen (ep & ~3u). */
    _Atomic uint32_t shutdown_epoch,shutdown_active_epoch,shutdown_done_epoch;
    _Atomic uint32_t phase,desired,error,abnormal_flag,config_error;
    uint32_t inspect_attempts,automatic_attempted,max_attempts,last_inspect_error,progress_renewals;
} FxStartupService;
static inline int fx_startup_service_shutting_down(const FxStartupService *s) {
    if(!s)return 0;
    uint32_t ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
    return ep?(int)(ep&1u):(atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
}
static inline uint32_t fx_startup_service_begin_shutdown(FxStartupService *s) {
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
static inline int fx_startup_service_cancel_shutdown(FxStartupService *s) {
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
static inline void fx_startup_service_end_cleanup(FxStartupService *s,uint32_t ep) {
    if(!ep)return;
    uint32_t expected=(ep&~3u)|3u;
    uint32_t closed=(ep&~3u)|1u;
    (void)atomic_compare_exchange_strong_explicit(&s->shutdown_epoch,&expected,closed,
        memory_order_acq_rel,memory_order_relaxed);
}
static inline int fx_startup_service_shutdown_completed(const FxStartupService *s,uint32_t ep) {
    if(!s)return 0;
    if(ep)return atomic_load_explicit(&s->shutdown_done_epoch,memory_order_acquire)==(ep&~3u);
    return atomic_load_explicit(&s->shutdown_done,memory_order_acquire)!=0u;
}
static inline int fx_startup_service_cleanup_open(const FxStartupService *s,uint32_t ep) {
    if(!s)return 0;
    if(ep) {
        uint32_t cur=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
        return (cur&~3u)==(ep&~3u) && (cur&3u)==3u;
    }
    return atomic_load_explicit(&s->cleanup_window,memory_order_acquire)!=0u;
}
void fx_startup_service_init(FxStartupService *,uint32_t identity,FxStartupBackend);
/* A single owner calls tick. UI/system tasks only submit atomic requests. */
void fx_startup_service_tick(FxStartupService *);
FxResult fx_startup_service_request(FxStartupService *,uint32_t);
#endif
