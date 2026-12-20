#include "fenestra_startup_service.h"
#include "fenestra_memory.h"
void fx_startup_service_init(FxStartupService *s,uint32_t identity,FxStartupBackend backend) {
    memset(s,0,sizeof(*s));fx_startup_init_profile(&s->journal,0,identity);
    s->backend=backend;atomic_store(&s->desired,s->journal.desired);
}
static void activate(FxStartupService *s) {
    if(s->journal.phase!=FX_STARTUP_READY || fx_startup_service_shutting_down(s))return;
    uint64_t token=s->backend.token(s->backend.context);
    FxResult r=fx_startup_arm(&s->journal,&s->io,token?token:1u);
    if(r==FX_OK)r=fx_startup_service_shutting_down(s)?FX_STATE:s->backend.activate(s->backend.context);
    if(r!=FX_OK)s->journal.error=r;
}
void fx_startup_service_tick(FxStartupService *s) {
    uint32_t ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
    int legacy=(ep==0u && atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
    if((ep&1u) || legacy) {
        int already_done=ep?fx_startup_service_shutdown_completed(s,ep)
                           :(atomic_load_explicit(&s->shutdown_done,memory_order_acquire)!=0u);
        if(!already_done) {
            atomic_store_explicit(&s->shutdown_active_epoch,ep,memory_order_release);
            if(s->journal.phase==FX_STARTUP_ARMED && s->backend.health &&
               s->backend.health(s->backend.context)==FX_OK)
                fx_startup_running(&s->journal);
            FxResult stopped=s->backend.stop(s->backend.context);
            uint32_t cur_ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
            int still_same=ep?((cur_ep&~3u)==(ep&~3u) && (cur_ep&1u)):(cur_ep==0u && atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
            if(stopped!=FX_BUSY && still_same) {
                int cw_ok=fx_startup_service_cleanup_open(s,ep);
                if(stopped==FX_OK && cw_ok && s->journal.phase==FX_STARTUP_RUNNING)
                    (void)fx_startup_clean_shutdown(&s->journal,&s->io,1);
                else if(stopped!=FX_OK)
                    s->journal.error=stopped;
                cur_ep=atomic_load_explicit(&s->shutdown_epoch,memory_order_acquire);
                still_same=ep?((cur_ep&~3u)==(ep&~3u) && (cur_ep&1u)):(cur_ep==0u && atomic_load_explicit(&s->shutdown,memory_order_acquire)!=0u);
                if(still_same) {
                    if(ep)atomic_store_explicit(&s->shutdown_done_epoch,ep&~3u,memory_order_release);
                    else atomic_store_explicit(&s->shutdown_done,1u,memory_order_release);
                }
            }
        }
    } else {
        uint32_t limit=s->max_attempts?s->max_attempts:FX_STARTUP_MAX_ATTEMPTS;
        uint32_t command=atomic_load_explicit(&s->command,memory_order_acquire);
        uint32_t inspect=atomic_exchange_explicit(&s->inspect_requested,0u,memory_order_acquire);
        if((s->journal.phase==FX_STARTUP_UNCHECKED || s->journal.phase==FX_STARTUP_IO_ERROR) &&
           (s->inspect_attempts<limit || inspect)) {
            uint32_t prev_err=(uint32_t)s->journal.error;
            ++s->inspect_attempts;
            (void)fx_startup_inspect(&s->journal,&s->io);
            uint32_t cur_err=(uint32_t)s->journal.error;
            /* Progress-lease renewal (SL-37): if card readiness state changes
             * while mounting a slow CFexpress card, grant up to 2 lease extensions
             * so boot auto-activation does not time out prematurely. */
            if(s->inspect_attempts>1u && cur_err!=prev_err && s->progress_renewals<2u &&
               (s->journal.phase==FX_STARTUP_UNCHECKED || s->journal.phase==FX_STARTUP_IO_ERROR)) {
                ++s->progress_renewals;
                if(s->inspect_attempts>limit/2u)s->inspect_attempts=limit/2u;
            }
            s->last_inspect_error=cur_err;
        }
        /* Modules activate exclusively once during early boot when enabled.
         * Once the early boot retry window expires without a healthy card,
         * close automatic activation so a late mid-session inspect cannot
         * activate modules after boot. */
        if(!s->automatic_attempted) {
            if(s->journal.phase!=FX_STARTUP_UNCHECKED && s->journal.phase!=FX_STARTUP_IO_ERROR) {
                s->automatic_attempted=1u;
                if(s->journal.phase==FX_STARTUP_READY && (s->journal.desired&FX_STARTUP_AUTO))activate(s);
            } else if(s->inspect_attempts>=limit) {
                s->automatic_attempted=1u;
            }
        }
        if(command==FX_START_RESET && s->journal.phase==FX_STARTUP_IO_ERROR && s->journal.error==FX_INTEGRITY) {
            if(fx_startup_reset(&s->journal,&s->io,FX_STARTUP_DEMO)==FX_OK) {
                s->automatic_attempted=1u;
                atomic_store_explicit(&s->config_error,0u,memory_order_release);
            }
        }
        if(command==FX_START_AUTO_ON || command==FX_START_AUTO_OFF) {
            uint32_t desired=s->journal.desired&~FX_STARTUP_AUTO;
            if(command==FX_START_AUTO_ON)desired|=FX_STARTUP_AUTO;
            FxResult cr=fx_startup_configure(&s->journal,&s->io,desired);
            atomic_store_explicit(&s->config_error,(uint32_t)cr,memory_order_release);
        }
        if(s->journal.phase==FX_STARTUP_ARMED || s->journal.phase==FX_STARTUP_RUNNING) {
            FxResult r=s->backend.health(s->backend.context);
            if(r==FX_OK)fx_startup_running(&s->journal);
            else if(r!=FX_BUSY)s->journal.error=r;
        }
        atomic_store(&s->desired,s->journal.desired);
        atomic_store(&s->error,(uint32_t)s->journal.error);
        atomic_store(&s->abnormal_flag,s->journal.abnormal_flag);
        atomic_store_explicit(&s->phase,s->journal.phase,memory_order_release);
        /* Keep s->command non-zero until journal I/O and state publication
         * complete so Saving reflects active I/O and overlapping requests
         * consistently return FX_BUSY across both ZR and Z9 ports (START-06). */
        if(command)atomic_store_explicit(&s->command,0u,memory_order_release);
        return;
    }
    atomic_store(&s->desired,s->journal.desired);
    atomic_store(&s->error,(uint32_t)s->journal.error);
    atomic_store(&s->abnormal_flag,s->journal.abnormal_flag);
    atomic_store_explicit(&s->phase,s->journal.phase,memory_order_release);
}
FxResult fx_startup_service_request(FxStartupService *s,uint32_t command) {
    if(!s || command<FX_START_AUTO_ON || command>FX_START_RESET || fx_startup_service_shutting_down(s))return FX_STATE;
    uint32_t empty=0;
    return atomic_compare_exchange_strong(&s->command,&empty,command)?FX_OK:FX_BUSY;
}
