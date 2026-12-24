#ifndef FENESTRA_PORT_STATE_H
#define FENESTRA_PORT_STATE_H
#include "port_hal.h"
#include "port_worker.h"
#include "fenestra_core_port.h"
#include "fenestra_core_runtime.h"
#include "fenestra_native_apps.h"
#include "fenestra_native_modules.h"
#include "fenestra_native_ui_pager.h"
#include "fenestra_platform_native.h"
#include "fenestra_about.h"
#include "fenestra_module_bus.h"
#include "fenestra_hooks.h"
#include "fenestra_native_mapping.h"
#include "fenestra_startup_service.h"
#include "fenestra_startup_files.h"
#include "fenestra_observation.h"
#include "fenestra_shared_accounts.h"
#include "fenestra_accounting_service.h"
#include "fenestra_resident.h"
#include "fenestra_load_sequence.h"
#include "platform_port_profile.h"
#include "fenestra_port_card_shim.h"

#define FX_PORT_FN(a, t) ((t)(uintptr_t)(a))
#define FX_PORT_SETUP_ID FX_PORT_SETUP_PAGE_ID
#define FX_PORT_FENESTRA_ID FX_NATIVE_FENESTRA_PAGE
#define FX_PORT_WONDER_ID FX_NATIVE_WONDER_PAGE
#define FX_PORT_TEXT_BASE FX_PORT_STOCK_TEXT_COUNT
#define FX_PORT_UI_PAGE_BASE FX_NATIVE_MODULE_PAGE_BASE
#define FX_PORT_MODULE_TEXT_STRIDE (FX_NATIVE_UI_TEXTS + 2u)
#define FX_PORT_LANGUAGES FX_PORT_STOCK_LANGUAGE_COUNT

#if FX_CORE_PORT_ABI == 2
/* v2 inline storage of Core-ABI structs, isolated behind fx_port_core_*()
 * accessors so Core ABI v3 swaps backing cleanly to Core-owned FxCoreRuntime. */
typedef struct FxPortCoreInline {
    FxNativeMenu core, wonder;
    FxHookRegistry hooks;
    FxNativeMappingRegistry mappings;
    FxNativeUiDispatch ui_dispatch;
    FxNativeUiSpace ui_space;
    FxStartupService startup;
    FxStartupFiles startup_files;
    FxPtp ptp;
    FxRtos rtos;
    FxLinuxBridge linux_bridge;
    FxNativeFont font_scope;
    FxTextRegions text_regions;
    FxTextRegion state_text_region, image_text_region, core_text_region, about_text_region;
    FxSharedAccounts accounting;
    FxCapacityRegistry capacity_registry;
    FxNativeCapacityDomains capacity_domains;
    FxNativeApps apps_storage;
    FxWorkerWait loader_wait;
    FxLoadTiming load_timing;
} FxPortCoreInline;
#endif

struct FxPortState {
    /* Must remain at offset 0: Nikon Setup page->descriptor points to (uintptr_t)s. */
    FxNativeDescriptor setup;
    uint32_t magic;
    _Atomic uint32_t installed, menu_attached, menu_claiming;
    _Atomic uint32_t safe_format_off, nvm_guard_latched, clear_nvm_requested;
    _Atomic uint32_t activation, phase, error;
    FxNativeRow rows[FX_PORT_SETUP_STOCK_ROW_COUNT + 2u];
    uintptr_t events[FX_PORT_SETUP_STOCK_ROW_COUNT + 2u];
    FxNativeEvent entry_events[2][18];
    FxNativeEvent navigation[18];
    _Atomic(FxNativeTextBank *) text_bank;
    _Atomic uint32_t text_lock;
    FxPortTaskScope task;
    _Atomic(void *) task_stack;
    uint8_t scratch[16385];
    FxPortModuleWorker **workers;
    FxPortServices **services;
    uint32_t capacity;
    FxResident **residents;
    FxPlatformOwner **owners;
    FxNativeUi **ui;
    uint32_t ui_count, ui_capacity;
    _Atomic(FxNativeApps *) apps;
    _Atomic(FxNativeModules *) management;
    _Atomic(FxAboutState *) about;
    _Atomic uint32_t management_accounted, ui_vector_accounted, stack_accounted;
    _Atomic(FxModuleBus *) bus;
    _Atomic uint32_t modules;
    _Atomic(FxObservation *) observation;
    _Atomic uint64_t observation_boot, observation_disconnect;
    _Atomic uint32_t boot_settled, task_start_error, loader_started;
    void *feature_state;
    FxCoreRuntime *runtime;
#if FX_CORE_PORT_ABI == 2
    FxPortCoreInline core;
#endif
};
_Static_assert(offsetof(FxPortState, setup) == 0, "Setup descriptor prefix at offset 0");

