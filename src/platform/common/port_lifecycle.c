#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_nvm_guard.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_native_scene.h"
#include "fenestra_resources.h"

#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
extern int fx_card_port_boot_aborted(void);
extern int fx_card_port_card_mounted(void);
extern void fx_card_port_wait_boot(void);
extern void fx_card_port_notify_shutdown(void);
extern void fx_card_port_cancel_shutdown(void);
extern int fx_card_port_nvm_poll(uint64_t now_ms, int force_all);
extern int fx_card_port_nvm_clear(void);
extern uint32_t fx_card_port_nvm_status(int clearing);
#endif
__attribute__((weak)) void fx_port_dir_snapshot_capture(FxPortState *s);
__attribute__((weak)) void fx_port_dir_snapshot_free(FxPortState *s);
__attribute__((weak)) void fx_startup_files_clear_dir_hint(const FxStartupIO *io);
extern __attribute__((weak)) FxLoadTiming *fx_port_core_load_timing(FxPortState *s);
__attribute__((weak)) FxPortBootPlan *fx_port_boot_plan_begin(FxPortState *s, uint32_t *early_out, uint32_t *deferred_out);
__attribute__((weak)) int fx_port_boot_plan_run_early(FxPortState *s, FxPortBootPlan *plan);
__attribute__((weak)) int fx_port_boot_plan_step_deferred(FxPortState *s, FxPortBootPlan *plan);
__attribute__((weak)) void fx_port_boot_plan_abort(FxPortState *s, FxPortBootPlan *plan, int mark_phase_done);

static FxWorkerWait *boot_ready_wait(FxPortState *s) {
    return s ? fx_port_core_boot_wait(s) : 0;
}

static void signal_boot_ready(FxPortState *s) {
    FxWorkerWait *bw = boot_ready_wait(s);
    if (bw && atomic_load_explicit(&bw->initialized, memory_order_acquire) == 1u) fx_worker_wait_signal(bw);
}

static uint32_t current_nvm_status(FxPortState *s) {
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->nvm)
        return fx_card_port_nvm_status((int)atomic_load_explicit(&s->clear_nvm_requested, memory_order_acquire));
#endif
    (void)s;
    return (uint32_t)fx_port_nvm_guard_active();
}

static void loader_step_nvm_and_settle(FxPortState *s, FxStartupService *startup, int card_mounted) {
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->nvm) {
        int sd_now = fx_startup_service_shutting_down(startup);
        if (!sd_now && atomic_exchange_explicit(&s->clear_nvm_requested, 0u, memory_order_acq_rel)) {
            if (fx_card_port_nvm_clear() == FX_BUSY)
                atomic_store_explicit(&s->clear_nvm_requested, 1u, memory_order_release);
        }
        if (atomic_load_explicit(&s->nvm_guard_latched, memory_order_acquire) == 1u) {
            uint32_t sd_ep = atomic_load_explicit(&startup->shutdown_epoch, memory_order_acquire);
            if (!fx_sd_is_active_word(sd_ep) && (!sd_ep || card_mounted))
                (void)fx_card_port_nvm_poll(0u, 0);
        }
    }
#endif
    if (!atomic_load_explicit(&s->boot_settled, memory_order_relaxed)) {
        uint32_t cur_phase = atomic_load_explicit(&startup->phase, memory_order_acquire);
        if (cur_phase == FX_STARTUP_READY || cur_phase == FX_STARTUP_RUNNING ||
            (cur_phase == FX_STARTUP_IO_ERROR &&
             (card_mounted || startup->journal.error != FX_IO || startup->inspect_attempts >= 100u))) {
            startup->automatic_attempted = 1u;
            FxLoadTiming *lt = fx_port_core_load_timing ? fx_port_core_load_timing(s) : 0;
            if (lt && !lt->boot_settled_tick) lt->boot_settled_tick = fx_load_ticks_now();
            atomic_store_explicit(&s->boot_settled, 1u, memory_order_release);
            signal_boot_ready(s);
        }
    }
}

