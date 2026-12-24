#include "port_state.h"
#include "fenestra_memory.h"
#include "fenestra_nvm_guard.h"
#ifdef FX_CARD_PORT_INPUTS
extern uintptr_t fx_card_port_state_get(void);
extern uintptr_t fx_card_port_state_publish(uintptr_t);
extern int fx_card_port_nvm_on_latch(void);
extern const FxNorCpuNativeProfile fx_card_nor_cpu_profile;
#endif

extern const uint8_t __fx_core_code_begin[], __fx_core_code_end[];

uint32_t fx_port_ui_text_base(void) {
    return FX_PORT_TEXT_BASE + 26u + fx_port_hal()->menu.feature_text_slots;
}
uint32_t fx_port_about_text_base(void) { return fx_port_ui_text_base() + FX_NATIVE_UI_TEXTS; }
uint32_t fx_port_module_text_base(void) { return fx_port_about_text_base() + FX_ABOUT_TEXT_COUNT; }
uint32_t fx_port_text_count(void) { return fx_port_module_text_base() - FX_PORT_TEXT_BASE; }

FxNativePage *fx_port_stock_page(uint32_t group, uint32_t id) {
    if (group > 6u) return 0;
    uintptr_t root = ((volatile uintptr_t *)(uintptr_t)FX_PORT_PAGE_ROOTS)[group];
    return root ? (FxNativePage *)(root + (id & 65535u) * sizeof(FxNativePage)) : 0;
}

void *fx_port_allocate(uint32_t bytes) {
    return FX_PORT_FN(FX_PORT_HEAP_ALLOCATE, void *(*)(uint32_t, uint32_t))(bytes, 0u);
}

void fx_port_release(void *memory) {
    FX_PORT_FN(FX_PORT_HEAP_RELEASE, void (*)(void *))(memory);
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
    uint32_t magic = fx_port_hal()->menu.state_magic;
#ifdef FX_CARD_PORT_INPUTS
    uintptr_t early = fx_card_port_state_get();
    if (early && !(early & 7u) && early >= FX_PORT_DDR_MIN && early <= FX_PORT_DDR_MAX - sizeof(FxPortState)) {
        FxPortState *s = (FxPortState *)early;
        if (s->magic == magic && atomic_load_explicit(&s->installed, memory_order_acquire))
            return s;
    }
#endif
    FxNativePage *p = fx_port_stock_page(2u, FX_PORT_SETUP_ID);
    if (!p || (uintptr_t)p < FX_PORT_DDR_MIN || (uintptr_t)p > FX_PORT_DDR_MAX - sizeof(FxNativePage) ||
        p->descriptor == FX_PORT_SETUP_DESCRIPTOR)
        return 0;
    uintptr_t a = p->descriptor;
    if ((a & 7u) || a < FX_PORT_DDR_MIN || a > FX_PORT_DDR_MAX - sizeof(FxPortState))
        return 0;
    __asm__ volatile("dmb ish" ::: "memory");
    FxPortState *s = (FxPortState *)a;
    return s->magic == magic && atomic_load_explicit(&s->installed, memory_order_acquire) ? s : 0;
}

int fx_port_menu_ui_ready(void) {
    FxPortState *s = fx_port_state();
    return s && atomic_load_explicit(&s->menu_attached, memory_order_acquire) != 0u;
}

