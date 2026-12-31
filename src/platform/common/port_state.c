#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_native_scene.h"
#include "fenestra_nvm_guard.h"
#if defined(__aarch64__)
static inline void port_dmb_ish(void) { __asm__ volatile("dmb ish" ::: "memory"); }
static inline uint64_t port_cntpct(void) { uint64_t t = 1u; __asm__ volatile("mrs %0,cntpct_el0" : "=r"(t)); return t; }
#else
static inline void port_dmb_ish(void) { __asm__ volatile("" ::: "memory"); }
static inline uint64_t port_cntpct(void) { return 1u; }
#endif
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
extern uintptr_t fx_card_port_state_get(void);
extern uintptr_t fx_card_port_state_publish(uintptr_t);
extern int fx_card_port_nvm_on_latch(void);
#endif

extern const uint8_t __fx_core_code_begin[], __fx_core_code_end[];

static const FxPortServicesV4 *port_services(void) {
    const FxPortServicesV4 *svc = fx_core_services();
#ifndef FX_UNIVERSAL_CORE
    if (!svc) svc = &fx_port_services;
#endif
    return svc;
}

const FxPortHal *fx_port_hal(void) {
    const FxPortServicesV4 *svc = port_services();
    return svc ? svc->hal : 0;
}

const FxPortBoardProfile *fx_port_board(void) {
    const FxPortServicesV4 *svc = port_services();
    return svc ? svc->board : 0;
}

int32_t fx_port_raw_card_open(const char *p, uint32_t f, uint32_t a) {
    const FxPortBoardProfile *b = fx_port_board();
    return (b && b->card_open)
        ? FX_PORT_FN(b->card_open, int32_t (*)(const char *, uint32_t, uint32_t))(p, f, a) : -1;
}

uint32_t fx_port_raw_card_unlink(const char *p) {
    const FxPortBoardProfile *b = fx_port_board();
    return (b && b->card_unlink)
        ? FX_PORT_FN(b->card_unlink, uint32_t (*)(const char *))(p) : UINT32_C(0x80000001);
}

uint32_t fx_port_raw_card_dir_open(const char *p, int32_t *fd) {
    const FxPortBoardProfile *b = fx_port_board();
    return (b && b->card_dir_open)
        ? FX_PORT_FN(b->card_dir_open, uint32_t (*)(const char *, int32_t *))(p, fd) : UINT32_C(0x80000001);
}

uint32_t fx_port_raw_card_dir_next(int32_t fd, void *buf) {
    const FxPortBoardProfile *b = fx_port_board();
    return (b && b->card_dir_next)
        ? FX_PORT_FN(b->card_dir_next, uint32_t (*)(int32_t, void *))(fd, buf) : UINT32_C(0x80000001);
}

uint32_t fx_port_raw_card_rename(const char *a, const char *b_path) {
    const FxPortBoardProfile *b = fx_port_board();
    return (b && b->card_rename)
        ? FX_PORT_FN(b->card_rename, uint32_t (*)(const char *, const char *))(a, b_path) : UINT32_C(0x80000001);
}

uint32_t fx_port_ui_text_base(void) {
    return FX_PORT_TEXT_BASE + 26u;
}
uint32_t fx_port_about_text_base(void) { return fx_port_ui_text_base() + FX_NATIVE_UI_TEXTS; }
uint32_t fx_port_module_text_base(void) { return fx_port_about_text_base() + FX_ABOUT_TEXT_COUNT; }
uint32_t fx_port_text_count(void) { return fx_port_module_text_base() - FX_PORT_TEXT_BASE; }

FxNativePage *fx_port_stock_page(uint32_t group, uint32_t id) {
    const FxPortBoardProfile *b = fx_port_board();
    if (!b || !b->page_roots || group > 6u) return 0;
    uintptr_t root = ((volatile uintptr_t *)b->page_roots)[group];
    return root ? (FxNativePage *)(root + (id & 65535u) * sizeof(FxNativePage)) : 0;
}

