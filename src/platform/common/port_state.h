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
#include "fenestra_port_card_shim.h"

#define FX_PORT_FN(a, t) ((t)(uintptr_t)(a))
#define FX_PORT_SETUP_ID (fx_port_board()->setup_page_id)
#define FX_PORT_FENESTRA_ID FX_NATIVE_FENESTRA_PAGE
#define FX_PORT_WONDER_ID FX_NATIVE_WONDER_PAGE
#define FX_PORT_TEXT_BASE (fx_port_board()->stock_text_count)
#define FX_PORT_UI_PAGE_BASE FX_NATIVE_MODULE_PAGE_BASE
#define FX_PORT_MODULE_TEXT_STRIDE (FX_NATIVE_UI_TEXTS + 2u)
#define FX_PORT_TEXT_INITIAL_ROOM 4096u
#define FX_PORT_LANGUAGES (fx_port_board()->stock_language_count)

typedef struct FxPortObservationState FxPortObservationState;
typedef struct FxPortWorkerPool FxPortWorkerPool;
typedef struct FxPortLifecycleCtrl FxPortLifecycleCtrl;
typedef struct FxPortDirSnapshot FxPortDirSnapshot;
typedef struct FxPortBootPlan FxPortBootPlan;
typedef struct {
    _Atomic uint32_t ready; /* 0=empty, 1=FINISHED (module_loaded==1), 2=FAULT/QUIESCED (telemetry only) */
    uint32_t final_phase, final_error;
    uint32_t invocations, ctx_checks, ctx_errors;
    uint32_t el0_entries, el0_exits, faults;
    uint32_t mod_bytes, pkg_bytes, entry_offset;
    uint64_t esr, elr, far, hw_irq;
    char id[FX_MODULE_ID_BYTES];
} FxPortFinishedSlot;

struct FxPortState {
    /* Must remain at offset 0: Nikon Setup page->descriptor points to (uintptr_t)s. */
    FxNativeDescriptor setup;
    uint32_t magic;
    _Atomic uint32_t installed, menu_attached, menu_claiming;
    _Atomic uint32_t safe_format_off, nvm_guard_latched, clear_nvm_requested;
    _Atomic uint32_t activation, phase, error;
    FxNativeRow rows[FX_PORT_MAX_SETUP_ROWS + 2u];
    uintptr_t events[FX_PORT_MAX_SETUP_ROWS + 2u];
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
    _Atomic(const FxAboutEasterEgg *) fenestra_egg;
    _Atomic uint32_t management_accounted, ui_vector_accounted, stack_accounted;
    _Atomic(FxModuleBus *) bus;
    _Atomic uint32_t modules;
    _Atomic(FxObservation *) observation;
    _Atomic uint64_t observation_boot, observation_disconnect;
    _Atomic uint32_t boot_settled, nvm_replay_closed, task_start_error, loader_started;
    _Atomic uint32_t ptp_ext_lock;
    void *ptp_ext_slab;
    uint32_t ptp_ext_payload;
    _Atomic uint32_t ptp_ext_attached, ptp_ext_tried, ptp_ext_detach_pending;
    FxPortObservationState *obs_state;
    FxCoreRuntime *runtime;
    _Atomic uint32_t slot_readers;
    _Atomic(FxPortWorkerPool *) worker_pool;
    FxPortFinishedSlot *finished;
    _Atomic(FxPortLifecycleCtrl *) lifecycle_ctrl;
    _Atomic uint32_t pending_triggers;
    FxPortDirSnapshot *dir_snapshot;
    FxPortBootPlan *boot_plan;
    _Atomic uint32_t dir_snap_dirty;
    uint32_t boot_plan_armed;
};
_Static_assert(offsetof(FxPortState, setup) == 0, "Setup descriptor prefix at offset 0");

