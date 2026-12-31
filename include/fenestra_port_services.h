#ifndef FENESTRA_PORT_SERVICES_H
#define FENESTRA_PORT_SERVICES_H
#include "fenestra_about.h"
#include "fenestra_file_card.h"
#include "fenestra_native_display.h"
#include "fenestra_native_font.h"
#include "fenestra_native_linux.h"
#include "fenestra_native_menu.h"
#include "fenestra_native_ptp.h"
#include "fenestra_native_rtos.h"
#include "fenestra_native_text.h"
#include "fenestra_native_title.h"
#include "fenestra_native_ui_dispatch.h"
#include "fenestra_native_ui_editor.h"
#include "fenestra_native_ui_reader.h"
#include "fenestra_native_visibility.h"
#include "fenestra_nor_cpu_native.h"
#include "fenestra_nor_redirect_port.h"
#include "fenestra_nvm_virtual.h"
#include "fenestra_observation.h"
#include "fenestra_platform.h"
#include "fenestra_startup.h"
#include "fenestra_startup_files.h"

#define FX_PORT_SERVICES_ABI 4u
#define FX_PORT_MAX_ROUTES 256u
#define FX_PORT_MAX_SETUP_ROWS 96u

typedef struct {
    /* Optional DDR heap & timing overrides (NULL in thin v4 Port -> Core uses board profile). */
    void    *(*allocate)(uint32_t bytes, uint32_t flags);
    void     (*release)(void *ptr);
    int32_t  (*delay_ms)(uint32_t ms);
    uint64_t (*now_ms)(void);
    int      (*ram_writable)(uintptr_t addr, uint32_t bytes);

    /* Optional lifecycle & GUI-mutex-locked overrides (NULL in thin v4 Port -> Core handles directly). */
    void     (*module_fault)(FxPlatformOwner *owner, FxResult error);
    uint32_t (*module_loaded)(const char *id);
    FxResult (*apps_flush_native)(void);
    FxResult (*ui_flush_owner)(FxPlatformOwner *owner);

    /* Hardware DDR instruction patcher (decoupled from FxHookRegistry in Track C2). */
    FxResult (*patch_ddr)(void *context, uintptr_t address, uint32_t expected_insn, uint32_t new_insn);
    void     *patch_context;

    /* Optional I/O vtables for standalone Core unit tests. */
    const FxCardIO        *card_io;
    const FxStartupIO     *startup_io;
    const FxNvmVirtualIO  *nvm_io;
    const FxObservationIO *observation_io;
} FxPortCoreCallbacks;

/* Grouped immutable display/UI HAL bundle. */
typedef struct FxPortDisplayUiBundle {
    void *(*current_page)(void);
    const FxNativeLayoutProfile *layout;
    const FxNativeVisibilityProfile *visibility;
    const FxNativeTextProfile *text;
    const FxNativeUiEditorProfile *editor;
    const FxNativeUiReaderProfile *reader;
    const FxNativeTitleProfile *title;
    const FxNativeDialogStyle *dialog;
    FxNativeMenuDrawProfile menu_draw;
} FxPortDisplayUiBundle;

/* Grouped immutable menu & navigation HAL bundle. */
typedef struct FxPortMenuBundle {
    uint32_t state_magic;
    uint32_t startup_meta_magic;
    uint32_t ptp_meta_magic;
    uint32_t nav_terminal;
    uint32_t nav_back_event;
    uint32_t nav_select_events[4];
    uint32_t nav_compact_prefix;
    uint32_t nav_compact_terminal_index;
    uintptr_t page_close_cb;
    uintptr_t entry_link_action; /* 0 = use common noop callback */
    uint32_t setup_row_id_fenestra;
    uint32_t setup_row_id_wonder;
    uint32_t reserved0;
} FxPortMenuBundle;

