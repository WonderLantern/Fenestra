/* Pure-data Nikon ZR C1.10/C2.00 HAL & FxPortServicesV4 descriptor.
 * All shared runtime logic (menu, lifecycle, PTP, observation, installer,
 * safe-format, NVM guard) lives once in Core (BOOT.BIN). */
#include "platform_port_profile.h"
#include "port_state.h"
#include "zr_target_addrs.h"
#include "c110_debug_identity.h"
#ifdef FX_CARD_PORT_INPUTS
#include "platform_bindings.h"
extern const FxPortInstallSpec fx_card_port_install_spec;
extern const FxPortSafeFormatSpec fx_card_port_safe_format_spec;
extern const FxPortNvmSpec fx_card_port_nvm_spec;
extern const FxNorCpuNativeProfile fx_card_nor_cpu_profile;
#endif

FX_PORT_DECLARE_TRAMPOLINES(c110);

static const FxNativeLayoutProfile zr_ui_layout = {
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_CURRENT_PAGE, void *(*)(void)),
    (uintptr_t)FX_PORT_FN(FX_ZR_LAY_0, uint32_t (*)(void *, uint32_t)),
    (uintptr_t)FX_PORT_FN(FX_ZR_LAY_1, void (*)(void *, uint32_t, uint32_t)),
    (uintptr_t)FX_PORT_FN(FX_ZR_LAY_2, void (*)(void *, uint32_t, uint32_t)),
    (uintptr_t)FX_PORT_FN(FX_ZR_LAY_3, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(FX_ZR_LAY_4, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(FX_ZR_LAY_5, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(FX_ZR_LAY_6, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(FX_ZR_LAY_7, void (*)(void *))
};

static const FxNativeVisibilityProfile zr_ui_visibility = {
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_CURRENT_PAGE, void *(*)(void)),
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_FIND_ROW, void *(*)(uint32_t, void *)),
    (uintptr_t)FX_PORT_FN(FX_ZR_U64(FX_ZR_GUI_OBJ_VISIBLE), void (*)(void *, uint32_t)),
    FX_ZR_U64(FX_ZR_GUI_ROW_DRAW),
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_ROW_CHILD, void *(*)(void *, uint32_t)),
    FX_PORT_GUI_ROW_STRIDE, FX_PORT_GUI_ARROW_CHILD_ID, FX_PORT_GUI_VALUE_CHILD_ID
};

static const FxNativeTextProfile zr_ui_text = {
    FX_PORT_GUI_CURRENT_PAGE, FX_PORT_GUI_FIND_ROW, FX_PORT_GUI_ROW_CHILD,
    FX_ZR_GUI_OBJ_DISABLED, FX_ZR_GUI_OBJ_CONTENT, FX_ZR_GUI_TEXT_CACHE_REL, FX_ZR_GUI_ROW_DRAW,
    FX_PORT_GUI_VALUE_CHILD_ID, FX_PORT_GUI_ROW_STRIDE, FX_PORT_GUI_VALUE_STRIDE,
    FX_ZR_GUI_TEXT_ALIGN, FX_ZR_GUI_TEXT_MEASURE, FX_ZR_GUI_BOUNDS_GET
};

static const FxNativeEvent zr_editor_events[] = {
    {FX_ZR_EV_2B4, FX_ZR_ED_CB_2B4, 0x0u, 0u},
    {FX_ZR_EV_2B5, FX_ZR_ED_CB_2B5, 0x0u, 0u},
    {FX_ZR_EV_2B6, FX_ZR_ED_CB_2B6, 0x0u, 0u},
    {FX_ZR_EV_2B7, FX_ZR_ED_CB_2B7, 0x0u, 0u},
    {FX_ZR_EV_2BC, FX_ZR_ED_CB_2BC, 0x0u, 0u},
    {FX_ZR_EV_2CE, FX_ZR_ED_CB_2CE, 0x0u, 0u},
    {FX_ZR_EV_2CF, FX_ZR_ED_CB_2CF, 0x0u, 0u},
    {FX_ZR_EV_2D0, FX_ZR_ED_CB_2CF, FX_ZR_ED_COND, 0u},
    {FX_ZR_EV_2D1, FX_ZR_ED_CB_2CE, FX_ZR_ED_COND, 0u},
    {FX_ZR_EV_2DF, FX_ZR_ED_CB_2BC, 0x0u, 0u},
    {FX_ZR_EV_2E2, FX_ZR_ED_CB_2E2, 0x0u, 0u},
    {FX_ZR_EV_334, FX_ZR_ED_CB_334, 0x0u, 0u},
    {FX_ZR_EV_336, FX_ZR_ED_CB_336, 0x0u, 0u},
};