static inline void fx_port_slot_read_enter(FxPortState *s) {
    if (s) atomic_fetch_add_explicit(&s->slot_readers, 1u, memory_order_seq_cst);
}
static inline void fx_port_slot_read_leave(FxPortState *s) {
    if (s) atomic_fetch_sub_explicit(&s->slot_readers, 1u, memory_order_seq_cst);
}
static inline FxPortModuleWorker *fx_port_slot_worker(const FxPortState *s, uint32_t i) {
    return (s && s->workers) ? __atomic_load_n(&s->workers[i], __ATOMIC_ACQUIRE) : 0;
}
static inline FxPortServices *fx_port_slot_service(const FxPortState *s, uint32_t i) {
    return (s && s->services) ? __atomic_load_n(&s->services[i], __ATOMIC_ACQUIRE) : 0;
}
static inline FxPlatformOwner *fx_port_slot_owner(const FxPortState *s, uint32_t i) {
    return (s && s->owners) ? __atomic_load_n(&s->owners[i], __ATOMIC_ACQUIRE) : 0;
}
static inline FxResident *fx_port_slot_resident(const FxPortState *s, uint32_t i) {
    return (s && s->residents) ? __atomic_load_n(&s->residents[i], __ATOMIC_ACQUIRE) : 0;
}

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
void fx_port_release_unanchored_state(FxPortState *s, int created_unanchored);
void fx_port_module_fault(FxPlatformOwner *owner, FxResult error);
void fx_port_finished_record(FxPortState *s, uint32_t slot_id, FxPortModuleWorker *w,
                             const char *id, uint32_t final_phase, uint32_t final_err);
int fx_port_stop_retained_service(FxPortServices *svc);
uint32_t fx_port_module_loaded(const char *id);
FxResult fx_port_apps_flush_native(void);
FxResult fx_port_ui_flush_owner(FxPlatformOwner *owner);

/* --- Core<->Port v4 immutable services bundle (defined in Port hal_profile.c) --- */
#ifndef FX_UNIVERSAL_CORE
extern const FxPortServicesV4 fx_port_services;
#endif

/* --- Core-owned runtime subsystem accessors (port_state.c) --- */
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
FxWorkerWait *fx_port_core_boot_wait(FxPortState *s);
FxLoadTiming *fx_port_core_load_timing(FxPortState *s);

/* --- Menu profile & navigation helpers (port_state.c) --- */
const FxNativeEvent *fx_port_nav_table(const FxPortState *s);
FxNativeMenuProfile fx_port_make_menu_profile(const FxPortState *s, const FxNativePage *parent,
                                              const FxNativeRow *template_row, uint64_t back);
static inline const FxNativeRow *fx_port_setup_template_row(const FxPortState *s) {
    const FxPortBoardProfile *b = fx_port_board();
    uint32_t idx = (b && b->setup_template_row_index < FX_PORT_MAX_SETUP_ROWS) ? b->setup_template_row_index : 0u;
    return &s->rows[idx + 2u];
}

/* --- Global service state getters (port_state.c) --- */
FxPtp *fx_port_menu_ptp(void);
FxRtos *fx_port_menu_rtos(void);
FxLinuxBridge *fx_port_menu_linux(void);
int fx_port_menu_ptp_active(void);
FxObservation *fx_port_menu_observation(int create);
uint64_t fx_port_menu_observation_boot(void);
uint64_t fx_port_menu_observation_disconnect_epoch(int bump);

/* --- PTP, Observation & startup files shell (port_ptp_shell.c / port_observation.c) --- */
const FxStartupFileProfile *fx_port_startup_file_profile(FxPortState *s);
void fx_port_ptp_disconnect(void);
void fx_port_ptp_init(FxPtp *p);
void fx_port_ptp_ensure_buffers(FxPortState *s);
void fx_port_ptp_try_detach_buffers(FxPortState *s);
void fx_port_ptp_set_enabled(FxPortState *s, int enabled);
const FxNativePtpDescriptor *fx_port_ptp_lookup(uint32_t op);
void fx_port_ptp_session(uint32_t session);
uint32_t fx_port_ptp_operations(uint8_t *out, uint32_t capacity, const uint8_t *operations);
void fx_port_ptp_poll(void);
uint32_t fx_port_observation_request(FxPortState *s, const uint8_t *in, uint32_t bytes,
                                     uint8_t *out, uint32_t *count);
void fx_port_observation_cancel(FxPortState *s, uint32_t reason);
int fx_port_observation_quiesced(FxPortState *s);