/* Grouped immutable comm / identity / displaced-trampoline HAL bundle. */
typedef struct FxPortCommBundle {
    uint32_t ptp_capabilities;
    const FxPtpIdentity *ptp_identity;
    uint64_t (*system_original)(void *message, uint32_t sync);
    uint64_t (*navigate_original)(uint32_t page);
    const FxNativePtpDescriptor *(*ptp_original_lookup)(uint32_t op);
    void (*ptp_original_session)(uint32_t session);
    uint32_t (*ptp_original_operations)(uint8_t *out, uint32_t capacity, const uint8_t *operations);
} FxPortCommBundle;

/* Pure-data per-camera HAL descriptor (zero feature hooks; camera-specific C code eliminated). */
typedef struct FxPortHal {
    FxPortMenuBundle menu;
    FxPortDisplayUiBundle ui;
    FxPortCommBundle comm;
} FxPortHal;

/* Immutable per-target ROM addresses, event IDs, Setup page descriptors, and Port About info.
 * Replaces compile-time FX_PORT_* / FX_TARGET_* macros so shared runtime lives once in BOOT.BIN. */
typedef struct FxPortBoardProfile {
    const char *model;
    const char *version;
    const char *tag;
    const char *boot_flag_path;
    const char *startup_slot0_path;
    const char *startup_slot1_path;
    uint8_t application_sha256[32];
    uint8_t module_identity[32];
    uint32_t record_identity;
    uint32_t ptp_version_code;
    uint32_t card_stream_limit;
    uint32_t card_stream_exhausted;
    uint32_t boot_drive;
    uint32_t reserved0;
    uint64_t ddr_min, ddr_max;

    uintptr_t heap_allocate, heap_release;
    uintptr_t task_create, task_resume, task_delay;

    uintptr_t card_open, card_read, card_write, card_close;
    uintptr_t card_unlink, card_rename;
    uintptr_t card_dir_open, card_dir_next, card_dir_close;

    uint32_t evt_create_2nd, evt_init_2nd;
    uint32_t evt_shutdown, evt_shutdown_cancel;
    uint32_t evt_all_app_ready, evt_app_ready_sync, evt_app_ready, evt_card_mount;

    uint32_t setup_page_id, setup_stock_row_count;
    uint32_t setup_template_row_index, setup_first_text_id, setup_template_text_id;
    uint32_t stock_text_count, stock_language_count;
    uint32_t menu_stay_selector, menu_back_selector, reserved1;
    uintptr_t setup_descriptor, setup_header, setup_rows, setup_events;
    uintptr_t page_roots, text_count_addr, locale_index_addr;
    uintptr_t text_pool_root, font_map_root, text_offsets_root, text_attr_root;
    uintptr_t menu_nav_table, menu_navigate_group;

    uintptr_t gui_mutex, gui_lock_fn, gui_unlock_fn;
    uintptr_t gui_current_page, gui_find_row, gui_row_child, gui_mark_dirty;
    uintptr_t gui_compositor_submit, gui_compositor_ctx;
    uint32_t gui_value_child_id, gui_arrow_child_id, gui_title_child_id;
    uint32_t gui_row_stride, gui_value_stride, reserved2;

    FxPortAboutInfo about;
} FxPortBoardProfile;

/* Pure-data route entry patched into stock firmware by Core's card_port_install.c. */
typedef struct FxPortRoute {
    uint64_t gate;
    uint32_t site, before, link, reserved;
} FxPortRoute;

/* Immutable Card-Boot installation spec (eliminates card_boot_native.c from P_<TAG6>.BIN). */
typedef struct FxPortInstallSpec {
    const FxPortRoute *routes;
    uint32_t route_count;
    uint32_t max_drive_index;
    _Atomic uint32_t *phase_word; /* Points into Port RW .data (fx_card_port_phase). */
    uint64_t ddr_min, ddr_max;
    uintptr_t control_address, alias_address, alias_slot_address, progress_address;
    uintptr_t mmu_context;
    uintptr_t ctx_map, ctx_unmap, ctx_protect, ctx_attributes;
    uintptr_t boot_map, boot_unmap, boot_attributes, invalidate_all;
    uintptr_t drive_index, drive_status;
    uintptr_t heap_allocate, heap_release, task_delay;
    uint32_t boot_drive, reserved;
} FxPortInstallSpec;

