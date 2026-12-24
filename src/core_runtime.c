#include "internal/core_runtime_internal.h"
#include "fenestra_memory.h"
#include <stdatomic.h>

static _Atomic(FxCoreRuntime *) fx_active_runtime;
static _Atomic(const FxPortServicesV3 *) fx_active_services;

static void *rt_map_allocate(void *context, uint32_t bytes) {
    const FxPortServicesV3 *svc = (const FxPortServicesV3 *)context;
    return (svc && svc->callbacks.allocate) ? svc->callbacks.allocate(bytes, 0u) : 0;
}

static void rt_map_release(void *context, void *memory) {
    const FxPortServicesV3 *svc = (const FxPortServicesV3 *)context;
    if (svc && svc->callbacks.release) svc->callbacks.release(memory);
}

static int services_valid(const FxPortServicesV3 *svc) {
    return svc && svc->abi == FX_PORT_SERVICES_ABI &&
           svc->bytes >= (uint32_t)sizeof(FxPortServicesV3) &&
           svc->callbacks.allocate && svc->callbacks.release;
}

FxResult fx_core_runtime_init(const FxPortServicesV3 *services) {
    if (!services_valid(services)) return FX_ARGUMENT;
    FxCoreRuntime *existing = atomic_load_explicit(&fx_active_runtime, memory_order_acquire);
    if (existing) {
        if (!atomic_load_explicit(&fx_active_services, memory_order_acquire))
            atomic_store_explicit(&fx_active_services, services, memory_order_release);
        return FX_OK;
    }
    FxCoreRuntime *rt = (FxCoreRuntime *)services->callbacks.allocate((uint32_t)sizeof(*rt), 0u);
    if (!rt) return FX_BUDGET;
    memset(rt, 0, sizeof(*rt));
    rt->services = services;
    FxCoreRuntime *expected = 0;
    if (!atomic_compare_exchange_strong_explicit(&fx_active_runtime, &expected, rt,
            memory_order_acq_rel, memory_order_acquire)) {
        services->callbacks.release(rt);
        return FX_OK;
    }
    atomic_store_explicit(&fx_active_services, services, memory_order_release);
    return FX_OK;
}

FxCoreRuntime *fx_core_runtime_ensure(const FxPortServicesV3 *services) {
    FxCoreRuntime *rt = atomic_load_explicit(&fx_active_runtime, memory_order_acquire);
    if (rt) return rt;
    if (fx_core_runtime_init(services) != FX_OK) return 0;
    return atomic_load_explicit(&fx_active_runtime, memory_order_acquire);
}

void fx_core_runtime_bind(FxCoreRuntime *runtime, const FxPortServicesV3 *services) {
    if (runtime && services) runtime->services = services;
    atomic_store_explicit(&fx_active_services, services, memory_order_release);
    atomic_store_explicit(&fx_active_runtime, runtime, memory_order_release);
}

FxCoreRuntime *fx_core_runtime(void) {
    return atomic_load_explicit(&fx_active_runtime, memory_order_acquire);
}

const FxPortServicesV3 *fx_core_services(void) {
    const FxPortServicesV3 *svc = atomic_load_explicit(&fx_active_services, memory_order_acquire);
    if (svc) return svc;
    FxCoreRuntime *rt = atomic_load_explicit(&fx_active_runtime, memory_order_acquire);
    return rt ? rt->services : 0;
}

uint32_t fx_core_runtime_bytes(void) {
    return (uint32_t)sizeof(FxCoreRuntime);
}

static void *rt_alloc_zero(uint32_t bytes) {
    const FxPortServicesV3 *svc = fx_core_services();
    if (!svc || !svc->callbacks.allocate || !bytes) return 0;
    void *mem = svc->callbacks.allocate(bytes, 0u);
    if (mem) memset(mem, 0, bytes);
    return mem;
}

static void rt_free(void *ptr) {
    const FxPortServicesV3 *svc = fx_core_services();
    if (ptr && svc && svc->callbacks.release) svc->callbacks.release(ptr);
}

FxPlatformOwner *fx_core_owner_create(const FxPlatform *platform, uint32_t owner_id,
                                      uint32_t generation, uint32_t capabilities) {
    FxPlatformOwner *owner = (FxPlatformOwner *)rt_alloc_zero((uint32_t)sizeof(*owner));
    if (!owner) return 0;
    if (platform && fx_platform_init(owner, platform, owner_id, generation, capabilities) != FX_OK) {
        rt_free(owner);
        return 0;
    }
    return owner;
}

void fx_core_owner_destroy(FxPlatformOwner *owner) { rt_free(owner); }

FxNvmVirtualStore *fx_core_nvm_create(void) {
    return (FxNvmVirtualStore *)rt_alloc_zero((uint32_t)sizeof(FxNvmVirtualStore));
}

void fx_core_nvm_destroy(FxNvmVirtualStore *store) { rt_free(store); }

FxNativeMenu *fx_core_menu_create(void) {
    return (FxNativeMenu *)rt_alloc_zero((uint32_t)sizeof(FxNativeMenu));
}

void fx_core_menu_destroy(FxNativeMenu *menu) { rt_free(menu); }

FxNativeUi *fx_core_ui_create(void) {
    return (FxNativeUi *)rt_alloc_zero((uint32_t)sizeof(FxNativeUi));
}

void fx_core_ui_destroy(FxNativeUi *ui) { rt_free(ui); }