static const FxNativeUiEditorProfile zr_ui_editor = {
    (const FxNativePage *)(uintptr_t)FX_ZR_U64(FX_ZR_ED_TEMPLATE), zr_editor_events,
    13u, FX_ZR_ED_ACCEPT, FX_ZR_ED_CANCEL, FX_ZR_ED_BACK,
    FX_ZR_ED_INIT, FX_ZR_ED_READ, FX_ZR_ED_READY, FX_ZR_ED_TRANS, FX_PORT_GUI_CURRENT_PAGE
};

static const FxNativeUiReaderProfile zr_ui_reader = {
    {FX_PORT_GUI_CURRENT_PAGE, FX_PORT_GUI_FIND_ROW, FX_ZR_GUI_TEXT_CACHE_REL, FX_PORT_GUI_MARK_DIRTY,
     FX_ZR_RDR_TITLE_A, FX_ZR_RDR_TITLE_B, FX_PORT_GUI_TITLE_CHILD_ID},
    FX_ZR_GUI_TEXT_MEASURE, FX_ZR_GUI_BOUNDS_GET, 720u, 480u
};

static const FxNativeTitleProfile zr_ui_title = {
    FX_PORT_GUI_CURRENT_PAGE, FX_PORT_GUI_FIND_ROW, FX_ZR_GUI_TEXT_CACHE_REL, FX_PORT_GUI_MARK_DIRTY,
    FX_ZR_RDR_TITLE_A, FX_ZR_RDR_TITLE_B, FX_PORT_GUI_TITLE_CHILD_ID
};

static const FxNativeDialogStyle zr_ui_dialog = {
    (const FxNativeDescriptor *)(uintptr_t)FX_ZR_U64(FX_ZR_DIALOG_DESC),
    (const FxNativeRow *)(uintptr_t)FX_ZR_U64(FX_ZR_DIALOG_ROWS), 340u, 2u
};

static const FxObservationSegment zr_obs_segments[FX_OBS_SEGMENTS] = {
    {FX_ZR_U64(FX_ZR_OBS_SEG0), 408u, 0u}, {FX_ZR_U64(FX_ZR_OBS_SEG1), 100u, 0u},
    {FX_ZR_U64(FX_ZR_OBS_SEG2), 4u, 0u},   {FX_ZR_U64(FX_ZR_OBS_SEG3), 32u, 0u},
    {FX_ZR_U64(FX_ZR_OBS_SEG4), 192u, 0u}, {FX_ZR_U64(FX_ZR_OBS_SEG5), 64u, 0u},
    {FX_ZR_U64(FX_ZR_OBS_SEG6), 128u, 0u}, {FX_ZR_U64(FX_ZR_OBS_SEG7), 18u, 0u},
    {FX_ZR_U64(FX_ZR_OBS_SEG0), 408u, 0u}, {FX_ZR_U64(FX_ZR_OBS_SEG4), 192u, 0u}
};

static const FxPortObservationProfile zr_obs_profile = {
    .segments = zr_obs_segments,
    .segment_count = FX_OBS_SEGMENTS,
    .io_flags = FX_OBS_IO_PARAMETERIZED | FX_OBS_IO_VERIFY_PAIR,
    .describe_caps = 15u,
    .reserved = 0u,
    .pool_start = UINT64_C(0x8af5d9c00),
    .pool_end = UINT64_C(0x8f025fc00),
    .verify_mgr_entry = FX_ZR_U64(FX_ZR_OBS_MGR_ENTRY),
    .verify_pool_stride = 0x8a3400u,
    .verify_pool_w0 = 512u,
    .verify_pool_w1 = 0x40c86000u,
    .verify_pool_count = 120u,
    .verify_seg_a0 = 0u, .verify_seg_a1 = 8u,
    .verify_seg_b0 = 4u, .verify_seg_b1 = 9u,
};

FX_PORT_DEFINE_PTP_IDENTITY(zr_ptp_identity, FX_PTP_CAPABILITIES,
                            fx_c110_debug_base, fx_c110_debug_package, fx_c110_debug_identity);

FX_PORT_DEFINE_PTP_PROFILE(c110,
                           FX_ZR_U64(FX_ZR_PTP_BUF_FN), FX_ZR_U64(FX_ZR_PTP_LEN_FN),
                           FX_ZR_U64(FX_ZR_PTP_HDR_FN), FX_ZR_U64(FX_ZR_PTP_SEND_FN),
                           FX_ZR_U64(FX_ZR_PTP_RECV_FN), FX_ZR_U64(FX_ZR_PTP_STATE_PTR),
                           FX_ZR_U64(FX_ZR_PTP_RESP_BUF), 0x200u);

