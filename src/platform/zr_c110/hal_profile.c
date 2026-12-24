/* Thin Nikon ZR C1.10/C2.00 HAL profile and target symbol adapters.
 * All shared runtime logic lives in src/platform/common/port_*.c;
 * ZR-specific observation/capture/trace hooks live in zr_features.c. */
#include "port_state.h"
#include "zr_target_addrs.h"
#include "c110_debug_identity.h"
#ifdef FX_C110_CAPTURE_EXPERIMENT
#include "fenestra_c110_capture_menu.h"
#endif

extern const FxPortFeatureHooks fx_zr_feature_hooks;
extern uint64_t fx_c110_system_original(void *, uint32_t);
extern uint64_t fx_c110_navigate_original(uint32_t);
extern const FxNativePtpDescriptor *fx_c110_ptp_original_lookup(uint32_t);
extern void fx_c110_ptp_original_session(uint32_t);
extern uint32_t fx_c110_ptp_original_operations(uint8_t *, uint32_t, const uint8_t *);

static void *zr_current_page(void) {
    return FX_PORT_FN(FX_PORT_GUI_CURRENT_PAGE, void *(*)(void))();
}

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

FX_PORT_DEFINE_PTP_IDENTITY(zr_ptp_identity, FX_PTP_CAPABILITIES,
                            fx_c110_debug_base, fx_c110_debug_package, fx_c110_debug_identity);

const FxNativePtpProfile fx_native_ptp_profile = {
    fx_port_menu_ptp, fx_port_menu_ptp_active,
    FX_PORT_FN(FX_ZR_U64(FX_ZR_PTP_BUF_FN), uint8_t *(*)(void)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_PTP_LEN_FN), uint32_t (*)(void)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_PTP_HDR_FN), const uint8_t *(*)(void)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_PTP_SEND_FN), void (*)(const uint8_t *, uint32_t, uint32_t, const void *, uint32_t)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_PTP_RECV_FN), uint32_t (*)(const uint8_t *, const uint8_t *, uint32_t, uint32_t)),
    fx_c110_ptp_original_lookup, fx_c110_ptp_original_session, fx_c110_ptp_original_operations,
    fx_port_ptp_disconnect,
    (const volatile uint32_t *)(uintptr_t)FX_ZR_U64(FX_ZR_PTP_STATE_PTR),
    (const uint8_t *)(uintptr_t)FX_ZR_U64(FX_ZR_PTP_RESP_BUF), 0x200u
};

const FxNativeLinuxProfile fx_native_linux_profile = {
    fx_port_menu_linux, fx_port_menu_ptp,
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_READY_PTR), const volatile uint8_t *),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_ADDR_PTR), const volatile uint64_t *),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_STATE_PTR), const volatile uint32_t *),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_CHAN_PTR), _Atomic uintptr_t *),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_BASE_PTR), const volatile uintptr_t *),
    FX_ZR_U64(FX_ZR_USB_IPC_START), FX_ZR_U64(FX_ZR_USB_IPC_END), 0xfff000u, FX_ZR_USB_VER_STR,
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_SEND_FN), uint32_t (*)(uint32_t, const uint8_t *)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_ALLOC_FN), uint8_t *(*)(uint32_t)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_FREE_FN), void (*)(void *)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_SUBMIT_FN), int32_t (*)(const void *)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_HELPER1_FN), int32_t (*)(void *)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_HELPER2_FN), int32_t (*)(void *)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_HELPER3_FN), int32_t (*)(uintptr_t, const void *, uint32_t)),
    FX_PORT_FN(FX_ZR_U64(FX_ZR_USB_HELPER4_FN), int32_t (*)(uintptr_t)),
    4u, 0u
};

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
#ifdef FX_C110_CAPTURE_EXPERIMENT
        .feature_text_slots = FX_VIDEO_MAX_MODES,
#else
        .feature_text_slots = 0u,
#endif
    },
    .ui = {
        .current_page = zr_current_page,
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
    .comm = {
        .ptp_capabilities = FX_PTP_CAPABILITIES,
        .ptp_identity = &zr_ptp_identity,
        .system_original = fx_c110_system_original,
        .navigate_original = fx_c110_navigate_original,
        .ptp_original_lookup = fx_c110_ptp_original_lookup,
        .ptp_original_session = fx_c110_ptp_original_session,
        .ptp_original_operations = fx_c110_ptp_original_operations,
    },
    .features = &fx_zr_feature_hooks,
};

const FxPortHal *fx_port_hal(void) { return &zr_hal; }

FX_PORT_DEFINE_TARGET_EXPORTS(c110)

FX_PORT_DEFINE_METADATA(c110, UINT32_C(0x46584331), UINT32_C(0x46584231), UINT32_C(0x46585032));