/* --- v3-ready opaque Core-ABI struct accessors --- */
FxNativeMenu *fx_port_core_menu(FxPortState *s) { return s ? &s->core.core : 0; }
FxNativeMenu *fx_port_core_wonder(FxPortState *s) { return s ? &s->core.wonder : 0; }
FxHookRegistry *fx_port_core_hooks(FxPortState *s) { return s ? &s->core.hooks : 0; }
FxNativeMappingRegistry *fx_port_core_mappings(FxPortState *s) { return s ? &s->core.mappings : 0; }
FxNativeUiDispatch *fx_port_core_ui_dispatch(FxPortState *s) { return s ? &s->core.ui_dispatch : 0; }
FxNativeUiSpace *fx_port_core_ui_space(FxPortState *s) { return s ? &s->core.ui_space : 0; }
FxStartupService *fx_port_core_startup(FxPortState *s) { return s ? &s->core.startup : 0; }
FxStartupFiles *fx_port_core_startup_files(FxPortState *s) { return s ? &s->core.startup_files : 0; }
FxPtp *fx_port_core_ptp(FxPortState *s) { return s ? &s->core.ptp : 0; }
FxRtos *fx_port_core_rtos(FxPortState *s) { return s ? &s->core.rtos : 0; }
FxLinuxBridge *fx_port_core_linux(FxPortState *s) { return s ? &s->core.linux_bridge : 0; }
FxNativeFont *fx_port_core_font(FxPortState *s) { return s ? &s->core.font_scope : 0; }
FxTextRegions *fx_port_core_text_regions(FxPortState *s) { return s ? &s->core.text_regions : 0; }
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot) {
    if (!s) return 0;
    if (slot == FX_CORE_TEXT_SLOT_STATE) return &s->core.state_text_region;
    if (slot == FX_CORE_TEXT_SLOT_IMAGE) return &s->core.image_text_region;
    if (slot == FX_CORE_TEXT_SLOT_CORE) return &s->core.core_text_region;
    if (slot == FX_CORE_TEXT_SLOT_ABOUT) return &s->core.about_text_region;
    return 0;
}
FxSharedAccounts *fx_port_core_accounts(FxPortState *s) { return s ? &s->core.accounting : 0; }
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s) { return s ? &s->core.capacity_registry : 0; }
FxNativeCapacityDomains *fx_port_core_capacity_domains(FxPortState *s) { return s ? &s->core.capacity_domains : 0; }
FxNativeApps *fx_port_core_apps_storage(FxPortState *s) { return s ? &s->core.apps_storage : 0; }
FxWorkerWait *fx_port_core_loader_wait(FxPortState *s) { return s ? &s->core.loader_wait : 0; }
FxLoadTiming *fx_port_core_load_timing(FxPortState *s) { return s ? &s->core.load_timing : 0; }

const FxNativeEvent *fx_port_nav_table(const FxPortState *s) {
    const FxPortHal *hal = fx_port_hal();
    if (hal->menu.nav_compact_prefix)
        return s->navigation;
    return (const FxNativeEvent *)(uintptr_t)FX_PORT_MENU_NAV_TABLE;
}

FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *template_row, uint64_t back) {
    const FxPortMenuBundle *m = &fx_port_hal()->menu;
    FxNativeMenuProfile profile = {
        parent, template_row, fx_port_nav_table(s),
        m->nav_terminal, m->nav_back_event,
        {m->nav_select_events[0], m->nav_select_events[1], m->nav_select_events[2], m->nav_select_events[3]},
        FX_PORT_MENU_STAY_SELECTOR, back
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
    uint64_t t = 1u;
    __asm__ volatile("mrs %0,cntpct_el0" : "=r"(t));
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

int fx_port_nvm_guard_latch(void) {
    FxPortState *s = fx_port_state();
    if (!s) return FX_STATE;
    for (uint32_t spins = 0u; spins < 6000u; ++spins) {
        uint32_t cur = atomic_load_explicit(&s->nvm_guard_latched, memory_order_acquire);
        if (cur == 1u) return FX_OK;
        if (cur == 2u) { (void)FX_PORT_FN(FX_PORT_TASK_DELAY, int32_t (*)(uint32_t))(1u); continue; }
        uint32_t zero = 0u;
        if (atomic_compare_exchange_weak_explicit(&s->nvm_guard_latched, &zero, 2u,
                memory_order_acq_rel, memory_order_acquire)) {
            int rc = FX_OK;
#ifdef FX_CARD_PORT_INPUTS
            rc = fx_card_port_nvm_on_latch();
#endif
            if (rc != FX_OK) {
                atomic_store_explicit(&s->nvm_guard_latched, 0u, memory_order_release);
                return rc;
            }
            __asm__ volatile("dmb ish" ::: "memory");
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

#ifdef FX_CARD_PORT_INPUTS
int fx_port_safe_format_enabled(void) {
    FxPortState *s = fx_port_state();
    return !s || !atomic_load_explicit(&s->safe_format_off, memory_order_acquire);
}
#endif

void fx_native_module_fault(FxPlatformOwner *owner, FxResult error) {
    if (error == FX_OK) error = FX_INTEGRITY;
    int latched = fx_owner_latch_fault(owner, error);
    if (!latched) return;
    FxPortState *s = fx_port_state();
    if (!s || !owner) return;
    uint32_t count = atomic_load_explicit(&s->modules, memory_order_acquire);
    int found = 0, stop_edge = 0;
    for (uint32_t i = 0u; i < count; ++i) {
        if (s->owners && s->owners[i] == owner) {
            found = 1;
            if (s->residents && s->residents[i])
                stop_edge = fx_resident_request_stop_edge(s->residents[i], 1u);
            else if (s->workers && s->workers[i])
                fx_port_worker_shutdown(s->workers[i]);
            break;
        }
    }
    FxWorkerWait *wait = fx_port_core_loader_wait(s);
    if (latched == 1 || stop_edge || !found) {
        uintptr_t cb = atomic_load_explicit(&owner->wake_callback, memory_order_acquire);
        if (cb && owner->wake_context == wait) {
            fx_platform_wake(owner);
        } else {
            if (wait->initialized) fx_worker_wait_signal(wait);
            if (cb) fx_platform_wake(owner);
        }
    }
}

FxHookRegistry *fx_native_hooks(void) { return fx_port_core_hooks(fx_port_state()); }

FxAccountState *fx_native_shared_accounts(void) {
    FxSharedAccounts *a = fx_port_core_accounts(fx_port_state());
    return a && atomic_load_explicit(&a->ready, memory_order_acquire) ? &a->state : 0;
}

FxCapacityRegistry *fx_native_capacity_registry(void) {
    FxCapacityRegistry *c = fx_port_core_capacity(fx_port_state());
    return c && atomic_load_explicit(&c->ready, memory_order_acquire) ? c : 0;
}

FxNativeMappingRegistry *fx_native_mappings(void) { return fx_port_core_mappings(fx_port_state()); }
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return fx_port_core_ui_dispatch(fx_port_state()); }
FxNativeApps *fx_native_apps_domain(void) {
    FxPortState *s = fx_port_state();
    return s ? atomic_load_explicit(&s->apps, memory_order_acquire) : 0;
}

FxModuleBus *fx_native_module_bus(void) {
    FxPortState *s = fx_port_state();
    if (!s) return 0;
    FxModuleBus *b = atomic_load_explicit(&s->bus, memory_order_acquire);
    if (b) return b;
    b = fx_port_allocate((uint32_t)sizeof(*b));
    if (!b) return 0;
    memset(b, 0, sizeof(*b));
    FxSharedAccounts *acc = fx_port_core_accounts(s);
    if (atomic_load_explicit(&acc->ready, memory_order_acquire))
        b->metadata = fx_account_observer(&acc->bus);
    b->owner_queue = fx_account_bus_queues;
    fx_allocation_observe(b->metadata, (uint32_t)sizeof(*b), FX_ALLOC_REQUESTED);
    if (fx_module_bus_init(b, (FxIndexMemory){0, fx_port_map_allocate, fx_port_map_release}) != FX_OK) {
        FxAllocationObserver observer = b->metadata;
        fx_port_release(b);
        fx_allocation_observe(observer, (uint32_t)sizeof(*b), FX_ALLOC_FREE_PENDING);
        return 0;
    }
    FxModuleBus *zero = 0;
    if (!atomic_compare_exchange_strong_explicit(&s->bus, &zero, b, memory_order_release, memory_order_acquire)) {
        FxAllocationObserver observer = b->metadata;
        fx_port_release(b);
        fx_allocation_observe(observer, (uint32_t)sizeof(*b), FX_ALLOC_FREE_PENDING);
        return zero;
    }
    fx_allocation_observe(b->metadata, (uint32_t)sizeof(*b), FX_ALLOC_PUBLISHED);
    return b;
}

static int id_equal(const char *a, const char *b) {
    if (!a || !b) return 0;
    for (uint32_t i = 0u; i < FX_MODULE_ID_BYTES; ++i) {
        if (a[i] != b[i]) return 0;
        if (!a[i]) return 1;
    }
    return 1;
}

uint32_t fx_native_module_loaded(const char *id) {
    FxPortState *s = fx_port_state();
    if (!s || atomic_load(&s->phase) != 2u) return 0u;
    uint32_t count = atomic_load_explicit(&s->modules, memory_order_acquire);
    for (uint32_t i = 0u; i < count; ++i)
        if (s->residents[i] && id_equal(fx_resident_identity(s->residents[i]), id))
            return fx_resident_phase(s->residents[i]) == FX_RESIDENT_RUNNING ? 1u : 0u;
    for (uint32_t i = 0u; i < count; ++i)
        if (s->workers[i] && id_equal(fx_port_worker_identity(s->workers[i]), id)) {
            uint32_t phase = fx_port_worker_phase(s->workers[i]);
            return phase == FX_PORT_WORKER_ACTIVE || phase == FX_PORT_WORKER_FINISHED ? 1u : 0u;
        }
    return 0u;
}

FxPortState *fx_port_ensure_early_state(void) {
    FxPortState *existing = fx_port_state();
    if (existing) return existing;
    FxPortState *s = fx_port_allocate((uint32_t)sizeof(*s));
    if (!s) return 0;
    memset(s, 0, sizeof(*s));
    FxStartupService *startup = fx_port_core_startup(s);
    FxStartupFiles *sf = fx_port_core_startup_files(s);
    FxTextRegions *tr = fx_port_core_text_regions(s);
    fx_startup_service_init(startup, FX_TARGET_RECORD_IDENTITY,
        (FxStartupBackend){s, fx_port_start_modules, fx_port_startup_health,
                           fx_port_startup_stop, fx_port_startup_token});
    *sf = (FxStartupFiles){
        .profile = &fx_port_startup_file_profile,
        .shutdown_epoch = &startup->shutdown_epoch,
        .observer = fx_capacity_file_observer(fx_port_core_capacity(s))
    };
#ifdef FX_CARD_PORT_INPUTS
    FxImageBounds img = {0};
    fx_core_image_bounds(&img);
    if (fx_startup_files(&startup->io, sf) != FX_OK ||
        fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_STATE), s, sizeof(*s)) != FX_OK ||
        fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_IMAGE), (const void *)img.port_rx_begin,
                            img.port_rx_end - img.port_rx_begin) != FX_OK ||
        fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_CORE), (const void *)img.core_rx_begin,
                            img.core_rx_end - img.core_rx_begin) != FX_OK) {
        fx_port_release(s);
        return 0;
    }
