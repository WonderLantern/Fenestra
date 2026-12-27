#ifndef FENESTRA_PORT_HAL_H
#define FENESTRA_PORT_HAL_H
#include "fenestra_port_services.h"

typedef struct FxPortState FxPortState;

extern const FxPortHal *fx_port_hal(void);
extern const FxPortBoardProfile *fx_port_board(void);

/* Shared typed profile & trampoline declaration macros so camera hal_profile.c
 * files stay pure data tables without duplicating externs or cast boilerplate. */
#define FX_PORT_DECLARE_TRAMPOLINES(prefix) \
    extern uint64_t fx_##prefix##_system_original(void *, uint32_t); \
    extern uint64_t fx_##prefix##_navigate_original(uint32_t); \
    extern const FxNativePtpDescriptor *fx_##prefix##_ptp_original_lookup(uint32_t); \
    extern void fx_##prefix##_ptp_original_session(uint32_t); \
    extern uint32_t fx_##prefix##_ptp_original_operations(uint8_t *, uint32_t, const uint8_t *)

#define FX_PORT_COMM_BUNDLE(prefix, caps, ident_ptr) { \
        .ptp_capabilities = (caps), .ptp_identity = (ident_ptr), \
        .system_original = fx_##prefix##_system_original, \
        .navigate_original = fx_##prefix##_navigate_original, \
        .ptp_original_lookup = fx_##prefix##_ptp_original_lookup, \
        .ptp_original_session = fx_##prefix##_ptp_original_session, \
        .ptp_original_operations = fx_##prefix##_ptp_original_operations, \
    }

#define FX_PORT_DEFINE_UI_LAYOUT(var, cur_fn, f0, f1, f2, f3, f4, f5, f6, f7) \
    static const FxNativeLayoutProfile var = { \
        (uintptr_t)(cur_fn), (uintptr_t)(f0), (uintptr_t)(f1), (uintptr_t)(f2), \
        (uintptr_t)(f3), (uintptr_t)(f4), (uintptr_t)(f5), (uintptr_t)(f6), (uintptr_t)(f7) \
    }

/* In v4 thin Card Ports (FX_CARD_PORT_INPUTS), state/active/disconnect are NULL so Core
 * resolves them internally with zero Core IAT imports in P_<TAG6>.BIN. */
#ifdef FX_CARD_PORT_INPUTS
#define FX_PORT_PTP_STATE_FN 0
#define FX_PORT_PTP_ACTIVE_FN 0
#define FX_PORT_PTP_DISCONNECT_FN 0
#define FX_PORT_LINUX_STATE_FN 0
#define FX_PORT_LINUX_PTP_FN 0
#else
#define FX_PORT_PTP_STATE_FN fx_port_menu_ptp
#define FX_PORT_PTP_ACTIVE_FN fx_port_menu_ptp_active
#define FX_PORT_PTP_DISCONNECT_FN fx_port_ptp_disconnect
#define FX_PORT_LINUX_STATE_FN fx_port_menu_linux
#define FX_PORT_LINUX_PTP_FN fx_port_menu_ptp
#endif

#define FX_PORT_DEFINE_PTP_PROFILE(prefix, buf_fn, len_fn, hdr_fn, send_fn, recv_fn, \
                                   state_ptr, resp_buf, resp_bytes) \
    const FxNativePtpProfile fx_native_ptp_profile = { \
        FX_PORT_PTP_STATE_FN, FX_PORT_PTP_ACTIVE_FN, \
        FX_PORT_FN((buf_fn), uint8_t *(*)(void)), \
        FX_PORT_FN((len_fn), uint32_t (*)(void)), \
        FX_PORT_FN((hdr_fn), const uint8_t *(*)(void)), \
        FX_PORT_FN((send_fn), void (*)(const uint8_t *, uint32_t, uint32_t, const void *, uint32_t)), \
        FX_PORT_FN((recv_fn), uint32_t (*)(const uint8_t *, const uint8_t *, uint32_t, uint32_t)), \
        fx_##prefix##_ptp_original_lookup, fx_##prefix##_ptp_original_session, \
        fx_##prefix##_ptp_original_operations, FX_PORT_PTP_DISCONNECT_FN, \
        (const volatile uint32_t *)(uintptr_t)(state_ptr), \
        (const uint8_t *)(uintptr_t)(resp_buf), (resp_bytes) \
    }

