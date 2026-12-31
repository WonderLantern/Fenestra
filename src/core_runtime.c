#include "internal/core_runtime_internal.h"
#include "internal/platform_ui_internal.h"
#include "fenestra_memory.h"
#include <stdatomic.h>

#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
static _Atomic(FxCoreRuntime *) fx_active_runtime;
static _Atomic(const FxPortServicesV4 *) fx_active_services;
#else
/* Standalone NOR-embedded XIP builds forbid .data/.bss: Port owns the heap
 * FxPortState anchor via fx_port_runtime_anchor() and const fx_port_services. */
extern FxCoreRuntime *fx_port_runtime_anchor(void);
extern const FxPortServicesV4 fx_port_services;
#endif

static void *svc_alloc(const FxPortServicesV4 *svc, uint32_t bytes, uint32_t flags) {
    if (!svc) return 0;
    if (svc->callbacks.allocate) return svc->callbacks.allocate(bytes, flags);
    if (svc->board && svc->board->heap_allocate)
        return ((void *(*)(uint32_t, uint32_t))(uintptr_t)svc->board->heap_allocate)(bytes, flags);
    return 0;
}

static void svc_free(const FxPortServicesV4 *svc, void *ptr) {
    if (!svc || !ptr) return;
    if (svc->callbacks.release) { svc->callbacks.release(ptr); return; }
    if (svc->board && svc->board->heap_release)
        ((void (*)(void *))(uintptr_t)svc->board->heap_release)(ptr);
}

static void *rt_map_allocate(void *context, uint32_t bytes) {
    return svc_alloc((const FxPortServicesV4 *)context, bytes, 0u);
}

static void rt_map_release(void *context, void *memory) {
    svc_free((const FxPortServicesV4 *)context, memory);
}

static int services_valid(const FxPortServicesV4 *svc) {
    if (!svc || svc->abi != FX_PORT_SERVICES_ABI || svc->bytes < (uint32_t)sizeof(FxPortServicesV4))
        return 0;
    int has_cb_heap = (svc->callbacks.allocate && svc->callbacks.release);
    int has_board_heap = (svc->board && svc->board->heap_allocate && svc->board->heap_release);
    return has_cb_heap || has_board_heap;
}

static FxCoreRuntime *alloc_runtime(const FxPortServicesV4 *services) {
    const uint32_t align = (uint32_t)(_Alignof(FxCoreRuntime) > 16u ? _Alignof(FxCoreRuntime) : 16u);
    void *raw = svc_alloc(services, (uint32_t)sizeof(FxCoreRuntime) + align, 0u);
    if (!raw) return 0;
    uintptr_t aligned = ((uintptr_t)raw + (align - 1u)) & ~(uintptr_t)(align - 1u);
    FxCoreRuntime *rt = (FxCoreRuntime *)aligned;
    memset(rt, 0, sizeof(*rt));
    rt->raw_alloc = raw;
    rt->services = services;
    rt->heap_owned = 1u;
    return rt;
}

static void teardown_runtime_bus(FxCoreRuntime *rt, const FxPortServicesV4 *svc) {
    FxModuleBus *b = atomic_exchange_explicit(&rt->bus, 0, memory_order_acq_rel);
    if (!b) return;
    for (uint32_t i = 0u; i < b->endpoints.issued; ++i) {
        FxModuleEndpoint *e = fx_slot_pool_at(&b->endpoints, i);
        if (e && e->owner) (void)fx_module_bus_stop(b, e->owner);
    }
    (void)fx_module_bus_destroy(b);
    svc_free(svc, b);
}

static void release_runtime_storage(FxCoreRuntime *rt) {
    if (!rt) return;
    const FxPortServicesV4 *svc = rt->services;
    teardown_runtime_bus(rt, svc);
    if (rt->target_bindings) {
        svc_free(svc, rt->target_bindings);
        rt->target_bindings = 0;
    }
    if (rt->heap_owned)
        svc_free(svc, rt->raw_alloc ? rt->raw_alloc : (void *)rt);
}

FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *services, int *owned_out) {
    if (owned_out) *owned_out = 0;
#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
    FxCoreRuntime *existing = atomic_load_explicit(&fx_active_runtime, memory_order_acquire);
    if (existing) {
        if (!atomic_load_explicit(&fx_active_services, memory_order_acquire) && services_valid(services))
            atomic_store_explicit(&fx_active_services, services, memory_order_release);
        return existing;
    }
    if (!services_valid(services)) return 0;
    FxCoreRuntime *rt = alloc_runtime(services);
    if (!rt) return 0;
    FxCoreRuntime *expected = 0;
    if (!atomic_compare_exchange_strong_explicit(&fx_active_runtime, &expected, rt,
            memory_order_acq_rel, memory_order_acquire)) {
        svc_free(services, rt->raw_alloc ? rt->raw_alloc : (void *)rt);
        return expected;
    }
    atomic_store_explicit(&fx_active_services, services, memory_order_release);
    if (owned_out) *owned_out = 1;
    return rt;
#else
    FxCoreRuntime *rt = fx_port_runtime_anchor();
    if (rt) return rt;
    if (!services_valid(services)) return 0;
    rt = alloc_runtime(services);
    if (rt && owned_out) *owned_out = 1;
    return rt;
#endif
}

FxResult fx_core_runtime_init(const FxPortServicesV4 *services) {
    if (!services_valid(services)) return FX_ARGUMENT;
#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
    return fx_core_runtime_acquire(services, 0) ? FX_OK : FX_BUDGET;
#else
    return FX_OK;
#endif
}

FxCoreRuntime *fx_core_runtime_ensure(const FxPortServicesV4 *services) {
    return fx_core_runtime_acquire(services, 0);
}

void fx_core_runtime_release(FxCoreRuntime *runtime) {
    if (!runtime) return;
#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
    FxCoreRuntime *expected = runtime;
    if (atomic_compare_exchange_strong_explicit(&fx_active_runtime, &expected, 0,
            memory_order_acq_rel, memory_order_acquire)) {
        atomic_store_explicit(&fx_active_services, 0, memory_order_release);
    }
#endif
    release_runtime_storage(runtime);
}

void fx_core_runtime_bind(FxCoreRuntime *runtime, const FxPortServicesV4 *services) {
#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
    if (!runtime && !services) {
        atomic_store_explicit(&fx_active_services, 0, memory_order_release);
        FxCoreRuntime *old = atomic_exchange_explicit(&fx_active_runtime, 0, memory_order_acq_rel);
        if (old) release_runtime_storage(old);
        return;
    }
    if (runtime && services) runtime->services = services;
    atomic_store_explicit(&fx_active_services, services, memory_order_release);
    atomic_store_explicit(&fx_active_runtime, runtime, memory_order_release);
#else
    (void)runtime;
    (void)services;
#endif
}

FxCoreRuntime *fx_core_runtime(void) {
#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
    return atomic_load_explicit(&fx_active_runtime, memory_order_acquire);
#else
    return fx_port_runtime_anchor();
#endif
}

const FxPortServicesV4 *fx_core_services(void) {
#if defined(FX_UNIVERSAL_CORE) || !defined(FX_FREESTANDING)
    const FxPortServicesV4 *svc = atomic_load_explicit(&fx_active_services, memory_order_acquire);
    if (svc) return svc;
    FxCoreRuntime *rt = atomic_load_explicit(&fx_active_runtime, memory_order_acquire);
    return rt ? rt->services : 0;
#else
    return &fx_port_services;
#endif
}

uint32_t fx_core_runtime_bytes(void) {
    return (uint32_t)sizeof(FxCoreRuntime);
}