void *fx_port_allocate(uint32_t bytes) {
    const FxPortServicesV4 *svc = port_services();
    if (svc && svc->callbacks.allocate) return svc->callbacks.allocate(bytes, 0u);
    const FxPortBoardProfile *b = svc ? svc->board : 0;
    return (b && b->heap_allocate) ? FX_PORT_FN(b->heap_allocate, void *(*)(uint32_t, uint32_t))(bytes, 0u) : 0;
}

void fx_port_release(void *memory) {
    if (!memory) return;
    const FxPortServicesV4 *svc = port_services();
    if (svc && svc->callbacks.release) { svc->callbacks.release(memory); return; }
    const FxPortBoardProfile *b = svc ? svc->board : 0;
    if (b && b->heap_release) FX_PORT_FN(b->heap_release, void (*)(void *))(memory);
}

void *fx_port_map_allocate(void *context, uint32_t bytes) {
    (void)context;
    return fx_port_allocate(bytes);
}

void fx_port_map_release(void *context, void *memory) {
    (void)context;
    fx_port_release(memory);
}

uint32_t fx_port_noop(void *p) {
    (void)p;
    return 1u;
}

FxPortState *fx_port_state(void) {
    const FxPortHal *hal = fx_port_hal();
    const FxPortBoardProfile *b = fx_port_board();
    if (!hal || !b) return 0;
    uint32_t magic = hal->menu.state_magic;
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    uintptr_t early = fx_card_port_state_get();
    if (early && !(early & 7u) && early >= b->ddr_min && early <= b->ddr_max - sizeof(FxPortState)) {
        FxPortState *s = (FxPortState *)early;
        if (s->magic == magic && atomic_load_explicit(&s->installed, memory_order_acquire))
            return s;
    }
#endif
    FxNativePage *p = fx_port_stock_page(2u, b->setup_page_id);
    if (!p || (uintptr_t)p < b->ddr_min || (uintptr_t)p > b->ddr_max - sizeof(FxNativePage) ||
        p->descriptor == b->setup_descriptor)
        return 0;
    uintptr_t a = p->descriptor;
    if ((a & 7u) || a < b->ddr_min || a > b->ddr_max - sizeof(FxPortState))
        return 0;
    port_dmb_ish();
    FxPortState *s = (FxPortState *)a;
    return s->magic == magic && atomic_load_explicit(&s->installed, memory_order_acquire) ? s : 0;
}

int fx_port_menu_ui_ready(void) {
    FxPortState *s = fx_port_state();
    return s && atomic_load_explicit(&s->menu_attached, memory_order_acquire) != 0u;
}