/* --- Dynamic text-ID layout helpers (port_state.c) --- */
uint32_t fx_port_ui_text_base(void);
uint32_t fx_port_about_text_base(void);
uint32_t fx_port_module_text_base(void);
uint32_t fx_port_text_count(void);

/* --- State & heap primitives (port_state.c) --- */
FxPortState *fx_port_state(void);
int fx_port_menu_ui_ready(void);
FxNativePage *fx_port_stock_page(uint32_t group, uint32_t id);
void *fx_port_allocate(uint32_t bytes);
void fx_port_release(void *memory);
void *fx_port_map_allocate(void *context, uint32_t bytes);
void fx_port_map_release(void *context, void *memory);
uint32_t fx_port_noop(void *p);
FxPortState *fx_port_ensure_early_state(void);

/* --- Core<->Port v3 immutable services bundle (port_state.c) --- */
extern const FxPortServicesV3 fx_port_services;
extern const FxNativeFontProfile fx_port_font_profile;

/* --- v3-ready opaque Core-struct accessors (port_state.c) --- */
FxNativeMenu *fx_port_core_menu(FxPortState *s);
FxNativeMenu *fx_port_core_wonder(FxPortState *s);
FxHookRegistry *fx_port_core_hooks(FxPortState *s);
FxNativeMappingRegistry *fx_port_core_mappings(FxPortState *s);
FxNativeUiDispatch *fx_port_core_ui_dispatch(FxPortState *s);
FxNativeUiSpace *fx_port_core_ui_space(FxPortState *s);
FxStartupService *fx_port_core_startup(FxPortState *s);
FxStartupFiles *fx_port_core_startup_files(FxPortState *s);
FxPtp *fx_port_core_ptp(FxPortState *s);
FxRtos *fx_port_core_rtos(FxPortState *s);
FxLinuxBridge *fx_port_core_linux(FxPortState *s);
FxNativeFont *fx_port_core_font(FxPortState *s);
FxTextRegions *fx_port_core_text_regions(FxPortState *s);
FxTextRegion *fx_port_core_text_region(FxPortState *s, uint32_t slot);
FxSharedAccounts *fx_port_core_accounts(FxPortState *s);
FxCapacityRegistry *fx_port_core_capacity(FxPortState *s);
FxNativeCapacityDomains *fx_port_core_capacity_domains(FxPortState *s);
FxNativeApps *fx_port_core_apps_storage(FxPortState *s);
FxWorkerWait *fx_port_core_loader_wait(FxPortState *s);
FxLoadTiming *fx_port_core_load_timing(FxPortState *s);

/* --- Menu profile & navigation helpers (port_state.c) --- */
const FxNativeEvent *fx_port_nav_table(const FxPortState *s);
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *template_row, uint64_t back);

/* --- Global service state getters (port_state.c) --- */
FxPtp *fx_port_menu_ptp(void);
FxRtos *fx_port_menu_rtos(void);
FxLinuxBridge *fx_port_menu_linux(void);
int fx_port_menu_ptp_active(void);
FxObservation *fx_port_menu_observation(int create);
uint64_t fx_port_menu_observation_boot(void);
uint64_t fx_port_menu_observation_disconnect_epoch(int bump);

/* --- PTP & startup files shell (port_ptp_shell.c) --- */
extern const FxStartupFileProfile fx_port_startup_file_profile;
void fx_port_ptp_disconnect(void);
void fx_port_ptp_init(FxPtp *p);
const FxNativePtpDescriptor *fx_port_ptp_lookup(uint32_t op);
void fx_port_ptp_session(uint32_t session);
uint32_t fx_port_ptp_operations(uint8_t *out, uint32_t capacity, const uint8_t *operations);
void fx_port_ptp_poll(void);