#define FX_PORT_DEFINE_LINUX_PROFILE(ready_p, addr_p, state_p, chan_p, base_p, \
                                     ipc_lo, ipc_hi, ipc_sz, ver_str, \
                                     send_fn, alloc_fn, free_fn, submit_fn, \
                                     h0, h1, h2, h3, slots, mode) \
    const FxNativeLinuxProfile fx_native_linux_profile = { \
        FX_PORT_LINUX_STATE_FN, FX_PORT_LINUX_PTP_FN, \
        FX_PORT_FN((ready_p), const volatile uint8_t *), \
        FX_PORT_FN((addr_p), const volatile uint64_t *), \
        FX_PORT_FN((state_p), const volatile uint32_t *), \
        FX_PORT_FN((chan_p), _Atomic uintptr_t *), \
        FX_PORT_FN((base_p), const volatile uintptr_t *), \
        (ipc_lo), (ipc_hi), (ipc_sz), (ver_str), \
        FX_PORT_FN((send_fn), uint32_t (*)(uint32_t, const uint8_t *)), \
        FX_PORT_FN((alloc_fn), uint8_t *(*)(uint32_t)), \
        FX_PORT_FN((free_fn), void (*)(void *)), \
        FX_PORT_FN((submit_fn), int32_t (*)(const void *)), \
        FX_PORT_FN((h0), int32_t (*)(void *)), \
        FX_PORT_FN((h1), int32_t (*)(void *)), \
        FX_PORT_FN((h2), int32_t (*)(uintptr_t, const void *, uint32_t)), \
        FX_PORT_FN((h3), int32_t (*)(uintptr_t)), \
        (slots), (mode) \
    }

/* Optional per-target About overrides from generated platform_port_profile.h. */
#ifndef FX_TARGET_PORT_VERSION
#define FX_TARGET_PORT_VERSION FX_ABOUT_VERSION_STRING
#endif
#ifndef FX_TARGET_PORT_AUTHOR
#define FX_TARGET_PORT_AUTHOR FX_ABOUT_FENESTRA_AUTHOR
#endif
#ifndef FX_TARGET_PORT_COPYRIGHT
#define FX_TARGET_PORT_COPYRIGHT "Copyright (c) 2026 Xizhe Wang"
#endif