#else
    if (fx_startup_files(&startup->io, sf) != FX_OK ||
        fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_STATE), s, sizeof(*s)) != FX_OK ||
        fx_text_regions_add(tr, fx_port_core_text_region(s, FX_CORE_TEXT_SLOT_IMAGE), __fx_core_code_begin,
                            (uintptr_t)__fx_core_code_end - (uintptr_t)__fx_core_code_begin) != FX_OK) {
        fx_port_release(s);
        return 0;
    }
#endif
    fx_port_ptp_init(fx_port_core_ptp(s));
    fx_port_core_ui_dispatch(s)->text_regions = tr;
    const FxPortHal *hal = fx_port_hal();
    if (hal->features && hal->features->on_state_init && !hal->features->on_state_init(s)) {
        fx_port_release(s);
        return 0;
    }
    s->magic = hal->menu.state_magic;
    atomic_store_explicit(&s->installed, 1u, memory_order_release);
#ifdef FX_CARD_PORT_INPUTS
    uintptr_t published = fx_card_port_state_publish((uintptr_t)s);
    if (published != (uintptr_t)s) {
        if (hal->features && hal->features->on_state_free) hal->features->on_state_free(s);
        fx_port_release(s);
        return (FxPortState *)published;
    }
#endif
    return s;
}