static const uint32_t fx_core_sub_offsets[FX_CORE_SUB_COUNT] = {
    [FX_CORE_SUB_MENU]             = (uint32_t)offsetof(FxCoreRuntime, menu_core),
    [FX_CORE_SUB_WONDER]           = (uint32_t)offsetof(FxCoreRuntime, menu_wonder),
    [FX_CORE_SUB_HOOKS]            = (uint32_t)offsetof(FxCoreRuntime, hooks),
    [FX_CORE_SUB_NOR_REDIRECT]     = (uint32_t)offsetof(FxCoreRuntime, nor_redirect),
    [FX_CORE_SUB_NOR_CPU]          = (uint32_t)offsetof(FxCoreRuntime, nor_cpu),
    [FX_CORE_SUB_SCENE_LAYERS]     = (uint32_t)offsetof(FxCoreRuntime, scene_layers),
    [FX_CORE_SUB_MAPPINGS]         = (uint32_t)offsetof(FxCoreRuntime, mappings),
    [FX_CORE_SUB_UI_DISPATCH]      = (uint32_t)offsetof(FxCoreRuntime, ui_dispatch),
    [FX_CORE_SUB_UI_SPACE]         = (uint32_t)offsetof(FxCoreRuntime, ui_space),
    [FX_CORE_SUB_APPS_STORAGE]     = (uint32_t)offsetof(FxCoreRuntime, apps_storage),
    [FX_CORE_SUB_STARTUP]          = (uint32_t)offsetof(FxCoreRuntime, startup),
    [FX_CORE_SUB_STARTUP_FILES]    = (uint32_t)offsetof(FxCoreRuntime, startup_files),
    [FX_CORE_SUB_PTP]              = (uint32_t)offsetof(FxCoreRuntime, ptp),
    [FX_CORE_SUB_RTOS]             = (uint32_t)offsetof(FxCoreRuntime, rtos),
    [FX_CORE_SUB_LINUX]            = (uint32_t)offsetof(FxCoreRuntime, linux_bridge),
    [FX_CORE_SUB_FONT]             = (uint32_t)offsetof(FxCoreRuntime, font_scope),
    [FX_CORE_SUB_TEXT_REGIONS]     = (uint32_t)offsetof(FxCoreRuntime, text_regions),
    [FX_CORE_SUB_ACCOUNTS]         = (uint32_t)offsetof(FxCoreRuntime, accounting),
    [FX_CORE_SUB_CAPACITY]         = (uint32_t)offsetof(FxCoreRuntime, capacity_registry),
    [FX_CORE_SUB_CAPACITY_DOMAINS] = (uint32_t)offsetof(FxCoreRuntime, capacity_domains),
    [FX_CORE_SUB_NVM_STORE]        = (uint32_t)offsetof(FxCoreRuntime, nvm_store),
    [FX_CORE_SUB_LOADER_WAIT]      = (uint32_t)offsetof(FxCoreRuntime, loader_wait),
    [FX_CORE_SUB_BOOT_WAIT]        = (uint32_t)offsetof(FxCoreRuntime, boot_ready_wait),
    [FX_CORE_SUB_LOAD_TIMING]      = (uint32_t)offsetof(FxCoreRuntime, load_timing),
    [FX_CORE_SUB_TEXT_SLOT_0]      = (uint32_t)offsetof(FxCoreRuntime, text_region_slots[0]),
    [FX_CORE_SUB_TEXT_SLOT_1]      = (uint32_t)offsetof(FxCoreRuntime, text_region_slots[1]),
    [FX_CORE_SUB_TEXT_SLOT_2]      = (uint32_t)offsetof(FxCoreRuntime, text_region_slots[2]),
    [FX_CORE_SUB_TEXT_SLOT_3]      = (uint32_t)offsetof(FxCoreRuntime, text_region_slots[3]),
};

void *fx_core_subsys(FxCoreRuntime *runtime, uint32_t kind) {
    if (!runtime) runtime = fx_core_runtime();
    if (!runtime || kind >= FX_CORE_SUB_COUNT) return 0;
    return (void *)((uint8_t *)runtime + fx_core_sub_offsets[kind]);
}

static void *rt_alloc_zero(uint32_t bytes) {
    const FxPortServicesV4 *svc = fx_core_services();
    if (!svc || !bytes) return 0;
    void *mem = svc_alloc(svc, bytes, 0u);
    if (mem) memset(mem, 0, bytes);
    return mem;
}

static void rt_free(void *ptr) {
    svc_free(fx_core_services(), ptr);
}

FxPlatformOwner *fx_core_owner_create(const FxPlatform *platform, uint32_t owner_id,
                                      uint32_t generation, uint32_t capabilities) {
    const uint32_t align = 16u;
    uint32_t ui_off = (uint32_t)((sizeof(FxPlatformOwner) + 15u) & ~(size_t)15u);
    void *raw = rt_alloc_zero(align + ui_off + (uint32_t)sizeof(FxOwnerUi));
    if (!raw) return 0;
    uintptr_t base = ((uintptr_t)raw + (align - 1u)) & ~(uintptr_t)(align - 1u);
    FxPlatformOwner *owner = (FxPlatformOwner *)base;
    FxOwnerUi *ui = (FxOwnerUi *)(base + ui_off);
    owner->ui = ui;
    if (platform && fx_platform_init(owner, platform, owner_id, generation, capabilities) != FX_OK) {
        rt_free(raw);
        return 0;
    }
    ui->owner_raw_alloc = raw;
    return owner;
}

