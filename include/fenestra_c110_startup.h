#ifndef FENESTRA_C110_STARTUP_H
#define FENESTRA_C110_STARTUP_H
#include "fenestra_startup.h"
#include "fenestra_startup_files.h"
#include "fenestra_shutdown_epoch.h"
#include <stdatomic.h>
enum { FX_BOOT_AUTO_TOGGLE=1,FX_BOOT_DEMO_TOGGLE,FX_BOOT_INSPECT,FX_BOOT_RESET };
typedef struct {
    FxStartup journal;
    FxStartupIO io;
    FxStartupFiles files;
    _Atomic uint32_t phase,desired,activation,error,abnormal_flag,config_error,command;
    _Atomic uint32_t inspect_requested;
    _Atomic uint32_t started;
    uint32_t automatic_attempted;
    _Atomic uint32_t boot_inspected;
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
    return s ? fx_sd_is_active(&s->shutdown_epoch) : 0;
}
static inline uint32_t fx_c110_startup_begin_shutdown(FxC110Startup *s) {
    return fx_sd_begin(&s->shutdown_epoch);
}
static inline int fx_c110_startup_cancel_shutdown(FxC110Startup *s) {
    return fx_sd_cancel(&s->shutdown_epoch, &s->shutdown_done_epoch);
}
static inline void fx_c110_startup_end_cleanup(FxC110Startup *s,uint32_t ep) {
    fx_sd_end_cleanup(&s->shutdown_epoch, ep);
}
static inline int fx_c110_startup_shutdown_completed(const FxC110Startup *s,uint32_t ep) {
    return s ? fx_sd_completed(&s->shutdown_done_epoch, ep) : 0;
}
static inline int fx_c110_startup_cleanup_open(const FxC110Startup *s,uint32_t ep) {
    return s ? fx_sd_cleanup_open(&s->shutdown_epoch, ep) : 0;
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
