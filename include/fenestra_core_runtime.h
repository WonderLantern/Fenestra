#ifndef FENESTRA_CORE_RUNTIME_H
#define FENESTRA_CORE_RUNTIME_H
#include "fenestra_port_services.h"
#include "fenestra_accounting_service.h"
#include "fenestra_capacity.h"
#include "fenestra_hooks.h"
#include "fenestra_native_scene.h"
#include "fenestra_nor_redirect_port.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_load_sequence.h"
#include "fenestra_module_bus.h"
#include "fenestra_native_apps.h"
#include "fenestra_native_mapping.h"
#include "fenestra_native_menu.h"
#include "fenestra_native_modules.h"
#include "fenestra_native_ui.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_platform_native.h"
#include "fenestra_shared_accounts.h"
#include "fenestra_startup_service.h"
#include "fenestra_text_regions.h"
#include "fenestra_worker_wait.h"

/* Opaque Core-owned runtime container (Track C1/C4: Ports never embed or size
 * Core-internal mutable state structs; Core allocates and owns FxCoreRuntime). */
typedef struct FxCoreRuntime FxCoreRuntime;

enum {
    FX_CORE_TEXT_SLOT_STATE = 0u,
    FX_CORE_TEXT_SLOT_IMAGE = 1u,
    FX_CORE_TEXT_SLOT_CORE  = 2u,
    FX_CORE_TEXT_SLOT_ABOUT = 3u,
    FX_CORE_TEXT_SLOT_COUNT = 4u
};

enum {
    FX_CORE_SUB_MENU = 0u,
    FX_CORE_SUB_WONDER,
    FX_CORE_SUB_HOOKS,
    FX_CORE_SUB_NOR_REDIRECT,
    FX_CORE_SUB_NOR_CPU,
    FX_CORE_SUB_SCENE_LAYERS,
    FX_CORE_SUB_MAPPINGS,
    FX_CORE_SUB_UI_DISPATCH,
    FX_CORE_SUB_UI_SPACE,
    FX_CORE_SUB_APPS_STORAGE,
    FX_CORE_SUB_STARTUP,
    FX_CORE_SUB_STARTUP_FILES,
    FX_CORE_SUB_PTP,
    FX_CORE_SUB_RTOS,
    FX_CORE_SUB_LINUX,
    FX_CORE_SUB_FONT,
    FX_CORE_SUB_TEXT_REGIONS,
    FX_CORE_SUB_ACCOUNTS,
    FX_CORE_SUB_CAPACITY,
    FX_CORE_SUB_CAPACITY_DOMAINS,
    FX_CORE_SUB_NVM_STORE,
    FX_CORE_SUB_LOADER_WAIT,
    FX_CORE_SUB_BOOT_WAIT,
    FX_CORE_SUB_LOAD_TIMING,
    FX_CORE_SUB_TEXT_SLOT_0,
    FX_CORE_SUB_TEXT_SLOT_1,
    FX_CORE_SUB_TEXT_SLOT_2,
    FX_CORE_SUB_TEXT_SLOT_3,
    FX_CORE_SUB_COUNT
};

/* Lifecycle & service binding. */
FxResult fx_core_runtime_init(const FxPortServicesV4 *services);
FxCoreRuntime *fx_core_runtime_acquire(const FxPortServicesV4 *services, int *owned_out);
FxCoreRuntime *fx_core_runtime_ensure(const FxPortServicesV4 *services);
void fx_core_runtime_release(FxCoreRuntime *runtime);
void fx_core_runtime_bind(FxCoreRuntime *runtime, const FxPortServicesV4 *services);
FxCoreRuntime *fx_core_runtime(void);
const FxPortServicesV4 *fx_core_services(void);
uint32_t fx_core_runtime_bytes(void);
void *fx_core_subsys(FxCoreRuntime *runtime, uint32_t kind);

/* Additive Core-owned opaque object constructors/destructors (Track C1b). */
FxPlatformOwner *fx_core_owner_create(const FxPlatform *platform, uint32_t owner_id,
                                      uint32_t generation, uint32_t capabilities);
void fx_core_owner_destroy(FxPlatformOwner *owner);
void fx_platform_destroy(FxPlatformOwner *owner);
void fx_platform_destroy_ui(FxPlatformOwner *owner);
FxNvmVirtualStore *fx_core_nvm_create(void);
void fx_core_nvm_destroy(FxNvmVirtualStore *store);
FxNativeMenu *fx_core_menu_create(void);
void fx_core_menu_destroy(FxNativeMenu *menu);
FxNativeUi *fx_core_ui_create(void);
void fx_core_ui_destroy(FxNativeUi *ui);
FxNativeModules *fx_core_native_modules_create(void);
void fx_core_native_modules_destroy(FxNativeModules *modules);
FxObservation *fx_core_observation_create(void);
void fx_core_observation_destroy(FxObservation *obs);

/* Core-owned subsystem accessors (NULL before runtime initialization). */
FxNativeMenu *fx_core_menu(void);
FxNativeMenu *fx_core_wonder(void);
FxHookRegistry *fx_core_hooks(void);
FxNorRedirectRegistry *fx_core_nor_redirect(void);
FxNorCpuNativeState *fx_core_nor_cpu(void);
FxSceneLayerRegistry *fx_core_scene_layers(void);
FxNativeMappingRegistry *fx_core_mappings(void);
FxNativeUiDispatch *fx_core_ui_dispatch(void);
FxNativeUiSpace *fx_core_ui_space(void);
FxNativeApps *fx_core_apps_storage(void);
FxNativeApps *fx_core_apps_active(void);
FxModuleBus *fx_core_module_bus(void);
FxStartupService *fx_core_startup(void);
FxStartupFiles *fx_core_startup_files(void);
FxPtp *fx_core_ptp(void);
FxRtos *fx_core_rtos(void);
FxLinuxBridge *fx_core_linux(void);
FxNativeFont *fx_core_font(void);
FxTextRegions *fx_core_text_regions(void);
FxTextRegion *fx_core_text_region_slot(uint32_t slot);
FxSharedAccounts *fx_core_accounts(void);
FxCapacityRegistry *fx_core_capacity(void);
FxNativeCapacityDomains *fx_core_capacity_domains(void);
FxNvmVirtualStore *fx_core_nvm_store(void);
FxWorkerWait *fx_core_loader_wait(void);
FxLoadTiming *fx_core_load_timing(void);

/* Hardware DDR patcher dispatch (decoupled from FxHookRegistry in Track C2). */
typedef FxResult (*FxCorePatchDdrFn)(void *context, uintptr_t address,
                                     uint32_t expected_insn, uint32_t new_insn);
int fx_core_has_patch_ddr(void);
FxResult fx_core_patch_ddr(uintptr_t address, uint32_t expected_insn, uint32_t new_insn);
void fx_core_set_patch_ddr(FxCorePatchDdrFn fn, void *context);

#endif