void fx_core_owner_destroy(FxPlatformOwner *owner) {
    if (!owner) return;
    void *raw = (owner->ui && owner->ui->owner_raw_alloc) ? owner->ui->owner_raw_alloc : (void *)owner;
    fx_platform_destroy(owner);
    rt_free(raw);
}
FxNvmVirtualStore *fx_core_nvm_create(void) { return (FxNvmVirtualStore *)rt_alloc_zero((uint32_t)sizeof(FxNvmVirtualStore)); }
void fx_core_nvm_destroy(FxNvmVirtualStore *store) { rt_free(store); }
FxNativeMenu *fx_core_menu_create(void) { return (FxNativeMenu *)rt_alloc_zero((uint32_t)sizeof(FxNativeMenu)); }
void fx_core_menu_destroy(FxNativeMenu *menu) { rt_free(menu); }
FxNativeUi *fx_core_ui_create(void) { return (FxNativeUi *)rt_alloc_zero((uint32_t)sizeof(FxNativeUi)); }
void fx_core_ui_destroy(FxNativeUi *ui) { rt_free(ui); }
FxNativeModules *fx_core_native_modules_create(void) { return (FxNativeModules *)rt_alloc_zero((uint32_t)sizeof(FxNativeModules)); }
void fx_core_native_modules_destroy(FxNativeModules *modules) {
    if (modules) fx_module_manager_destroy(&modules->manager);
    rt_free(modules);
}

FxObservation *fx_core_observation_create(void) {
    FxObservation *obs = (FxObservation *)rt_alloc_zero((uint32_t)sizeof(*obs));
    if (obs) fx_observation_init(obs);
    return obs;
}

void fx_core_observation_destroy(FxObservation *obs) { rt_free(obs); }

FxNativeMenu *fx_core_menu(void) { return (FxNativeMenu *)fx_core_subsys(0, FX_CORE_SUB_MENU); }
FxNativeMenu *fx_core_wonder(void) { return (FxNativeMenu *)fx_core_subsys(0, FX_CORE_SUB_WONDER); }
FxHookRegistry *fx_core_hooks(void) { return (FxHookRegistry *)fx_core_subsys(0, FX_CORE_SUB_HOOKS); }
FxNorRedirectRegistry *fx_core_nor_redirect(void) { return (FxNorRedirectRegistry *)fx_core_subsys(0, FX_CORE_SUB_NOR_REDIRECT); }
FxNorCpuNativeState *fx_core_nor_cpu(void) { return (FxNorCpuNativeState *)fx_core_subsys(0, FX_CORE_SUB_NOR_CPU); }
FxSceneLayerRegistry *fx_core_scene_layers(void) { return (FxSceneLayerRegistry *)fx_core_subsys(0, FX_CORE_SUB_SCENE_LAYERS); }
FxNativeMappingRegistry *fx_core_mappings(void) { return (FxNativeMappingRegistry *)fx_core_subsys(0, FX_CORE_SUB_MAPPINGS); }
FxNativeUiDispatch *fx_core_ui_dispatch(void) { return (FxNativeUiDispatch *)fx_core_subsys(0, FX_CORE_SUB_UI_DISPATCH); }
FxNativeUiSpace *fx_core_ui_space(void) { return (FxNativeUiSpace *)fx_core_subsys(0, FX_CORE_SUB_UI_SPACE); }
FxNativeApps *fx_core_apps_storage(void) { return (FxNativeApps *)fx_core_subsys(0, FX_CORE_SUB_APPS_STORAGE); }

FxNativeApps *fx_core_apps_active(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return (rt && rt->apps_storage.allocate) ? &rt->apps_storage : 0;
}