const uint32_t fx_native_ui_dispatch_metadata[10] = {
    0x46585544u, 2u, (uint32_t)offsetof(FxPortState, core.ui_dispatch), (uint32_t)sizeof(FxNativeUiDispatch),
    (uint32_t)offsetof(FxNativeUiDispatch, task), (uint32_t)offsetof(FxNativeUiDispatch, pending),
    (uint32_t)offsetof(FxNativeUiDispatch, running), (uint32_t)offsetof(FxNativeUiDispatch, submitted),
    (uint32_t)offsetof(FxNativeUiDispatch, completed), (uint32_t)offsetof(FxNativeUiDispatch, last_task)
};

const uint32_t fx_native_font_index_metadata[] = {
    0x46584649u, 1u,
    (uint32_t)offsetof(FxPortState, core.text_regions), (uint32_t)offsetof(FxPortState, core.font_scope),
    (uint32_t)sizeof(FxTextRegions), (uint32_t)offsetof(FxTextRegions, root),
    (uint32_t)offsetof(FxTextRegions, count), (uint32_t)offsetof(FxTextRegion, begin),
    (uint32_t)offsetof(FxTextRegion, end), (uint32_t)offsetof(FxTextRegionBranch, child),
    (uint32_t)offsetof(FxTextRegionBranch, prefix), (uint32_t)offsetof(FxTextRegionBranch, bit),
    (uint32_t)offsetof(FxNativeFont, error), (uint32_t)(sizeof(uintptr_t) * 8u)
};

static void *port_svc_allocate(uint32_t bytes, uint32_t flags) {
    return FX_PORT_FN(FX_PORT_HEAP_ALLOCATE, void *(*)(uint32_t, uint32_t))(bytes, flags);
}

static int32_t port_svc_delay_ms(uint32_t ms) {
    return FX_PORT_FN(FX_PORT_TASK_DELAY, int32_t (*)(uint32_t))(ms);
}

static uint64_t port_svc_now_ms(void) {
    uint64_t ticks = 0u, freq = 0u;
    __asm__ volatile("isb; mrs %0, cntpct_el0; mrs %1, cntfrq_el0" : "=&r"(ticks), "=r"(freq));
    if (!freq || freq > UINT64_MAX / 1000u) return 0u;
    return (ticks / freq) * 1000u + ((ticks % freq) * 1000u) / freq;
}

const FxPortServicesV3 fx_port_services = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = (uint32_t)sizeof(FxPortServicesV3),
    .callbacks = {
        .allocate = port_svc_allocate,
        .release = fx_port_release,
        .delay_ms = port_svc_delay_ms,
        .now_ms = port_svc_now_ms,
        .module_fault = fx_native_module_fault,
        .module_loaded = fx_native_module_loaded,
        .apps_flush_native = fx_native_apps_flush_native,
        .ui_flush_owner = fx_native_ui_flush_owner,
    },
    .display_ui = {
        .display = &fx_native_display_profile,
        .ui_dispatch = &fx_native_ui_dispatch_profile,
        .font = &fx_port_font_profile,
    },
    .comm = {
        .ptp = &fx_native_ptp_profile,
        .linux_ipc = &fx_native_linux_profile,
        .rtos = &fx_native_rtos_profile,
        .startup_files = &fx_port_startup_file_profile,
    },
    .nor = {
#ifdef FX_CARD_PORT_INPUTS
        .nor_cpu = &fx_card_nor_cpu_profile,
#else
        .nor_cpu = 0,
#endif
    },
};

const uint32_t fx_port_menu_metadata[] = {
    UINT32_C(0x46504d4d), 4u, (uint32_t)sizeof(FxPortState),
    (uint32_t)offsetof(FxPortState, magic), (uint32_t)offsetof(FxPortState, phase),
    (uint32_t)offsetof(FxPortState, activation), (uint32_t)offsetof(FxPortState, error),
    (uint32_t)offsetof(FxPortState, modules), (uint32_t)offsetof(FxPortState, workers),
    (uint32_t)offsetof(FxPortState, services), (uint32_t)offsetof(FxPortState, management),
    (uint32_t)offsetof(FxPortState, bus), (uint32_t)offsetof(FxPortState, ui),
    (uint32_t)offsetof(FxPlatformOwner, native_ui)
};