/* --- Module loader & startup backend (port_loader.c) --- */
void fx_port_load_once(FxPortState *s);
FxResult fx_port_start_modules(void *context);
FxResult fx_port_startup_health(void *context);
FxResult fx_port_startup_stop(void *context, uint32_t ep);
uint64_t fx_port_startup_token(void *context);

/* --- Lifecycle, attach, system dispatch (port_lifecycle.c) --- */
void fx_port_ensure_loader_started(FxPortState *s);
#ifdef FX_CARD_PORT_INPUTS
FxResult fx_port_card_port_attach(void);
#endif
uint64_t fx_port_system_dispatch(void *message, uint32_t sync);

/* --- About & font hooks (port_about_ui.c) --- */
FxAboutState *fx_port_about_ensure(FxPortState *s);
uint32_t fx_port_about_open_action(void *p);
void fx_port_font_enter(const void *request);
uint32_t fx_port_font_line_metrics(uintptr_t engine, uintptr_t layout, int32_t dimensions[2]);
void fx_port_font_leave(void);

/* --- Module UI, Apps page & Manager (port_module_ui.c) --- */
FxNativeUi *fx_port_module_ui(uint32_t index, int create);
FxResult fx_port_ui_space_ready(FxPortState *s);
FxNativePage *fx_port_apps_page(FxPortState *s, uint32_t page);
int fx_port_module_text(FxPortState *s, uint32_t id, const uint16_t **text, uint32_t *bytes);
uint32_t fx_port_manage_modules(void *p);

/* --- Core Menu UI (port_menu_ui.c) --- */
int fx_port_text_ensure(FxPortState *s, uint32_t required);
uint32_t fx_port_page_opened(void *context);
void fx_port_refresh_core(FxPortState *s);
void fx_port_try_install_menu(void);
FxNativePage *fx_port_menu_page(uint32_t group, uint32_t id);
void fx_port_menu_text(int32_t language, int32_t id, const uint16_t **text, uint32_t *bytes);
uint64_t fx_port_menu_navigate(uint32_t page);

/* Helper macro defining immutable PTP identity strictly from platform_port_profile.h. */
#define FX_PORT_DEFINE_PTP_IDENTITY(var_name, caps, app_sha, mod_sha, bld_sha) \
    static const FxPtpIdentity var_name = { \
        FX_PORT_PTP_VERSION_CODE, (caps), 3u | FX_PTP_FLAG_CONTROL, \
        FX_TARGET_MODEL, FX_TARGET_VERSION, (app_sha), (mod_sha), (bld_sha) \
    }

#ifdef FX_CARD_PORT_INPUTS
#define FX_PORT_DEFINE_CARD_ATTACH(prefix) \
    FxResult fx_##prefix##_card_port_attach(void) { return fx_port_card_port_attach(); }
#else
#define FX_PORT_DEFINE_CARD_ATTACH(prefix)
#endif

/* Helper macro defining target-prefixed entry adapters forwarding to shared port_* shell. */
#define FX_PORT_DEFINE_TARGET_EXPORTS(prefix) \
    FxNativePage *fx_##prefix##_menu_page(uint32_t g, uint32_t id) { return fx_port_menu_page(g, id); } \
    void fx_##prefix##_menu_text(int32_t l, int32_t id, const uint16_t **t, uint32_t *b) { fx_port_menu_text(l, id, t, b); } \
    uint64_t fx_##prefix##_menu_navigate(uint32_t p) { return fx_port_menu_navigate(p); } \
    uint64_t fx_##prefix##_system_dispatch(void *m, uint32_t s) { return fx_port_system_dispatch(m, s); } \
    void fx_##prefix##_font_enter(const void *r) { fx_port_font_enter(r); } \
    uint32_t fx_##prefix##_font_line_metrics(uintptr_t e, uintptr_t l, int32_t d[2]) { return fx_port_font_line_metrics(e, l, d); } \
    void fx_##prefix##_font_leave(void) { fx_port_font_leave(); } \
    const FxNativePtpDescriptor *fx_##prefix##_ptp_lookup(uint32_t o) { return fx_port_ptp_lookup(o); } \
    void fx_##prefix##_ptp_session(uint32_t s) { fx_port_ptp_session(s); } \
    uint32_t fx_##prefix##_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { return fx_port_ptp_operations(o, c, ops); } \
    FxPtp *fx_##prefix##_menu_ptp(void) { return fx_port_menu_ptp(); } \
    FxRtos *fx_##prefix##_menu_rtos(void) { return fx_port_menu_rtos(); } \
    FxLinuxBridge *fx_##prefix##_menu_linux(void) { return fx_port_menu_linux(); } \
    int fx_##prefix##_menu_ptp_active(void) { return fx_port_menu_ptp_active(); } \
    FX_PORT_DEFINE_CARD_ATTACH(prefix)