/* --- Core ABI v4 opaque Core-owned runtime accessors --- */
FxCoreRuntime *fx_port_runtime_anchor(void) {
    FxPortState *s = fx_port_state();
    return s ? s->runtime : 0;
}
FxNativeMenu *fx_port_core_menu(FxPortState *s) { return s ? (FxNativeMenu *)fx_core_subsys(s->runtime, FX_CORE_SUB_MENU) : 0; }
FxNativeMenu *fx_port_core_wonder(FxPortState *s) { return s ? (FxNativeMenu *)fx_core_subsys(s->runtime, FX_CORE_SUB_WONDER) : 0; }
FxHookRegistry *fx_port_core_hooks(FxPortState *s) { return s ? (FxHookRegistry *)fx_core_subsys(s->runtime, FX_CORE_SUB_HOOKS) : 0; }
FxNativeMappingRegistry *fx_port_core_mappings(FxPortState *s) { return s ? (FxNativeMappingRegistry *)fx_core_subsys(s->runtime, FX_CORE_SUB_MAPPINGS) : 0; }
FxNativeUiDispatch *fx_port_core_ui_dispatch(FxPortState *s) { return s ? (FxNativeUiDispatch *)fx_core_subsys(s->runtime, FX_CORE_SUB_UI_DISPATCH) : 0; }
FxNativeUiSpace *fx_port_core_ui_space(FxPortState *s) { return s ? (FxNativeUiSpace *)fx_core_subsys(s->runtime, FX_CORE_SUB_UI_SPACE) : 0; }
FxStartupService *fx_port_core_startup(FxPortState *s) { return s ? (FxStartupService *)fx_core_subsys(s->runtime, FX_CORE_SUB_STARTUP) : 0; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { return s ? (FxStartupFiles *)fx_core_subsys(s->runtime, FX_CORE_SUB_STARTUP_FILES) : 0; }
FxPtp *fx_port_core_ptp(FxPortState *s) { return s ? (FxPtp *)fx_core_subsys(s->runtime, FX_CORE_SUB_PTP) : 0; }
FxRtos *fx_port_core_rtos(FxPortState *s) { return s ? (FxRtos *)fx_core_subsys(s->runtime, FX_CORE_SUB_RTOS) : 0; }
FxLinuxBridge *fx_port_core_linux(FxPortState *s) { return s ? (FxLinuxBridge *)fx_core_subsys(s->runtime, FX_CORE_SUB_LINUX) : 0; }
FxNativeFont *fx_port_core_font(FxPortState *s) { return s ? (FxNativeFont *)fx_core_subsys(s->runtime, FX_CORE_SUB_FONT) : 0; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { return s ? (FxTextRegions *)fx_core_subsys(s->runtime, FX_CORE_SUB_TEXT_REGIONS) : 0; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) {
    return (s && slot < FX_CORE_TEXT_SLOT_COUNT)
        ? (FxTextRegion *)fx_core_subsys(s->runtime, FX_CORE_SUB_TEXT_SLOT_0 + slot) : 0;
}
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { return s ? (FxSharedAccounts *)fx_core_subsys(s->runtime, FX_CORE_SUB_ACCOUNTS) : 0; }
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) { return s ? (FxCapacityRegistry *)fx_core_subsys(s->runtime, FX_CORE_SUB_CAPACITY) : 0; }
FxNativeCapacityDomains *fx_port_core_capacity_domains(FxPortState *s) { return s ? (FxNativeCapacityDomains *)fx_core_subsys(s->runtime, FX_CORE_SUB_CAPACITY_DOMAINS) : 0; }
FxNativeApps *fx_port_core_apps_storage(FxPortState *s) { return s ? (FxNativeApps *)fx_core_subsys(s->runtime, FX_CORE_SUB_APPS_STORAGE) : 0; }
FxWorkerWait *fx_port_core_loader_wait(FxPortState *s) { return s ? (FxWorkerWait *)fx_core_subsys(s->runtime, FX_CORE_SUB_LOADER_WAIT) : 0; }
FxWorkerWait *fx_port_core_boot_wait(FxPortState *s) { return s ? (FxWorkerWait *)fx_core_subsys(s->runtime, FX_CORE_SUB_BOOT_WAIT) : 0; }
FxLoadTiming *fx_port_core_load_timing(FxPortState *s) { return s ? (FxLoadTiming *)fx_core_subsys(s->runtime, FX_CORE_SUB_LOAD_TIMING) : 0; }

const FxNativeEvent *fx_port_nav_table(const FxPortState *s) {
    const FxPortHal *hal = fx_port_hal();
    if (hal && hal->menu.nav_compact_prefix)
        return s->navigation;
    const FxPortBoardProfile *b = fx_port_board();
    return b ? (const FxNativeEvent *)b->menu_nav_table : 0;
}

FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *template_row, uint64_t back) {
    const FxPortMenuBundle *m = &fx_port_hal()->menu;
    const FxPortBoardProfile *b = fx_port_board();
    FxNativeMenuProfile profile = {
        parent, template_row, fx_port_nav_table(s),
        m->nav_terminal, m->nav_back_event,
        {m->nav_select_events[0], m->nav_select_events[1], m->nav_select_events[2], m->nav_select_events[3]},
        b ? b->menu_stay_selector : 0u, back
    };
    return profile;
}

FxPtp *fx_port_menu_ptp(void) { return fx_port_core_ptp(fx_port_state()); }
FxRtos *fx_port_menu_rtos(void) { return fx_port_core_rtos(fx_port_state()); }
FxLinuxBridge *fx_port_menu_linux(void) { return fx_port_core_linux(fx_port_state()); }