/* --- Module loader & startup backend (port_loader.c / port_lifecycle_tier.c) --- */
FxPortWorkerPool *fx_port_ensure_worker_pool(FxPortState *s);
void fx_port_load_once(FxPortState *s);
FxResult fx_port_start_modules(void *context);
FxResult fx_port_startup_health(void *context);
FxResult fx_port_startup_stop(void *context, uint32_t ep);
uint64_t fx_port_startup_token(void *context);
#include "fenestra_module_lifecycle.h"
FxResult fx_port_lifecycle_register_ondemand(FxPortState *s, const FxDiscoveredModule *entry, uint32_t trigger_mask);
uint32_t fx_port_lifecycle_trigger(FxPortState *s, uint32_t trigger_mask);
uint32_t fx_port_lifecycle_leave(FxPortState *s, uint32_t trigger_mask);
void fx_port_lifecycle_poll(FxPortState *s);
void fx_port_lifecycle_shutdown(FxPortState *s);
int fx_port_lifecycle_stop_retained(FxPortState *s);
FxResult fx_port_lifecycle_cache_load(FxPortState *s, const FxDiscoveredModule *inv, uint32_t inv_count,
                                      const uint8_t target_sha[32], FxIndexCacheEntry **out_entries, uint32_t *out_count);
void fx_port_lifecycle_cache_save(FxPortState *s, const FxIndexCacheEntry *entries, uint32_t count,
                                  const uint8_t target_sha[32], uint64_t dir_fp);
int fx_port_lifecycle_try_cached(FxPortState *s, const FxIndexCacheEntry *cache, uint32_t cache_cnt,
                                 uint32_t i, FxDiscoveredModule *entry);
int fx_port_lifecycle_cache_hydrate(const FxIndexCacheEntry *cache, uint32_t cache_cnt,
                                    FxDiscoveredModule *entry, uint32_t *tier,
                                    uint32_t *mask, uint32_t *boot_flags);
void fx_port_lifecycle_record_scan(FxIndexCacheEntry *scan_out, uint32_t *scan_cnt,
                                   const FxDiscoveredModule *entry, uint32_t tier, uint32_t mask);
void fx_port_lifecycle_try_reclaim_el1(FxPortState *s, uint32_t i, const char *id);
void fx_port_dir_snapshot_capture(FxPortState *s);
void fx_port_dir_snapshot_capture_io(FxPortState *s, const FxModuleDirectory *io, const FxStartupIO *startup_io);
void fx_port_dir_snapshot_free(FxPortState *s);
int fx_port_dir_snapshot_index_present(const FxPortState *s);
int fx_port_dir_snapshot_bind_io(const FxPortState *s, const FxModuleDirectory *live_io,
                                 void *ctx_storage, uint32_t ctx_bytes, FxModuleDirectory *out_io);
FxPortBootPlan *fx_port_boot_plan_begin(FxPortState *s, uint32_t *early_out, uint32_t *deferred_out);
int fx_port_boot_plan_run_early(FxPortState *s, FxPortBootPlan *plan);
int fx_port_boot_plan_step_deferred(FxPortState *s, FxPortBootPlan *plan);
void fx_port_boot_plan_abort(FxPortState *s, FxPortBootPlan *plan, int mark_phase_done);

/* --- Lifecycle, attach, system dispatch (port_lifecycle.c) --- */
void fx_port_ensure_loader_started(FxPortState *s);
#if defined(FX_UNIVERSAL_CORE) || defined(FX_CARD_PORT_INPUTS)
FxResult fx_port_card_port_attach(void);
#endif
uint64_t fx_port_system_dispatch(void *message, uint32_t sync);

/* --- About, easter egg & font hooks (port_about_ui.c) --- */
const FxAboutEasterEgg *fx_about_get_fenestra_easter_egg(void);
void fx_about_set_fenestra_easter_egg(const FxAboutEasterEgg *egg);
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

/* In v4 thin Card Ports (FX_CARD_PORT_INPUTS), route gates jump directly to Core
 * fx_port_* entrypoints; zero target-prefixed wrapper functions are emitted in Port. */
#ifdef FX_CARD_PORT_INPUTS
#define FX_PORT_DEFINE_TARGET_EXPORTS(prefix)
#else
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
    int fx_##prefix##_menu_ptp_active(void) { return fx_port_menu_ptp_active(); }
#endif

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