/* Immutable Safe Format spec passed to Core's card_safe_format runtime. */
typedef struct FxPortSafeFormatSpec {
    uintptr_t allocate, release;
    uintptr_t dir_open, dir_next, dir_close;
    uintptr_t unlink, rmdir, mkdir, setattr;
    const char *const *media_dirs;
    uint32_t media_dir_count;
    uint32_t boot_drive;
} FxPortSafeFormatSpec;

/* Immutable NVM Guard + Virtual NVM spec passed to Core's nvm_guard / nvm_virtual runtime. */
typedef struct FxPortNvmSpec {
    const uint64_t *masks;
    uint32_t mask_words;
    uint32_t replay_count;
    const FxNvmReplaySpec *replay_specs;
    uint64_t ram_lo, ram_hi;
    uintptr_t allocate, release;
    uintptr_t open, read, write, close, unlink, mkdir, task_delay;
    uint32_t boot_drive;
    char tag6[8];
    uint8_t target_sha256[32];
} FxPortNvmSpec;

/* Pure-data ROM NOR window + redirect board spec (zero Core function pointers in Port). */
typedef struct FxPortNorBoardSpec {
    uint64_t nor_origin, nor_length;
    uintptr_t request_mutex;
    uintptr_t try_lock, unlock;
    uintptr_t describe;
    uint32_t max_resource;
    uint32_t latched_count;
    uint64_t code_begin, code_end;
    const FxNorLatchedSlot *latched_slots;
} FxPortNorBoardSpec;

/* Optional pure-data Template-1 observation profile (e.g. Nikon ZR 10-segment layout; NULL on Z9/Z6III). */
typedef struct FxPortObservationProfile {
    const FxObservationSegment *segments;
    uint32_t segment_count;
    uint32_t io_flags;
    uint32_t describe_caps;
    uint32_t reserved;
    uint64_t pool_start, pool_end;
    uint64_t verify_mgr_entry;
    uint32_t verify_pool_stride;
    uint32_t verify_pool_w0, verify_pool_w1, verify_pool_count;
    uint32_t verify_seg_a0, verify_seg_a1, verify_seg_b0, verify_seg_b1;
} FxPortObservationProfile;

typedef struct {
    const FxNativeDisplayProfile    *display;
    const FxNativeUiDispatchProfile *ui_dispatch;
    const FxNativeFontProfile       *font;
} FxPortServiceDisplayUi;

typedef struct {
    const FxNativePtpProfile   *ptp;
    const FxNativeLinuxProfile *linux_ipc;
    const FxNativeRtosProfile  *rtos;
    const FxStartupFileProfile *startup_files; /* Optional in v4: Core builds from board profile when NULL. */
} FxPortServiceComm;

typedef struct {
    const FxNorCpuNativeProfile *nor_cpu;
} FxPortServiceNor;

typedef struct {
    uint32_t abi;    /* FX_PORT_SERVICES_ABI (4u) */
    uint32_t bytes;  /* sizeof(FxPortServicesV4) */
    FxPortCoreCallbacks              callbacks;
    const FxPortHal                 *hal;
    const FxPortBoardProfile        *board;
    const FxPortInstallSpec         *install;
    const FxPortSafeFormatSpec      *safe_format;
    const FxPortNvmSpec             *nvm;
    const FxPortNorBoardSpec        *nor_board;
    const FxPortObservationProfile  *observation;
    const FxNamedBinding            *rom_bindings;
    uint32_t                         rom_binding_count;
    uint32_t                         reserved_v4;
    FxPortServiceDisplayUi           display_ui;
    FxPortServiceComm                comm;
    FxPortServiceNor                 nor;
} FxPortServicesV4;

#endif