int fx_port_menu_ptp_active(void) {
    FxPortState *s = fx_port_state();
    return s && !fx_startup_service_shutting_down(fx_port_core_startup(s));
}

FxObservation *fx_port_menu_observation(int create) {
    FxPortState *s = fx_port_state();
    if (!s) return 0;
    FxObservation *obs = atomic_load_explicit(&s->observation, memory_order_acquire);
    if (obs || !create) return obs;
    FxObservation *fresh = fx_port_allocate((uint32_t)sizeof(*fresh));
    if (!fresh) return 0;
    fx_observation_init(fresh);
    FxObservation *expected = 0;
    if (!atomic_compare_exchange_strong_explicit(&s->observation, &expected, fresh,
            memory_order_acq_rel, memory_order_acquire)) {
        fx_port_release(fresh);
        return expected;
    }
    uint64_t t = port_cntpct();
    atomic_store_explicit(&s->observation_boot, t ? t : 1u, memory_order_release);
    return fresh;
}

uint64_t fx_port_menu_observation_boot(void) {
    FxPortState *s = fx_port_state();
    if (!s) return 1u;
    uint64_t b = atomic_load_explicit(&s->observation_boot, memory_order_acquire);
    return b ? b : 1u;
}

uint64_t fx_port_menu_observation_disconnect_epoch(int bump) {
    FxPortState *s = fx_port_state();
    if (!s) return 0u;
    if (bump) return atomic_fetch_add_explicit(&s->observation_disconnect, 1u, memory_order_acq_rel) + 1u;
    return atomic_load_explicit(&s->observation_disconnect, memory_order_acquire);
}

int fx_port_nvm_allow_ram_replay(void) {
    FxPortState *s = fx_port_state();
    return !(s && (atomic_load_explicit(&s->boot_settled, memory_order_acquire) ||
                   atomic_load_explicit(&s->nvm_replay_closed, memory_order_acquire)));
}

int fx_port_nvm_shutting_down(void) {
    FxPortState *s = fx_port_state();
    FxStartupService *st = s ? fx_port_core_startup(s) : 0;
    return st && fx_startup_service_shutting_down(st);
}

int fx_port_nvm_guard_latch(void) {
    FxPortState *s = fx_port_state();
    const FxPortBoardProfile *b = fx_port_board();
    if (!s || !b) return FX_STATE;
    for (uint32_t spins = 0u; spins < 6000u; ++spins) {
        uint32_t cur = atomic_load_explicit(&s->nvm_guard_latched, memory_order_acquire);
        if (cur == 1u) return FX_OK;
        if (fx_port_nvm_shutting_down()) return FX_STATE;
        if (cur == 2u) {
            if (b->task_delay) (void)FX_PORT_FN(b->task_delay, int32_t (*)(uint32_t))(1u);
            continue;
        }
        uint32_t zero = 0u;
        if (atomic_compare_exchange_weak_explicit(&s->nvm_guard_latched, &zero, 2u,
                memory_order_acq_rel, memory_order_acquire)) {
            int rc = FX_OK;
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
            const FxPortServicesV4 *svc = port_services();
            if (svc && svc->nvm) rc = fx_card_port_nvm_on_latch();
#endif
            if (rc != FX_OK) {
                atomic_store_explicit(&s->nvm_guard_latched, 0u, memory_order_release);
                return rc;
            }
            port_dmb_ish();
            atomic_store_explicit(&s->nvm_guard_latched, 1u, memory_order_release);
            return FX_OK;
        }
    }
    return FX_BUSY;
}

int fx_port_nvm_guard_active(void) {
    FxPortState *s = fx_port_state();
    return s && atomic_load_explicit(&s->nvm_guard_latched, memory_order_acquire) == 1u;
}

#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
int fx_port_safe_format_enabled(void) {
    FxPortState *s = fx_port_state();
    return !s || !atomic_load_explicit(&s->safe_format_off, memory_order_acquire);
}
#endif