static int loader_step_modules(FxPortState *s, FxStartupService *startup) {
    uint32_t count = atomic_load_explicit(&s->modules, memory_order_acquire);
    uint64_t n_cnt = 0u, hz_cnt = 0u;
    __asm__ volatile("mrs %0,cntpct_el0; mrs %1,cntfrq_el0" : "=r"(n_cnt), "=r"(hz_cnt));
    uint64_t now_ms = hz_cnt ? (n_cnt / hz_cnt * 1000u + n_cnt % hz_cnt * 1000u / hz_cnt) : 0u;
    int shutting_now = fx_startup_service_shutting_down(startup);
    FxWorkerWait *lw = fx_port_core_loader_wait(s);
    uint32_t res_period = lw->period_ms ? lw->period_ms : 10u;
    int loop_yield = 0;
    fx_port_slot_read_enter(s);
    for (uint32_t i = 0u; i < count; ++i) {
        FxResident *res = fx_port_slot_resident(s, i);
        if (res && fx_resident_step(res, now_ms, res_period, shutting_now,
                                    hz_cnt ? fx_platform_pulse : 0, fx_native_scene_poll, fx_native_module_fault))
            loop_yield = 1;
    }
    for (uint32_t i = 0u; i < count; ++i) {
        FxPortModuleWorker *w = fx_port_slot_worker(s, i);
        if (w) {
            if (shutting_now) fx_port_worker_shutdown(w);
            if (fx_port_worker_phase(w) == FX_PORT_WORKER_FAULT) {
                FxPortServices *svc = fx_port_slot_service(s, i);
                if (svc) fx_native_module_fault(&svc->platform, (FxResult)fx_port_worker_error(w));
            }
        }
    }
    fx_port_slot_read_leave(s);
    if (!shutting_now) fx_port_lifecycle_poll(s);
    return loop_yield;
}

static uint32_t loader_delay(FxPortState *s, uint32_t *last_ptp_exec, uint32_t *ptp_hot) {
    FxPtp *ptp = fx_port_core_ptp(s);
    if (fx_port_menu_ptp_active() && atomic_load_explicit(&ptp->enabled, memory_order_acquire)) {
        uint32_t execs = ptp->executions;
        if (execs != *last_ptp_exec) {
            *last_ptp_exec = execs;
            *ptp_hot = 200u;
        } else if (*ptp_hot) {
            --(*ptp_hot);
        }
        return *ptp_hot ? 1u : 10u;
    }
    *ptp_hot = 0u;
    return 10u;
}

static void sync_startup_atomics(FxStartupService *startup) {
    atomic_store(&startup->desired, startup->journal.desired);
    atomic_store(&startup->error, (uint32_t)startup->journal.error);
    atomic_store(&startup->abnormal_flag, startup->journal.abnormal_flag);
    atomic_store_explicit(&startup->phase, startup->journal.phase, memory_order_release);
}

static void boot_settle_now(FxPortState *s, FxStartupService *startup) {
    startup->automatic_attempted = 1u;
    FxLoadTiming *lt = fx_port_core_load_timing ? fx_port_core_load_timing(s) : 0;
    if (lt && !lt->boot_settled_tick) lt->boot_settled_tick = fx_load_ticks_now();
    atomic_store_explicit(&s->boot_settled, 1u, memory_order_release);
    signal_boot_ready(s);
}

static int boot_arm_journal(FxPortState *s, FxStartupService *startup) {
    if (fx_startup_service_shutting_down(startup)) return 0;
    uint64_t tok = startup->backend.token ? startup->backend.token(startup->backend.context) : 1u;
    uint64_t t_arm = fx_load_ticks_now();
    FxResult ar = fx_startup_arm(&startup->journal, &startup->io, tok ? tok : 1u);
    FxLoadTiming *lt = fx_port_core_load_timing ? fx_port_core_load_timing(s) : 0;
    if (lt) lt->startup_arm_ticks += fx_load_ticks_now() - t_arm;
    sync_startup_atomics(startup);
    if (ar != FX_OK) {
        atomic_store(&s->error, (uint32_t)ar);
        atomic_store(&s->phase, 3u);
        return 0;
    }
    s->boot_plan_armed = 1u;
    return 1;
}