#if FX_CORE_PORT_ABI == 2
#define FX_PORT_DEFINE_CORE_METADATA(prefix, startup_magic, ptp_magic) \
    const uint32_t fx_##prefix##_startup_metadata[] = { \
        (startup_magic), 2u, (uint32_t)offsetof(FxPortState, core.startup), \
        (uint32_t)offsetof(FxStartupService, phase), \
        (uint32_t)offsetof(FxStartupService, desired), \
        (uint32_t)offsetof(FxStartupService, error), \
        (uint32_t)offsetof(FxStartupService, shutdown_epoch), \
        (uint32_t)offsetof(FxStartupService, shutdown_done_epoch), \
        (uint32_t)offsetof(FxStartupService, abnormal_flag), \
        (uint32_t)(offsetof(FxPortState, core.startup_files) + offsetof(FxStartupFiles, native_error)) \
    }; \
    const uint32_t fx_##prefix##_ptp_metadata[] = { \
        (ptp_magic), 1u, (uint32_t)offsetof(FxPortState, core.ptp), \
        (uint32_t)sizeof(FxPtp), \
        (uint32_t)offsetof(FxPtp, enabled), \
        (uint32_t)offsetof(FxPtp, generation), \
        (uint32_t)offsetof(FxPtp, executions) \
    }
#else
#define FX_PORT_DEFINE_CORE_METADATA(prefix, startup_magic, ptp_magic) \
    const uint32_t fx_##prefix##_startup_metadata[] = { \
        (startup_magic), 3u, (uint32_t)offsetof(FxPortState, runtime), \
        (uint32_t)offsetof(FxStartupService, phase), \
        (uint32_t)offsetof(FxStartupService, desired), \
        (uint32_t)offsetof(FxStartupService, error), \
        (uint32_t)offsetof(FxStartupService, shutdown_epoch), \
        (uint32_t)offsetof(FxStartupService, shutdown_done_epoch), \
        (uint32_t)offsetof(FxStartupService, abnormal_flag), \
        (uint32_t)offsetof(FxStartupFiles, native_error) \
    }; \
    const uint32_t fx_##prefix##_ptp_metadata[] = { \
        (ptp_magic), 2u, (uint32_t)offsetof(FxPortState, runtime), \
        (uint32_t)sizeof(FxPtp), \
        (uint32_t)offsetof(FxPtp, enabled), \
        (uint32_t)offsetof(FxPtp, generation), \
        (uint32_t)offsetof(FxPtp, executions) \
    }
#endif

/* Helper macro so thin camera hal_profile.c exports camera-prefixed metadata tables
 * matching the exact layout of fx_port_menu_metadata / startup / ptp metadata. */
#define FX_PORT_DEFINE_METADATA(prefix, menu_magic, startup_magic, ptp_magic) \
    const uint32_t fx_##prefix##_menu_metadata[] = { \
        (menu_magic), 4u, (uint32_t)sizeof(FxPortState), \
        (uint32_t)offsetof(FxPortState, magic), \
        (uint32_t)offsetof(FxPortState, phase), \
        (uint32_t)offsetof(FxPortState, activation), \
        (uint32_t)offsetof(FxPortState, error), \
        (uint32_t)offsetof(FxPortState, modules), \
        (uint32_t)offsetof(FxPortState, workers), \
        (uint32_t)offsetof(FxPortState, services), \
        (uint32_t)offsetof(FxPortState, management), \
        (uint32_t)offsetof(FxPortState, bus), \
        (uint32_t)offsetof(FxPortState, ui), \
        (uint32_t)offsetof(FxPlatformOwner, native_ui) \
    }; \
    FX_PORT_DEFINE_CORE_METADATA(prefix, startup_magic, ptp_magic)

#endif
