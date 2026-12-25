#ifndef FENESTRA_CORE_RUNTIME_INTERNAL_H
#define FENESTRA_CORE_RUNTIME_INTERNAL_H
#include "fenestra_core_runtime.h"

struct FxCoreRuntime {
    const FxPortServicesV3 *services;
    void *raw_alloc;
    uint32_t heap_owned;
    FxCorePatchDdrFn patch_ddr_override;
    void *patch_context_override;
    FxNativeMenu menu_core, menu_wonder;
    FxHookRegistry hooks;
    FxNorRedirectRegistry nor_redirect;
    FxNorCpuNativeState nor_cpu;
    FxSceneLayerRegistry scene_layers;
    FxNativeMappingRegistry mappings;
    FxNativeUiDispatch ui_dispatch;
    FxNativeUiSpace ui_space;
    FxNativeApps apps_storage;
    _Atomic(FxModuleBus *) bus;
    FxStartupService startup;
    FxStartupFiles startup_files;
    FxPtp ptp;
    FxRtos rtos;
    FxLinuxBridge linux_bridge;
    FxNativeFont font_scope;
    FxTextRegions text_regions;
    FxTextRegion text_region_slots[FX_CORE_TEXT_SLOT_COUNT];
    FxSharedAccounts accounting;
    FxCapacityRegistry capacity_registry;
    FxNativeCapacityDomains capacity_domains;
    FxNvmVirtualStore nvm_store;
    FxWorkerWait loader_wait;
    FxLoadTiming load_timing;
};

#endif