static int boot_inspect_step(FxPortState *s, FxStartupService *startup, int *skip_tick_out) {
    uint32_t limit = startup->max_attempts ? startup->max_attempts : FX_STARTUP_MAX_ATTEMPTS;
    uint32_t inspect = atomic_exchange_explicit(&startup->inspect_requested, 0u, memory_order_acquire);
    if (startup->inspect_attempts >= limit && !inspect) { startup->automatic_attempted = 1u; return 0; }
    FxLoadTiming *lt = fx_port_core_load_timing ? fx_port_core_load_timing(s) : 0;
    uint32_t dirty = atomic_exchange_explicit(&s->dir_snap_dirty, 0u, memory_order_acq_rel);
    if (dirty || (startup->journal.phase == FX_STARTUP_UNCHECKED && !s->dir_snapshot)) {
        if (fx_port_dir_snapshot_capture) {
            uint64_t t_ds = fx_load_ticks_now();
            fx_port_dir_snapshot_capture(s);
            if (lt) lt->dir_scan_ticks += fx_load_ticks_now() - t_ds;
        }
    } else if (startup->journal.phase == FX_STARTUP_IO_ERROR && fx_startup_files_clear_dir_hint) {
        fx_startup_files_clear_dir_hint(&startup->io);
    }
    uint32_t prev_err = (uint32_t)startup->journal.error;
    ++startup->inspect_attempts;
    uint64_t t_ins = fx_load_ticks_now();
    (void)fx_startup_inspect(&startup->journal, &startup->io);
    if (fx_startup_files_clear_dir_hint) fx_startup_files_clear_dir_hint(&startup->io);
    if (lt) lt->startup_inspect_ticks += fx_load_ticks_now() - t_ins;
    uint32_t cur_err = (uint32_t)startup->journal.error;
    if (startup->inspect_attempts > 1u && cur_err != prev_err && startup->progress_renewals < 2u &&
        (startup->journal.phase == FX_STARTUP_UNCHECKED || startup->journal.phase == FX_STARTUP_IO_ERROR)) {
        ++startup->progress_renewals;
        if (startup->inspect_attempts > limit / 2u) startup->inspect_attempts = limit / 2u;
    }
    startup->last_inspect_error = cur_err;
    sync_startup_atomics(startup);
    if (startup->journal.phase != FX_STARTUP_READY) {
        if (fx_port_dir_snapshot_free) fx_port_dir_snapshot_free(s);
        if (startup->inspect_attempts >= limit) startup->automatic_attempted = 1u;
        *skip_tick_out = (atomic_load_explicit(&startup->command, memory_order_acquire) == 0u);
        return 0;
    }
    return 1;
}

static int loader_boot_orchestrate(FxPortState *s, FxStartupService *startup, int *skip_tick_out) {
    *skip_tick_out = 0;
    if (fx_startup_service_shutting_down(startup)) {
        if (s->boot_plan && fx_port_boot_plan_abort) {
            fx_port_boot_plan_abort(s, s->boot_plan, (int)s->boot_plan_armed);
            if (!s->boot_plan_armed && atomic_load(&s->phase) == 1u) {
                atomic_store(&s->phase, 0u);
                atomic_store(&s->activation, 0u);
            }
        }
        if (s->dir_snapshot && fx_port_dir_snapshot_free) fx_port_dir_snapshot_free(s);
        return 0;
    }
    if (s->boot_plan && fx_port_boot_plan_step_deferred) {
        uint64_t t_def = fx_load_ticks_now();
        int more = fx_port_boot_plan_step_deferred(s, s->boot_plan);
        FxLoadTiming *lt = fx_port_core_load_timing ? fx_port_core_load_timing(s) : 0;
        if (lt) lt->deferred_load_ticks += fx_load_ticks_now() - t_def;
        return more;
    }
    if (startup->automatic_attempted || !fx_port_boot_plan_begin) return 0;
    if (startup->journal.phase != FX_STARTUP_UNCHECKED && startup->journal.phase != FX_STARTUP_IO_ERROR) return 0;
    if (!boot_inspect_step(s, startup, skip_tick_out)) return 0;
    startup->automatic_attempted = 1u;
    if (!(startup->journal.desired & FX_STARTUP_AUTO)) {
        if (fx_port_dir_snapshot_free) fx_port_dir_snapshot_free(s);
        boot_settle_now(s, startup);
        return 0;
    }
    FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_acquire);
    if (m && fx_module_manager_freeze(&m->manager) != FX_OK) {
        if (fx_port_dir_snapshot_free) fx_port_dir_snapshot_free(s);
        boot_settle_now(s, startup);
        return 0;
    }
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong(&s->activation, &zero, 1u)) { boot_settle_now(s, startup); return 0; }
    atomic_store(&s->phase, 1u);
    uint32_t early_cnt = 0u, def_cnt = 0u;
    FxPortBootPlan *plan = fx_port_boot_plan_begin(s, &early_cnt, &def_cnt);
    if (!plan) { boot_settle_now(s, startup); return 0; }
    s->boot_plan = plan; s->boot_plan_armed = 0u;
    if (early_cnt == 0u) {
        /* Zero-Early Instant Release: unblock camera boot BEFORE arm/NVM/Phase B. */
        boot_settle_now(s, startup);
        if (!boot_arm_journal(s, startup)) {
            fx_port_boot_plan_abort(s, plan, 0);
            if (atomic_load(&s->phase) == 1u) { atomic_store(&s->phase, 0u); atomic_store(&s->activation, 0u); }
            return 0;
        }
        if (def_cnt == 0u) return fx_port_boot_plan_step_deferred(s, plan);
        return 1;
    }
    /* Early-Present Tiered Barrier: arm -> NVM -> Phase A -> boot_settled -> Phase B. */
    if (!boot_arm_journal(s, startup)) {
        fx_port_boot_plan_abort(s, plan, 0);
        if (atomic_load(&s->phase) == 1u) { atomic_store(&s->phase, 0u); atomic_store(&s->activation, 0u); }
        boot_settle_now(s, startup);
        return 0;
    }
    uint64_t t_ear = fx_load_ticks_now();
    (void)fx_port_boot_plan_run_early(s, plan);
    FxLoadTiming *lt = fx_port_core_load_timing ? fx_port_core_load_timing(s) : 0;
    if (lt) lt->early_load_ticks += fx_load_ticks_now() - t_ear;
    if (fx_startup_service_shutting_down(startup)) { fx_port_boot_plan_abort(s, plan, 1); return 0; }
    boot_settle_now(s, startup);
    if (def_cnt == 0u) return fx_port_boot_plan_step_deferred(s, plan);
    return 1;
}

