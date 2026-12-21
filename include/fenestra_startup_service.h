#ifndef FENESTRA_STARTUP_SERVICE_H
#define FENESTRA_STARTUP_SERVICE_H
#include "fenestra_startup.h"
#include "fenestra_shutdown_epoch.h"
#include <stdatomic.h>
#define FX_STARTUP_MAX_ATTEMPTS 600u
enum {FX_START_AUTO_ON=1,FX_START_AUTO_OFF,FX_START_RESET};
typedef struct {
    void *context;
    FxResult (*activate)(void *);
    /* OK = all started modules ready, BUSY = still loading. */
    FxResult (*health)(void *);
    /* Request native resource stop for shutdown epoch `ep` and return OK only
     * once every owner ACKs and any shutdown NVM flush completes cleanly. */
    FxResult (*stop)(void *,uint32_t ep);
    uint64_t (*token)(void *);
} FxStartupBackend;
typedef struct {
    FxStartup journal;FxStartupIO io;FxStartupBackend backend;
    _Atomic uint32_t command,inspect_requested;
    /* Single-word atomic shutdown state machine (fenestra_shutdown_epoch.h). */
    _Atomic uint32_t shutdown_epoch,shutdown_done_epoch;
    _Atomic uint32_t phase,desired,error,abnormal_flag,config_error;
    uint32_t inspect_attempts,automatic_attempted,max_attempts,last_inspect_error,progress_renewals;
} FxStartupService;
static inline int fx_startup_service_shutting_down(const FxStartupService *s) {
    return s ? fx_sd_is_active(&s->shutdown_epoch) : 0;
}
static inline uint32_t fx_startup_service_begin_shutdown(FxStartupService *s) {
    return fx_sd_begin(&s->shutdown_epoch);
}
static inline int fx_startup_service_cancel_shutdown(FxStartupService *s) {
    return fx_sd_cancel(&s->shutdown_epoch, &s->shutdown_done_epoch);
}
static inline void fx_startup_service_end_cleanup(FxStartupService *s,uint32_t ep) {
    fx_sd_end_cleanup(&s->shutdown_epoch, ep);
}
static inline int fx_startup_service_shutdown_completed(const FxStartupService *s,uint32_t ep) {
    return s ? fx_sd_completed(&s->shutdown_done_epoch, ep) : 0;
}
static inline int fx_startup_service_cleanup_open(const FxStartupService *s,uint32_t ep) {
    return s ? fx_sd_cleanup_open(&s->shutdown_epoch, ep) : 0;
}
void fx_startup_service_init(FxStartupService *,uint32_t identity,FxStartupBackend);
/* A single owner calls tick. UI/system tasks only submit atomic requests. */
void fx_startup_service_tick(FxStartupService *);
FxResult fx_startup_service_request(FxStartupService *,uint32_t);
#endif