void fx_port_module_fault(FxPlatformOwner *owner, FxResult error) {
    if (error == FX_OK) error = FX_INTEGRITY;
    int latched = fx_owner_latch_fault(owner, error);
    if (!latched) return;
    FxPortState *s = fx_port_state();
    if (!s || !owner) return;
    uint32_t count = atomic_load_explicit(&s->modules, memory_order_acquire);
    int found = 0, stop_edge = 0;
    fx_port_slot_read_enter(s);
    for (uint32_t i = 0u; i < count; ++i) {
        if (fx_port_slot_owner(s, i) == owner) {
            found = 1;
            FxPortModuleWorker *w = fx_port_slot_worker(s, i);
            FxResident *res = fx_port_slot_resident(s, i);
            if (res)
                stop_edge = fx_resident_request_stop_edge(res, 1u);
            else if (w)
                fx_port_worker_shutdown(w);
            break;
        }
    }
    fx_port_slot_read_leave(s);
    FxWorkerWait *wait = fx_port_core_loader_wait(s);
    if (latched == 1 || stop_edge || !found) {
        uintptr_t cb = atomic_load_explicit(&owner->wake_callback, memory_order_acquire);
        if (cb && owner->wake_context == wait) {
            fx_platform_wake(owner);
        } else {
            if (wait && atomic_load_explicit(&wait->initialized, memory_order_acquire) == 1u) fx_worker_wait_signal(wait);
            if (cb) fx_platform_wake(owner);
        }
    }
}

FxAccountState *fx_native_shared_accounts(void) {
    FxSharedAccounts *a = fx_port_core_accounts(fx_port_state());
    return a && atomic_load_explicit(&a->ready, memory_order_acquire) ? &a->state : 0;
}

FxCapacityRegistry *fx_native_capacity_registry(void) {
    FxCapacityRegistry *c = fx_port_core_capacity(fx_port_state());
    return c && atomic_load_explicit(&c->ready, memory_order_acquire) ? c : 0;
}

static int id_equal(const char *a, const char *b) {
    if (!a || !b) return 0;
    for (uint32_t i = 0u; i < FX_MODULE_ID_BYTES; ++i) {
        if (a[i] != b[i]) return 0;
        if (!a[i]) return 1;
    }
    return 1;
}

void fx_port_finished_record(FxPortState *s, uint32_t slot_id, FxPortModuleWorker *w,
                             const char *id, uint32_t final_phase, uint32_t final_err) {
    if (!s || !s->finished || slot_id >= s->capacity) return;
    FxPortFinishedSlot *f = &s->finished[slot_id];
    atomic_store_explicit(&f->ready, 0u, memory_order_release);
    f->final_phase = final_phase;
    f->final_error = final_err;
    f->invocations = f->ctx_checks = f->ctx_errors = 0u;
    f->el0_entries = f->el0_exits = f->faults = 0u;
    f->mod_bytes = f->pkg_bytes = f->entry_offset = 0u;
    f->esr = f->elr = f->far = f->hw_irq = 0u;
    if (w) {
        const FxPortExecDiagnostics *d = fx_port_worker_diagnostics(w);
        if (d) {
            const FxPortExecContext *ec = (const FxPortExecContext *)d;
            f->invocations = d->invocations;
            f->ctx_checks = d->context_checks;
            f->ctx_errors = d->context_errors;
            f->el0_entries = ec->user_entries;
            f->el0_exits = ec->user_exits;
            f->faults = d->faults;
            f->esr = d->esr;
            f->elr = d->elr;
            f->far = d->far;
            f->hw_irq = ec->continuation[35];
        }
        const uint8_t *st = 0;
        (void)fx_port_worker_image_region(w, &st, &f->mod_bytes, &f->entry_offset, &f->pkg_bytes);
    }
    fx_port_copy_id(f->id, id);
    uint32_t tag = (final_phase == FX_PORT_WORKER_FINISHED && id && id[0]) ? 1u : 2u;
    atomic_store_explicit(&f->ready, tag, memory_order_release);
}