FxNativeModules *fx_core_native_modules_create(void) {
    return (FxNativeModules *)rt_alloc_zero((uint32_t)sizeof(FxNativeModules));
}

void fx_core_native_modules_destroy(FxNativeModules *modules) { rt_free(modules); }

FxObservation *fx_core_observation_create(void) {
    FxObservation *obs = (FxObservation *)rt_alloc_zero((uint32_t)sizeof(*obs));
    if (obs) fx_observation_init(obs);
    return obs;
}

void fx_core_observation_destroy(FxObservation *obs) { rt_free(obs); }

FxNativeMenu *fx_core_menu(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->menu_core : 0;
}

FxNativeMenu *fx_core_wonder(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->menu_wonder : 0;
}

FxHookRegistry *fx_core_hooks(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->hooks : 0;
}

FxNorRedirectRegistry *fx_core_nor_redirect(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->nor_redirect : 0;
}

FxNorCpuNativeState *fx_core_nor_cpu(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->nor_cpu : 0;
}

FxSceneLayerRegistry *fx_core_scene_layers(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->scene_layers : 0;
}

FxNativeMappingRegistry *fx_core_mappings(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->mappings : 0;
}

FxNativeUiDispatch *fx_core_ui_dispatch(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->ui_dispatch : 0;
}

FxNativeUiSpace *fx_core_ui_space(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->ui_space : 0;
}

FxNativeApps *fx_core_apps_storage(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->apps_storage : 0;
}

FxNativeApps *fx_core_apps_active(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return (rt && rt->apps_storage.allocate) ? &rt->apps_storage : 0;
}

FxModuleBus *fx_core_module_bus(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    if (!rt) return 0;
    FxModuleBus *b = atomic_load_explicit(&rt->bus, memory_order_acquire);
    if (b) return b;
    const FxPortServicesV3 *svc = rt->services ? rt->services : fx_core_services();
    if (!svc || !svc->callbacks.allocate || !svc->callbacks.release) return 0;
    b = (FxModuleBus *)svc->callbacks.allocate((uint32_t)sizeof(*b), 0u);
    if (!b) return 0;
    memset(b, 0, sizeof(*b));
    if (atomic_load_explicit(&rt->accounting.ready, memory_order_acquire))
        b->metadata = fx_account_observer(&rt->accounting.bus);
    b->owner_queue = fx_account_bus_queues;
    fx_allocation_observe(b->metadata, (uint32_t)sizeof(*b), FX_ALLOC_REQUESTED);
    if (fx_module_bus_init(b, (FxIndexMemory){(void *)svc, rt_map_allocate, rt_map_release}) != FX_OK) {
        FxAllocationObserver obs = b->metadata;
        svc->callbacks.release(b);
        fx_allocation_observe(obs, (uint32_t)sizeof(*b), FX_ALLOC_FREE_PENDING);
        return 0;
    }
    FxModuleBus *zero = 0;
    if (!atomic_compare_exchange_strong_explicit(&rt->bus, &zero, b,
            memory_order_release, memory_order_acquire)) {
        FxAllocationObserver obs = b->metadata;
        svc->callbacks.release(b);
        fx_allocation_observe(obs, (uint32_t)sizeof(*b), FX_ALLOC_FREE_PENDING);
        return zero;
    }
    fx_allocation_observe(b->metadata, (uint32_t)sizeof(*b), FX_ALLOC_PUBLISHED);
    return b;
}

FxStartupService *fx_core_startup(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->startup : 0;
}

FxStartupFiles *fx_core_startup_files(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->startup_files : 0;
}

FxPtp *fx_core_ptp(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->ptp : 0;
}

FxRtos *fx_core_rtos(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->rtos : 0;
}

FxLinuxBridge *fx_core_linux(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->linux_bridge : 0;
}

FxNativeFont *fx_core_font(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->font_scope : 0;
}

FxTextRegions *fx_core_text_regions(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->text_regions : 0;
}

FxTextRegion *fx_core_text_region_slot(uint32_t slot) {
    FxCoreRuntime *rt = fx_core_runtime();
    return (rt && slot < FX_CORE_TEXT_SLOT_COUNT) ? &rt->text_region_slots[slot] : 0;
}

FxSharedAccounts *fx_core_accounts(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->accounting : 0;
}

FxCapacityRegistry *fx_core_capacity(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->capacity_registry : 0;
}

FxNativeCapacityDomains *fx_core_capacity_domains(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->capacity_domains : 0;
}

FxNvmVirtualStore *fx_core_nvm_store(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->nvm_store : 0;
}

FxWorkerWait *fx_core_loader_wait(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->loader_wait : 0;
}

FxLoadTiming *fx_core_load_timing(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    return rt ? &rt->load_timing : 0;
}

int fx_core_has_patch_ddr(void) {
    FxCoreRuntime *rt = fx_core_runtime();
    if (rt && rt->patch_ddr_override) return 1;
    const FxPortServicesV3 *svc = fx_core_services();
    return (svc && svc->callbacks.patch_ddr) ? 1 : 0;
}

FxResult fx_core_patch_ddr(uintptr_t address, uint32_t expected_insn, uint32_t new_insn) {
    FxCoreRuntime *rt = fx_core_runtime();
    if (rt && rt->patch_ddr_override)
        return rt->patch_ddr_override(rt->patch_context_override, address, expected_insn, new_insn);
    const FxPortServicesV3 *svc = fx_core_services();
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