static void loader(void *context) {
    FxPortState *s = context;
    FxStartupService *startup = fx_port_core_startup(s);
    FxWorkerWait *lw = fx_port_core_loader_wait(s);
    uint32_t last_ptp_exec = 0u, ptp_hot = 0u, last_sd_ep = 0u;
    for (;;) {
        uint64_t loop_ticket = fx_worker_wait_ticket(lw);
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
        const FxPortServicesV4 *svc = fx_core_services();
        int card_mounted = (svc && svc->install) ? fx_card_port_card_mounted() : 0;
#else
        int card_mounted = 0;
#endif
        uint32_t old_phase = atomic_load(&startup->phase), old_desired = atomic_load(&startup->desired);
        uint32_t old_error = atomic_load(&startup->error), old_abnormal = atomic_load(&startup->abnormal_flag);
        uint32_t old_cfg_err = atomic_load(&startup->config_error), old_cmd = atomic_load(&startup->command);
        uint32_t old_mphase = atomic_load(&s->phase), old_nvm = current_nvm_status(s);
        int skip_tick = 0;
        int boot_yield = loader_boot_orchestrate(s, startup, &skip_tick);
        if (!skip_tick) fx_startup_service_tick(startup);
        loader_step_nvm_and_settle(s, startup, card_mounted);
        if (!atomic_load_explicit(&s->menu_attached, memory_order_acquire) &&
            !fx_startup_service_shutting_down(startup))
            fx_port_try_install_menu();
        fx_port_ptp_poll();
        int loop_yield = loader_step_modules(s, startup) || boot_yield;
        uint32_t cur_sd_ep = atomic_load_explicit(&startup->shutdown_epoch, memory_order_acquire);
        if (!fx_startup_service_shutting_down(startup)) {
            if (cur_sd_ep != last_sd_ep) {
                /* R96-97: close any shutdown_stop-vs-cancel race on Module Manager. */
                FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_acquire);
                if (m) fx_module_manager_resume(&m->manager);
            }
            if (cur_sd_ep != last_sd_ep || old_phase != atomic_load(&startup->phase) ||
                old_desired != atomic_load(&startup->desired) || old_error != atomic_load(&startup->error) ||
                old_abnormal != atomic_load(&startup->abnormal_flag) ||
                old_cfg_err != atomic_load(&startup->config_error) ||
                old_cmd != atomic_load(&startup->command) || old_mphase != atomic_load(&s->phase) ||
                old_nvm != current_nvm_status(s))
                fx_port_refresh_core(s);
            last_sd_ep = cur_sd_ep;
        }
        uint32_t delay = loader_delay(s, &last_ptp_exec, &ptp_hot);
        if (loop_yield) {
            (void)fx_port_task_delay_ticks(1u);
        } else if (atomic_load_explicit(&lw->initialized, memory_order_acquire) == 1u) {
            uint32_t expired = 0u;
            if (fx_worker_wait_step(lw, loop_ticket, delay, &expired) != FX_OK)
                (void)fx_port_task_delay_ticks(delay);
        } else {
            (void)fx_port_task_delay_ticks(delay);
        }
    }
}