/* Pure-data FxPortBoardProfile initializer macro from generated platform_port_profile.h. */
#define FX_PORT_DEFINE_BOARD_PROFILE(var_name, p_author, p_copyright, p_egg) \
    static const FxPortBoardProfile var_name = { \
        .model = FX_TARGET_MODEL, \
        .version = FX_TARGET_VERSION, \
        .tag = FX_TARGET_TAG, \
        .boot_flag_path = FX_TARGET_BOOT_FLAG_PATH, \
        .startup_slot0_path = FX_TARGET_STARTUP_SLOT0_PATH, \
        .startup_slot1_path = FX_TARGET_STARTUP_SLOT1_PATH, \
        .application_sha256 = FX_TARGET_IDENTITY, \
        .module_identity = FX_PORT_TARGET_IDENTITY, \
        .record_identity = FX_TARGET_RECORD_IDENTITY, \
        .ptp_version_code = FX_PORT_PTP_VERSION_CODE, \
        .card_stream_limit = 30u, \
        .card_stream_exhausted = UINT32_C(0x80000901), \
        .boot_drive = (uint32_t)(uint8_t)FX_TARGET_BOOT_DRIVE, \
        .ddr_min = FX_PORT_DDR_MIN, \
        .ddr_max = FX_PORT_DDR_MAX, \
        .heap_allocate = (uintptr_t)FX_PORT_HEAP_ALLOCATE, \
        .heap_release = (uintptr_t)FX_PORT_HEAP_RELEASE, \
        .task_create = (uintptr_t)FX_PORT_TASK_CREATE, \
        .task_resume = (uintptr_t)FX_PORT_TASK_RESUME, \
        .task_delay = (uintptr_t)FX_PORT_TASK_DELAY, \
        .card_open = (uintptr_t)FX_PORT_CARD_OPEN, \
        .card_read = (uintptr_t)FX_PORT_CARD_READ, \
        .card_write = (uintptr_t)FX_PORT_CARD_WRITE, \
        .card_close = (uintptr_t)FX_PORT_CARD_CLOSE, \
        .card_unlink = (uintptr_t)FX_PORT_CARD_UNLINK, \
        .card_rename = (uintptr_t)FX_PORT_CARD_RENAME, \
        .card_dir_open = (uintptr_t)FX_PORT_CARD_DIR_OPEN, \
        .card_dir_next = (uintptr_t)FX_PORT_CARD_DIR_NEXT, \
        .card_dir_close = (uintptr_t)FX_PORT_CARD_DIR_CLOSE, \
        .evt_create_2nd = FX_PORT_EVT_CREATE_2ND, \
        .evt_init_2nd = FX_PORT_EVT_INIT_2ND, \
        .evt_shutdown = FX_PORT_EVT_SHUTDOWN, \
        .evt_shutdown_cancel = FX_PORT_EVT_SHUTDOWN_CANCEL, \
        .evt_all_app_ready = FX_PORT_EVT_ALL_APP_READY, \
        .evt_app_ready_sync = FX_PORT_EVT_APP_READY_SYNC, \
        .evt_app_ready = FX_PORT_EVT_APP_READY, \
        .evt_card_mount = FX_PORT_EVT_CARD_MOUNT, \
        .setup_page_id = FX_PORT_SETUP_PAGE_ID, \
        .setup_stock_row_count = FX_PORT_SETUP_STOCK_ROW_COUNT, \
        .setup_template_row_index = FX_PORT_SETUP_TEMPLATE_ROW_INDEX, \
        .setup_first_text_id = FX_PORT_SETUP_FIRST_TEXT_ID, \
        .setup_template_text_id = FX_PORT_SETUP_TEMPLATE_TEXT_ID, \
        .stock_text_count = FX_PORT_STOCK_TEXT_COUNT, \
        .stock_language_count = FX_PORT_STOCK_LANGUAGE_COUNT, \
        .menu_stay_selector = FX_PORT_MENU_STAY_SELECTOR, \
        .menu_back_selector = FX_PORT_MENU_BACK_SELECTOR, \
        .setup_descriptor = (uintptr_t)FX_PORT_SETUP_DESCRIPTOR, \
        .setup_header = (uintptr_t)FX_PORT_SETUP_HEADER, \
        .setup_rows = (uintptr_t)FX_PORT_SETUP_ROWS, \
        .setup_events = (uintptr_t)FX_PORT_SETUP_EVENTS, \
        .page_roots = (uintptr_t)FX_PORT_PAGE_ROOTS, \
        .text_count_addr = (uintptr_t)FX_PORT_TEXT_COUNT_ADDR, \
        .locale_index_addr = (uintptr_t)FX_PORT_LOCALE_INDEX_ADDR, \
        .text_pool_root = (uintptr_t)FX_PORT_TEXT_POOL_ROOT, \
        .font_map_root = (uintptr_t)FX_PORT_FONT_MAP_ROOT, \
        .text_offsets_root = (uintptr_t)FX_PORT_TEXT_OFFSETS_ROOT, \
        .text_attr_root = (uintptr_t)FX_PORT_TEXT_ATTR_ROOT, \
        .menu_nav_table = (uintptr_t)FX_PORT_MENU_NAV_TABLE, \
        .menu_navigate_group = (uintptr_t)FX_PORT_MENU_NAVIGATE_GROUP, \
        .gui_mutex = (uintptr_t)FX_PORT_GUI_MUTEX, \
        .gui_lock_fn = (uintptr_t)FX_PORT_GUI_LOCK_FN, \
        .gui_unlock_fn = (uintptr_t)FX_PORT_GUI_UNLOCK_FN, \
        .gui_current_page = (uintptr_t)FX_PORT_GUI_CURRENT_PAGE, \
        .gui_find_row = (uintptr_t)FX_PORT_GUI_FIND_ROW, \
        .gui_row_child = (uintptr_t)FX_PORT_GUI_ROW_CHILD, \
        .gui_mark_dirty = (uintptr_t)FX_PORT_GUI_MARK_DIRTY, \
        .gui_compositor_submit = (uintptr_t)FX_PORT_GUI_COMPOSITOR_SUBMIT, \
        .gui_compositor_ctx = (uintptr_t)FX_PORT_GUI_COMPOSITOR_CTX, \
        .gui_value_child_id = FX_PORT_GUI_VALUE_CHILD_ID, \
        .gui_arrow_child_id = FX_PORT_GUI_ARROW_CHILD_ID, \
        .gui_title_child_id = FX_PORT_GUI_TITLE_CHILD_ID, \
        .gui_row_stride = FX_PORT_GUI_ROW_STRIDE, \
        .gui_value_stride = FX_PORT_GUI_VALUE_STRIDE, \
        .about = { \
            .port_version = FX_TARGET_PORT_VERSION, \
            .port_author = (p_author), \
            .port_copyright = (p_copyright), \
            .port_tag = FX_TARGET_PORT_FILE, \
            .route_count = 0u, \
            .easter_egg = (p_egg), \
        }, \
    }