FxModuleBus *fx_core_module_bus(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    if (!rt) return 0;
    FxModuleBus *b = atomic_load_explicit(&rt->bus, memory_order_acquire);
    if (b) return b;
    const FxPortServicesV4 *svc = rt->services ? rt->services : fx_core_services();
    if (!services_valid(svc)) return 0;
    b = (FxModuleBus *)svc_alloc(svc, (uint32_t)sizeof(*b), 0u);
    if (!b) return 0;
    memset(b, 0, sizeof(*b));
    if (atomic_load_explicit(&rt->accounting.ready, memory_order_acquire))
        b->metadata = fx_account_observer(&rt->accounting.bus);
    b->owner_queue = fx_account_bus_queues;
    fx_allocation_observe(b->metadata, (uint32_t)sizeof(*b), FX_ALLOC_REQUESTED);
    if (fx_module_bus_init(b, (FxIndexMemory){(void *)svc, rt_map_allocate, rt_map_release}) != FX_OK) {
        FxAllocationObserver obs = b->metadata;
        svc_free(svc, b);
        fx_allocation_observe(obs, (uint32_t)sizeof(*b), FX_ALLOC_FREE_PENDING);
        return 0;
    }
    FxModuleBus *zero = 0;
    if (!atomic_compare_exchange_strong_explicit(&rt->bus, &zero, b,
            memory_order_release, memory_order_acquire)) {
        FxAllocationObserver obs = b->metadata;
        (void)fx_module_bus_destroy(b);
        svc_free(svc, b);
        fx_allocation_observe(obs, (uint32_t)sizeof(*b), FX_ALLOC_FREE_PENDING);
        return zero;
    }
    fx_allocation_observe(b->metadata, (uint32_t)sizeof(*b), FX_ALLOC_PUBLISHED);
    return b;
}

FxStartupService *fx_core_startup(void) { return (FxStartupService *)fx_core_subsys(0, FX_CORE_SUB_STARTUP); }
FxStartupFiles *fx_core_startup_files(void) { return (FxStartupFiles *)fx_core_subsys(0, FX_CORE_SUB_STARTUP_FILES); }
FxPtp *fx_core_ptp(void) { return (FxPtp *)fx_core_subsys(0, FX_CORE_SUB_PTP); }
FxRtos *fx_core_rtos(void) { return (FxRtos *)fx_core_subsys(0, FX_CORE_SUB_RTOS); }
FxLinuxBridge *fx_core_linux(void) { return (FxLinuxBridge *)fx_core_subsys(0, FX_CORE_SUB_LINUX); }
FxNativeFont *fx_core_font(void) { return (FxNativeFont *)fx_core_subsys(0, FX_CORE_SUB_FONT); }
FxTextRegions *fx_core_text_regions(void) { return (FxTextRegions *)fx_core_subsys(0, FX_CORE_SUB_TEXT_REGIONS); }
FxTextRegion *fx_core_text_region_slot(uint32_t slot) {
    return slot < FX_CORE_TEXT_SLOT_COUNT ? (FxTextRegion *)fx_core_subsys(0, FX_CORE_SUB_TEXT_SLOT_0 + slot) : 0;
}
FxSharedAccounts *fx_core_accounts(void) { return (FxSharedAccounts *)fx_core_subsys(0, FX_CORE_SUB_ACCOUNTS); }
FxCapacityRegistry *fx_core_capacity(void) { return (FxCapacityRegistry *)fx_core_subsys(0, FX_CORE_SUB_CAPACITY); }
FxNativeCapacityDomains *fx_core_capacity_domains(void) { return (FxNativeCapacityDomains *)fx_core_subsys(0, FX_CORE_SUB_CAPACITY_DOMAINS); }
FxNvmVirtualStore *fx_core_nvm_store(void) { return (FxNvmVirtualStore *)fx_core_subsys(0, FX_CORE_SUB_NVM_STORE); }
FxWorkerWait *fx_core_loader_wait(void) { return (FxWorkerWait *)fx_core_subsys(0, FX_CORE_SUB_LOADER_WAIT); }
FxLoadTiming *fx_core_load_timing(void) { return (FxLoadTiming *)fx_core_subsys(0, FX_CORE_SUB_LOAD_TIMING); }

int fx_core_has_patch_ddr(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    if (rt && rt->patch_ddr_override) return 1;
    const FxPortServicesV4 *svc = fx_core_services();
    return (svc && svc->callbacks.patch_ddr) ? 1 : 0;
}