void fx_port_ensure_loader_started(FxPortState *s) {
    if (!s) return;
    uint32_t zero = 0u;
    if (!atomic_compare_exchange_strong_explicit(&s->loader_started, &zero, 1u,
            memory_order_acq_rel, memory_order_acquire))
        return;
    FxWorkerWait *bw = boot_ready_wait(s);
    if (bw && !atomic_load_explicit(&bw->initialized, memory_order_acquire)) (void)fx_worker_wait_init(bw, fx_platform_target(), 5u);
    FxWorkerWait *lw = fx_port_core_loader_wait(s);
    if (lw && !atomic_load_explicit(&lw->initialized, memory_order_acquire)) (void)fx_worker_wait_init(lw, fx_platform_target(), 10u);
    void *stack = fx_port_allocate(65536u + 16u);
    FxResult started = stack
        ? fx_port_task_start(&s->task, loader, s, (void *)(((uintptr_t)stack + 15u) & ~(uintptr_t)15u), 65536u)
        : FX_BUDGET;
    if (stack && (started == FX_OK || s->task.id >= 1)) {
        atomic_store_explicit(&s->task_stack, stack, memory_order_release);
        FxSharedAccounts *acc = fx_port_core_accounts(s);
        if (atomic_load_explicit(&acc->ready, memory_order_acquire))
            fx_retained_account(fx_shared_loader_account(acc), &s->stack_accounted, 65536u + 16u);
    } else if (stack) {
        fx_port_release(stack);
    }
    if (started != FX_OK) {
        FxStartupService *startup = fx_port_core_startup(s);
        atomic_store_explicit(&s->task_start_error, (uint32_t)started, memory_order_release);
        atomic_store(&startup->error, (uint32_t)started);
        atomic_store(&startup->phase, FX_STARTUP_IO_ERROR);
        atomic_store_explicit(&s->boot_settled, 1u, memory_order_release);
        signal_boot_ready(s);
    }
}

#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
static FxResult wait_boot_ready(void) {
    FxPortState *s = fx_port_state();
    if (!s) return FX_STATE;
    FxStartupService *startup = fx_port_core_startup(s);
    uint32_t start_err = atomic_load_explicit(&s->task_start_error, memory_order_acquire);
    if (start_err) { atomic_store_explicit(&s->nvm_replay_closed, 1u, memory_order_release); return (FxResult)start_err; }
    FxWorkerWait *bw = boot_ready_wait(s);
    uint64_t start = 0u, hz = 0u;
    __asm__ volatile("mrs %0,cntpct_el0; mrs %1,cntfrq_el0" : "=r"(start), "=r"(hz));
    uint64_t budget = hz ? (hz * 8u) : 0u;
    FxResult r = FX_TIMEOUT;
    for (uint32_t step = 0u; step < 1600u; ++step) {
        uint64_t ticket = (bw && atomic_load_explicit(&bw->initialized, memory_order_acquire) == 1u) ? fx_worker_wait_ticket(bw) : 0u;
        /* R95: Cancel/abort takes strict precedence over boot_settled. */
        if (fx_startup_service_shutting_down(startup) || fx_card_port_boot_aborted()) { r = FX_INTERRUPTED; break; }
        if (atomic_load_explicit(&s->boot_settled, memory_order_acquire)) {
            start_err = atomic_load_explicit(&s->task_start_error, memory_order_acquire);
            r = start_err ? (FxResult)start_err : FX_OK; break;
        }
        if (budget) {
            uint64_t cur = 0u;
            __asm__ volatile("mrs %0,cntpct_el0" : "=r"(cur));
            if (cur - start >= budget) { r = FX_TIMEOUT; break; }
        }
        if (bw && atomic_load_explicit(&bw->initialized, memory_order_acquire) == 1u) {
            uint32_t expired = 0u;
            if (fx_worker_wait_step(bw, ticket, 5u, &expired) == FX_OK) continue;
        }
        if (fx_port_task_delay_ticks(1u) != FX_OK) { r = FX_IO; break; }
    }
    atomic_store_explicit(&s->nvm_replay_closed, 1u, memory_order_release);
    return r;
}