int fx_port_stop_retained_service(FxPortServices *svc) {
    if (!svc) return 0;
    FxResult sr = fx_port_service_stop(svc, 0u);
    fx_native_scene_poll(&svc->platform);
    return sr == FX_BUSY || fx_native_scene_needs_poll(&svc->platform);
}

uint32_t fx_port_module_loaded(const char *id) {
    FxPortState *s = fx_port_state();
    if (!s || atomic_load(&s->phase) != 2u) return 0u;
    uint32_t count = atomic_load_explicit(&s->modules, memory_order_acquire);
    uint32_t loaded = 0u;
    fx_port_slot_read_enter(s);
    for (uint32_t i = 0u; i < count && !loaded; ++i) {
        FxResident *res = fx_port_slot_resident(s, i);
        if (res && id_equal(fx_resident_identity(res), id)) {
            loaded = fx_resident_phase(res) == FX_RESIDENT_RUNNING ? 1u : 0u;
            break;
        }
        FxPortModuleWorker *w = fx_port_slot_worker(s, i);
        if (w && id_equal(fx_port_worker_identity(w), id)) {
            uint32_t phase = fx_port_worker_phase(w);
            loaded = (phase == FX_PORT_WORKER_ACTIVE || phase == FX_PORT_WORKER_FINISHED) ? 1u : 0u;
            break;
        }
        if (s->finished && atomic_load_explicit(&s->finished[i].ready, memory_order_acquire) == 1u &&
            id_equal(s->finished[i].id, id)) {
            loaded = 1u;
            break;
        }
    }
    fx_port_slot_read_leave(s);
    return loaded;
}

#ifndef FX_UNIVERSAL_CORE
void fx_native_module_fault(FxPlatformOwner *owner, FxResult error) { fx_port_module_fault(owner, error); }
FxHookRegistry *fx_native_hooks(void) { return fx_port_core_hooks(fx_port_state()); }
FxNativeMappingRegistry *fx_native_mappings(void) { return fx_port_core_mappings(fx_port_state()); }
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return fx_port_core_ui_dispatch(fx_port_state()); }
FxNativeApps *fx_native_apps_domain(void) {
    FxPortState *s = fx_port_state();
    return s ? atomic_load_explicit(&s->apps, memory_order_acquire) : 0;
}
FxModuleBus *fx_native_module_bus(void) {
    FxPortState *s = fx_port_state();
    if (!s) return 0;
    FxModuleBus *b = fx_core_module_bus();
    if (b) atomic_store_explicit(&s->bus, b, memory_order_release);
    return b;
}
uint32_t fx_native_module_loaded(const char *id) { return fx_port_module_loaded(id); }
#endif

static void release_owned_early_runtime(FxCoreRuntime *rt, int owned_rt, const FxPortState *winner) {
    if (!rt || !owned_rt) return;
    if (winner && winner->runtime == rt) return;
    FxPortState *live = fx_port_state();
    if (live && live->runtime == rt) return;
    fx_core_runtime_release(rt);
}