FX_PORT_DEFINE_LINUX_PROFILE(FX_ZR_U64(FX_ZR_USB_READY_PTR), FX_ZR_U64(FX_ZR_USB_ADDR_PTR),
                             FX_ZR_U64(FX_ZR_USB_STATE_PTR), FX_ZR_U64(FX_ZR_USB_CHAN_PTR),
                             FX_ZR_U64(FX_ZR_USB_BASE_PTR), FX_ZR_U64(FX_ZR_USB_IPC_START),
                             FX_ZR_U64(FX_ZR_USB_IPC_END), 0xfff000u, FX_ZR_USB_VER_STR,
                             FX_ZR_U64(FX_ZR_USB_SEND_FN), FX_ZR_U64(FX_ZR_USB_ALLOC_FN),
                             FX_ZR_U64(FX_ZR_USB_FREE_FN), FX_ZR_U64(FX_ZR_USB_SUBMIT_FN),
                             FX_ZR_U64(FX_ZR_USB_HELPER1_FN), FX_ZR_U64(FX_ZR_USB_HELPER2_FN),
                             FX_ZR_U64(FX_ZR_USB_HELPER3_FN), FX_ZR_U64(FX_ZR_USB_HELPER4_FN),
                             4u, 0u);

static const FxPortHal zr_hal = {
    .menu = {
        .state_magic = UINT32_C(0x46584331),
        .startup_meta_magic = UINT32_C(0x46584231),
        .ptp_meta_magic = UINT32_C(0x46585032),
        .nav_terminal = FX_ZR_EV_END,
        .nav_back_event = FX_ZR_EV_2B6,
        .nav_select_events = {FX_ZR_EV_2B7, FX_ZR_EV_2BC, FX_ZR_EV_2D0, FX_ZR_EV_2DF},
        .nav_compact_prefix = 0u,
        .nav_compact_terminal_index = 0u,
        .page_close_cb = FX_ZR_U64(FX_ZR_PAGE_EVENT_CB2),
        .entry_link_action = FX_PORT_MENU_BACK_CALLBACK,
        .setup_row_id_fenestra = 0x7ff0u,
        .setup_row_id_wonder = 0x7ff7u,
        .reserved0 = 0u,
    },
    .ui = {
        .current_page = FX_PORT_FN(FX_PORT_GUI_CURRENT_PAGE, void *(*)(void)),
        .layout = &zr_ui_layout,
        .visibility = &zr_ui_visibility,
        .text = &zr_ui_text,
        .editor = &zr_ui_editor,
        .reader = &zr_ui_reader,
        .title = &zr_ui_title,
        .dialog = &zr_ui_dialog,
        .menu_draw = {FX_ZR_GUI_DIRTY_CANVAS, FX_ZR_GUI_OBJ_DISPATCH, FX_ZR_GUI_GLOBAL_TARGET,
                      FX_ZR_GUI_DRAW_REFRESH, FX_ZR_GUI_LIST_ADD, FX_ZR_GUI_FIND_ROW,
                      FX_PORT_GUI_TITLE_CHILD_ID, 0u},
    },
    .comm = FX_PORT_COMM_BUNDLE(c110, FX_PTP_CAPABILITIES, &zr_ptp_identity),
};

FX_PORT_DEFINE_BOARD_PROFILE(zr_board, FX_ABOUT_FENESTRA_AUTHOR, "Copyright (c) 2026 Xizhe Wang", 0);
FX_PORT_DEFINE_FONT_PROFILE(zr_font);

const FxPortServicesV4 fx_port_services = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = (uint32_t)sizeof(FxPortServicesV4),
    .callbacks = {0},
    .hal = &zr_hal,
    .board = &zr_board,
#ifdef FX_CARD_PORT_INPUTS
    .install = &fx_card_port_install_spec,
    .safe_format = &fx_card_port_safe_format_spec,
    .nvm = &fx_card_port_nvm_spec,
    .nor_board = &fx_port_nor_board_spec,
    .rom_bindings = fx_port_rom_bindings,
    .rom_binding_count = FX_PORT_ROM_BINDING_COUNT,
    .nor = {.nor_cpu = &fx_card_nor_cpu_profile},
#else
    .install = 0,
    .safe_format = 0,
    .nvm = 0,
    .nor_board = 0,
    .rom_bindings = 0,
    .rom_binding_count = 0u,
    .nor = {0},
#endif
    .observation = &zr_obs_profile,
    .display_ui = {
        .display = &fx_native_display_profile,
        .ui_dispatch = &fx_native_ui_dispatch_profile,
        .font = &zr_font,
    },
    .comm = {
        .ptp = &fx_native_ptp_profile,
        .linux_ipc = &fx_native_linux_profile,
        .rtos = &fx_native_rtos_profile,
        .startup_files = 0,
    },
};

FX_PORT_DEFINE_TARGET_EXPORTS(c110)

FX_PORT_DEFINE_METADATA(c110, UINT32_C(0x46584331), UINT32_C(0x46584231), UINT32_C(0x46585032));