FxResult fx_port_card_port_attach(void) {
    FxPortState *s = fx_port_ensure_early_state();
    if (!s) return FX_BUDGET;
    fx_port_ensure_loader_started(s);
    FxResult r = wait_boot_ready();
    fx_port_try_install_menu();
    return r;
}
#endif

static void handle_shutdown_event(void) {
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->install) fx_card_port_notify_shutdown();
#endif
    FxPortState *s = fx_port_state();
    if (!s) return;
    FxStartupService *startup = fx_port_core_startup(s);
    uint32_t ep = fx_startup_service_begin_shutdown(startup);
    signal_boot_ready(s);
    FxWorkerWait *lw = fx_port_core_loader_wait(s);
    if (lw && atomic_load_explicit(&lw->initialized, memory_order_acquire) == 1u) fx_worker_wait_signal(lw);
    if (atomic_load_explicit(&s->loader_started, memory_order_acquire) &&
        !atomic_load_explicit(&s->task_start_error, memory_order_acquire)) {
        for (uint32_t i = 0u; i < 60u && !fx_startup_service_shutdown_completed(startup, ep); ++i) {
            if (!fx_sd_same_active(&startup->shutdown_epoch, ep)) break;
            (void)fx_port_task_delay_ticks(33u);
        }
    }
    fx_startup_service_end_cleanup(startup, ep);
}

static void handle_shutdown_cancel_event(void) {
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->install) fx_card_port_cancel_shutdown();
#endif
    FxPortState *s = fx_port_state();
    if (!s) return;
    FxStartupService *startup = fx_port_core_startup(s);
    if (fx_startup_service_shutting_down(startup))
        (void)fx_startup_service_cancel_shutdown(startup);
    /* R96-97: resume already-opened Module Manager on SHUTDOWN_CANCEL. */
    FxNativeModules *m = atomic_load_explicit(&s->management, memory_order_acquire);
    if (m) fx_module_manager_resume(&m->manager);
}

uint64_t fx_port_system_dispatch(void *message, uint32_t sync) {
    const FxPortBoardProfile *b = fx_port_board();
    uint32_t event = message ? *(const uint32_t *)((const uint8_t *)message + 32u) : UINT32_MAX;
    if (b && event == b->evt_shutdown)
        handle_shutdown_event();
    else if (b && event == b->evt_shutdown_cancel)
        handle_shutdown_cancel_event();
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    const FxPortServicesV4 *svc = fx_core_services();
    int is_ready_evt = b && (event == b->evt_all_app_ready || event == b->evt_app_ready_sync ||
                             event == b->evt_app_ready || event == b->evt_card_mount);
    if (is_ready_evt && svc && svc->install)
        fx_card_port_wait_boot();
#endif
    uint64_t r = fx_port_hal()->comm.system_original(message, sync);
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    if (is_ready_evt)
        fx_port_try_install_menu();
#else
    if (b && event == b->evt_app_ready)
        fx_port_try_install_menu();
#endif
    if (b && (event == b->evt_all_app_ready || event == b->evt_app_ready_sync || event == b->evt_app_ready)) {
        FxPortState *s = fx_port_state();
        if (s) atomic_store_explicit(&s->nvm_replay_closed, 1u, memory_order_release);
    }
    if (b && event == b->evt_card_mount) {
        FxPortState *s = fx_port_state();
        if (s) {
            FxStartupService *st = fx_port_core_startup(s);
            atomic_store_explicit(&s->dir_snap_dirty, 1u, memory_order_release);
            if (fx_startup_files_clear_dir_hint) fx_startup_files_clear_dir_hint(&st->io);
            atomic_store_explicit(&st->inspect_requested, 1u, memory_order_release);
            FxWorkerWait *lw = fx_port_core_loader_wait(s);
            if (lw && atomic_load_explicit(&lw->initialized, memory_order_acquire) == 1u) fx_worker_wait_signal(lw);
        }
    }
    return r;
}