FxPortState *fx_port_ensure_early_state(void) {
    FxPortState *existing = fx_port_state();
    if (existing) return existing;
    const FxPortServicesV4 *svc = fx_core_services();
#ifndef FX_UNIVERSAL_CORE
    if (!svc) svc = &fx_port_services;
#endif
    if (!svc || !svc->hal || !svc->board) return 0;
    int owned_rt = 0;
    FxCoreRuntime *rt = fx_core_runtime_acquire(svc, &owned_rt);
    if (!rt) return 0;
    FxPortState *s = fx_port_allocate((uint32_t)sizeof(*s));
    if (!s) {
        release_owned_early_runtime(rt, owned_rt, 0);
        return 0;
    }
    memset(s, 0, sizeof(*s));
    s->runtime = rt;
    const FxPortBoardProfile *b = svc->board;
    FxStartupService *startup = fx_port_core_startup(s);
    FxStartupFiles *sf = fx_port_core_startup_files(s);
    FxTextRegions *tr = fx_port_core_text_regions(s);
    fx_startup_service_init(startup, b->record_identity,
        (FxStartupBackend){s, fx_port_start_modules, fx_port_startup_health,
                           fx_port_startup_stop, fx_port_startup_token});
    const FxStartupFileProfile *sf_prof = fx_port_startup_file_profile(s);
    *sf = (FxStartupFiles){
        .profile = sf_prof,
        .shutdown_epoch = &startup->shutdown_epoch,
        .observer = fx_capacity_file_observer(fx_port_core_capacity(s))
    };
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    FxImageBounds img = {0};
    fx_core_image_bounds(&img);
    FxResult tr_ok = (!sf_prof) ? FX_BUDGET : fx_startup_files(&startup->io, sf);
    if (tr_ok == FX_OK)
        tr_ok = fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_STATE), s, sizeof(*s));
    if (tr_ok == FX_OK && img.port_rx_end > img.port_rx_begin)
        tr_ok = fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_IMAGE),
                                    (const void *)img.port_rx_begin, img.port_rx_end - img.port_rx_begin);
    if (tr_ok == FX_OK && img.core_rx_end > img.core_rx_begin)
        tr_ok = fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_CORE),
                                    (const void *)img.core_rx_begin, img.core_rx_end - img.core_rx_begin);
    if (tr_ok != FX_OK) {
        release_owned_early_runtime(s->runtime, owned_rt, 0);
        fx_port_release(s);
        return 0;
    }
#else
    if (!sf_prof || fx_startup_files(&startup->io, sf) != FX_OK ||
        fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_STATE), s, sizeof(*s)) != FX_OK ||
        fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_IMAGE), __fx_core_code_begin,
                            (uintptr_t)__fx_core_code_end - (uintptr_t)__fx_core_code_begin) != FX_OK) {
        release_owned_early_runtime(s->runtime, owned_rt, 0);
        fx_port_release(s);
        return 0;
    }
#endif
    fx_port_ptp_init(fx_port_core_ptp(s));
    fx_port_core_ui_dispatch(s)->text_regions = tr;
    s->magic = svc->hal->menu.state_magic;
    atomic_store_explicit(&s->installed, 1u, memory_order_release);
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
    if (svc->install) {
        uintptr_t published = fx_card_port_state_publish((uintptr_t)s);
        if (published && published != (uintptr_t)s) {
            release_owned_early_runtime(s->runtime, owned_rt, (const FxPortState *)published);
            fx_port_release(s);
            return (FxPortState *)published;
        }
    }
#endif
    return s;
}

void fx_port_release_unanchored_state(FxPortState *s, int created_unanchored) {
#if !defined(FX_UNIVERSAL_CORE) && !defined(FX_CARD_PORT_INPUTS)
    if (s && created_unanchored) {
        FxNativeTextBank *tb = atomic_exchange_explicit(&s->text_bank, 0, memory_order_acq_rel);
        if (tb) fx_native_text_bank_destroy((FxIndexMemory){0, fx_port_map_allocate, fx_port_map_release}, tb);
        fx_core_runtime_release(s->runtime);
        fx_port_release(s);
    }
#else
    (void)s;
    (void)created_unanchored;
#endif
}

const uint32_t fx_port_menu_metadata[] = {
    UINT32_C(0x46504d4d), 4u, (uint32_t)sizeof(FxPortState),
    (uint32_t)offsetof(FxPortState, magic), (uint32_t)offsetof(FxPortState, phase),
    (uint32_t)offsetof(FxPortState, activation), (uint32_t)offsetof(FxPortState, error),
    (uint32_t)offsetof(FxPortState, modules), (uint32_t)offsetof(FxPortState, workers),
    (uint32_t)offsetof(FxPortState, services), (uint32_t)offsetof(FxPortState, management),
    (uint32_t)offsetof(FxPortState, bus), (uint32_t)offsetof(FxPortState, ui),
    (uint32_t)offsetof(FxPlatformOwner, native_ui)
};
