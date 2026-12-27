#ifndef FENESTRA_CORE_RUNTIME_INTERNAL_H
#define FENESTRA_CORE_RUNTIME_INTERNAL_H
#include "fenestra_core_runtime.h"
#include "fenestra_nor_sdk.h"

struct FxCoreRuntime {
    const FxPortServicesV4 *services;
    void *raw_alloc;
    uint32_t heap_owned;
    FxCorePatchDdrFn patch_ddr_override;
    void *patch_context_override;
    _Atomic uint32_t target_platform_state;
    FxNorNative nor_native;
    FxNorRedirectPort nor_redirect_port;
    FxNamedBinding *target_bindings;
    FxPlatform target_platform;
    FxStartupFileProfile startup_file_profile;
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
    FxWorkerWait boot_ready_wait;
    FxLoadTiming load_timing;
};

#endif