FxResult fx_core_patch_ddr(uintptr_t address, uint32_t expected_insn, uint32_t new_insn) {
    FxCoreRuntime *rt = fx_core_runtime();
    if (rt && rt->patch_ddr_override)
        return rt->patch_ddr_override(rt->patch_context_override, address, expected_insn, new_insn);
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->callbacks.patch_ddr)
        return svc->callbacks.patch_ddr(svc->callbacks.patch_context, address, expected_insn, new_insn);
    return FX_CAPABILITY;
}

void fx_core_set_patch_ddr(FxCorePatchDdrFn fn, void *context) {
    FxCoreRuntime *rt = fx_core_runtime();
    if (!rt) return;
    rt->patch_ddr_override = fn;
    rt->patch_context_override = context;
}

#ifdef FX_UNIVERSAL_CORE
extern void fx_port_module_fault(FxPlatformOwner *owner, FxResult error) __attribute__((weak));
extern uint32_t fx_port_module_loaded(const char *id) __attribute__((weak));
extern FxResult fx_port_apps_flush_native(void) __attribute__((weak));
extern FxResult fx_port_ui_flush_owner(FxPlatformOwner *owner) __attribute__((weak));

/* Universal PIE Core v4 dispatchers: Core-owned registries resolve directly to
 * FxCoreRuntime; callbacks override Core's built-in port_* shell only when set. */
FxHookRegistry *fx_native_hooks(void) { return fx_core_hooks(); }
FxNativeMappingRegistry *fx_native_mappings(void) { return fx_core_mappings(); }
FxNativeUiDispatch *fx_native_ui_dispatch_domain(void) { return fx_core_ui_dispatch(); }
FxNativeApps *fx_native_apps_domain(void) { return fx_core_apps_active(); }
FxModuleBus *fx_native_module_bus(void) { return fx_core_module_bus(); }

void fx_native_module_fault(FxPlatformOwner *owner, FxResult error) {
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->callbacks.module_fault) { svc->callbacks.module_fault(owner, error); return; }
    if (fx_port_module_fault) fx_port_module_fault(owner, error);
}

uint32_t fx_native_module_loaded(const char *id) {
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->callbacks.module_loaded) return svc->callbacks.module_loaded(id);
    return fx_port_module_loaded ? fx_port_module_loaded(id) : 0u;
}

FxResult fx_native_apps_flush_native(void) {
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->callbacks.apps_flush_native) return svc->callbacks.apps_flush_native();
    return fx_port_apps_flush_native ? fx_port_apps_flush_native() : FX_EMPTY;
}

FxResult fx_native_ui_flush_owner(FxPlatformOwner *owner) {
    const FxPortServicesV4 *svc = fx_core_services();
    if (svc && svc->callbacks.ui_flush_owner) return svc->callbacks.ui_flush_owner(owner);
    return fx_port_ui_flush_owner ? fx_port_ui_flush_owner(owner) : FX_EMPTY;
}
#endif

const uint32_t fx_native_ui_dispatch_metadata[10] = {
    0x46585544u, 3u, (uint32_t)offsetof(FxCoreRuntime, ui_dispatch), (uint32_t)sizeof(FxNativeUiDispatch),
    (uint32_t)offsetof(FxNativeUiDispatch, task), (uint32_t)offsetof(FxNativeUiDispatch, pending),
    (uint32_t)offsetof(FxNativeUiDispatch, running), (uint32_t)offsetof(FxNativeUiDispatch, submitted),
    (uint32_t)offsetof(FxNativeUiDispatch, completed), (uint32_t)offsetof(FxNativeUiDispatch, last_task)
};

const uint32_t fx_native_font_index_metadata[] = {
    0x46584649u, 2u,
    (uint32_t)offsetof(FxCoreRuntime, text_regions), (uint32_t)offsetof(FxCoreRuntime, font_scope),
    (uint32_t)sizeof(FxTextRegions), (uint32_t)offsetof(FxTextRegions, root),
    (uint32_t)offsetof(FxTextRegions, count), (uint32_t)offsetof(FxTextRegion, begin),
    (uint32_t)offsetof(FxTextRegion, end), (uint32_t)offsetof(FxTextRegionBranch, child),
    (uint32_t)offsetof(FxTextRegionBranch, prefix), (uint32_t)offsetof(FxTextRegionBranch, bit),
    (uint32_t)offsetof(FxNativeFont, error), (uint32_t)(sizeof(uintptr_t) * 8u)
};