#define FX_PORT_DEFINE_FONT_PROFILE(var_name) \
    static const FxNativeFontProfile var_name = { \
        (uintptr_t)FX_PORT_FONT_LOCK_FN, (uintptr_t)FX_PORT_FONT_UNLOCK_FN, \
        (uintptr_t)FX_PORT_FONT_ENGINE_PTR, (uintptr_t)FX_PORT_FONT_SELECT_FN, \
        (uintptr_t)FX_PORT_FONT_PREPARE_FN, (uintptr_t)FX_PORT_FONT_FALLBACK_DATA, \
        FX_PORT_FONT_FALLBACK_BYTES, (uintptr_t)FX_PORT_FONT_MEASURE_FN, \
        (uintptr_t)FX_PORT_FONT_SET_LAYOUT_FN \
    }

#ifdef FX_CARD_PORT_INPUTS
#define FX_PORT_DEFINE_SERVICES_V4(hal_var, board_var, font_var, obs_ptr) \
    extern const FxPortInstallSpec fx_card_port_install_spec; \
    extern const FxPortSafeFormatSpec fx_card_port_safe_format_spec; \
    extern const FxPortNvmSpec fx_card_port_nvm_spec; \
    extern const FxNorCpuNativeProfile fx_card_nor_cpu_profile; \
    const FxPortServicesV4 fx_port_services = { \
        .abi = FX_PORT_SERVICES_ABI, .bytes = (uint32_t)sizeof(FxPortServicesV4), \
        .callbacks = {0}, .hal = &(hal_var), .board = &(board_var), \
        .install = &fx_card_port_install_spec, .safe_format = &fx_card_port_safe_format_spec, \
        .nvm = &fx_card_port_nvm_spec, .nor_board = &fx_port_nor_board_spec, \
        .observation = (obs_ptr), .rom_bindings = fx_port_rom_bindings, \
        .rom_binding_count = FX_PORT_ROM_BINDING_COUNT, \
        .display_ui = {&fx_native_display_profile, &fx_native_ui_dispatch_profile, &(font_var)}, \
        .comm = {&fx_native_ptp_profile, &fx_native_linux_profile, &fx_native_rtos_profile, 0}, \
        .nor = {&fx_card_nor_cpu_profile}, \
    }
#else
#define FX_PORT_DEFINE_SERVICES_V4(hal_var, board_var, font_var, obs_ptr) \
    const FxPortServicesV4 fx_port_services = { \
        .abi = FX_PORT_SERVICES_ABI, .bytes = (uint32_t)sizeof(FxPortServicesV4), \
        .callbacks = {0}, .hal = &(hal_var), .board = &(board_var), \
        .observation = (obs_ptr), \
        .display_ui = {&fx_native_display_profile, &fx_native_ui_dispatch_profile, &(font_var)}, \
        .comm = {&fx_native_ptp_profile, &fx_native_linux_profile, &fx_native_rtos_profile, 0}, \
    }
#endif

#endif
