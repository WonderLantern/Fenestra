/* Thin Nikon Z9 C5.32/C5.33 HAL profile and target symbol adapters.
 * All runtime logic lives in src/platform/common/port_*.c. */
#include "port_state.h"
#include "z9_debug_identity.h"

#define Z9_PTP_CAPS ((1u << (FX_PTP_STATUS - 1u)) | (1u << (FX_PTP_ECHO - 1u)) | \
                     (1u << (FX_PTP_IDENTITY - 1u)) | (1u << (FX_PTP_RTOS_MONITOR - 1u)) | \
                     (1u << (FX_PTP_LINUX_BRIDGE - 1u)))

extern uint64_t fx_z9_system_original(void *, uint32_t);
extern uint64_t fx_z9_navigate_original(uint32_t);
extern const FxNativePtpDescriptor *fx_z9_ptp_original_lookup(uint32_t);
extern void fx_z9_ptp_original_session(uint32_t);
extern uint32_t fx_z9_ptp_original_operations(uint8_t *, uint32_t, const uint8_t *);

static void *z9_current_page(void) {
    return FX_PORT_FN(FX_PORT_GUI_CURRENT_PAGE, void *(*)(void))();
}

static const FxNativeLayoutProfile z9_ui_layout = {
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_CURRENT_PAGE, void *(*)(void)),
    (uintptr_t)FX_PORT_FN(0x403b037c, uint32_t (*)(void *, uint32_t)),
    (uintptr_t)FX_PORT_FN(0x403b0490, void (*)(void *, uint32_t, uint32_t)),
    (uintptr_t)FX_PORT_FN(0x403b05d0, void (*)(void *, uint32_t, uint32_t)),
    (uintptr_t)FX_PORT_FN(0x403b03f8, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(0x403aed7c, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(0x403af040, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(0x403b0874, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(0x403af294, void (*)(void *))
};

static const FxNativeVisibilityProfile z9_ui_visibility = {
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_CURRENT_PAGE, void *(*)(void)),
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_FIND_ROW, void *(*)(uint32_t, void *)),
    (uintptr_t)FX_PORT_FN(0x403ec9d0, void (*)(void *, uint32_t)),
    UINT64_C(0x4031f4ac),
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_ROW_CHILD, void *(*)(void *, uint32_t)),
    FX_PORT_GUI_ROW_STRIDE, FX_PORT_GUI_ARROW_CHILD_ID, FX_PORT_GUI_VALUE_CHILD_ID
};

static const FxNativeTextProfile z9_ui_text = {
    FX_PORT_GUI_CURRENT_PAGE, FX_PORT_GUI_FIND_ROW, FX_PORT_GUI_ROW_CHILD,
    0x403ec9b0u, 0x403ec9f0u, 0x4032be38u, 0x4031f4acu,
    FX_PORT_GUI_VALUE_CHILD_ID, FX_PORT_GUI_ROW_STRIDE, FX_PORT_GUI_VALUE_STRIDE,
    0x403ecbc4u, 0x4031e87cu, 0x4031e758u
};

static const FxNativeEvent z9_editor_events[] = {
    {0x295u, 0x405065e0u, 0x0u, 0u}, {0x296u, 0x405065e4u, 0x0u, 0u},
    {0x297u, 0x405065e8u, 0x0u, 0u}, {0x298u, 0x405065ecu, 0x0u, 0u},
    {0x2afu, 0x405065f8u, 0x0u, 0u}, {0x2b0u, 0x405065fcu, 0x0u, 0u},
    {0x2b1u, 0x405065fcu, 0x403b217cu, 0u}, {0x2b2u, 0x405065f8u, 0x403b217cu, 0u},
    {0x2c0u, 0x40506634u, 0x0u, 0u}, {0x2c3u, 0x40506638u, 0x0u, 0u},
    {0x314u, 0x40506640u, 0x0u, 0u}, {0x316u, 0x40506644u, 0x0u, 0u},
};

static const FxNativeUiEditorProfile z9_ui_editor = {
    (const FxNativePage *)(uintptr_t)UINT64_C(0xa0290c7f0), z9_editor_events,
    12u, 705u, 656u, 792u,
    0x4060ae34u, 0x4060cf30u, 0x4050bcccu, 0x403b2814u, FX_PORT_GUI_CURRENT_PAGE
};

static const FxNativeUiReaderProfile z9_ui_reader = {
    {FX_PORT_GUI_CURRENT_PAGE, FX_PORT_GUI_FIND_ROW, 0x4032be38u, FX_PORT_GUI_MARK_DIRTY,
     0x40326fb4u, 0x40324bf0u, FX_PORT_GUI_TITLE_CHILD_ID},
    0x4031e87cu, 0x4031e758u, 720u, 480u
};

static const FxNativeTitleProfile z9_ui_title = {
    FX_PORT_GUI_CURRENT_PAGE, FX_PORT_GUI_FIND_ROW, 0x4032be38u, FX_PORT_GUI_MARK_DIRTY,
    0x40326fb4u, 0x40324bf0u, FX_PORT_GUI_TITLE_CHILD_ID
};

static const FxNativeDialogStyle z9_ui_dialog = {
    (const FxNativeDescriptor *)(uintptr_t)UINT64_C(0xa028be460),
    (const FxNativeRow *)(uintptr_t)UINT64_C(0x42e9b81c), 340u, 2u
};

FX_PORT_DEFINE_PTP_IDENTITY(z9_ptp_identity, Z9_PTP_CAPS,
                            fx_z9_debug_application, fx_z9_debug_module, fx_z9_debug_build);

const FxNativePtpProfile fx_native_ptp_profile = {
    fx_port_menu_ptp, fx_port_menu_ptp_active,
    FX_PORT_FN(UINT64_C(0x407e337c), uint8_t *(*)(void)),
    FX_PORT_FN(UINT64_C(0x407e33b8), uint32_t (*)(void)),
    FX_PORT_FN(UINT64_C(0x407e3460), const uint8_t *(*)(void)),
    FX_PORT_FN(UINT64_C(0x407e346c), void (*)(const uint8_t *, uint32_t, uint32_t, const void *, uint32_t)),
    FX_PORT_FN(UINT64_C(0x407e375c), uint32_t (*)(const uint8_t *, const uint8_t *, uint32_t, uint32_t)),
    fx_z9_ptp_original_lookup, fx_z9_ptp_original_session, fx_z9_ptp_original_operations,
    fx_port_ptp_disconnect,
    (const volatile uint32_t *)(uintptr_t)UINT64_C(0xa04a756c4),
    (const uint8_t *)(uintptr_t)UINT64_C(0xa04a75f48), 0x200u
};

const FxNativeLinuxProfile fx_native_linux_profile = {
    fx_port_menu_linux, fx_port_menu_ptp,
    FX_PORT_FN(UINT64_C(0xa02eb10c4), const volatile uint8_t *),
    FX_PORT_FN(UINT64_C(0xa02eb2878), const volatile uint64_t *),
    FX_PORT_FN(UINT64_C(0xa02eb2880), const volatile uint32_t *),
    FX_PORT_FN(UINT64_C(0xa02eb2538), _Atomic uintptr_t *),
    FX_PORT_FN(UINT64_C(0xa02eb0010), const volatile uintptr_t *),
    UINT64_C(0xa0f000000), UINT64_C(0xa0f801000), 0x7ff000u, "FXL3",
    FX_PORT_FN(UINT64_C(0x40c9ec0c), uint32_t (*)(uint32_t, const uint8_t *)),
    FX_PORT_FN(UINT64_C(0x40c9f834), uint8_t *(*)(uint32_t)),
    FX_PORT_FN(UINT64_C(0x40c9f9e4), void (*)(void *)),
    FX_PORT_FN(UINT64_C(0x40c9fb3c), int32_t (*)(const void *)),
    FX_PORT_FN(FX_PORT_USB_HELPER_0, int32_t (*)(void *)),
    FX_PORT_FN(FX_PORT_USB_HELPER_1, int32_t (*)(void *)),
    FX_PORT_FN(FX_PORT_USB_HELPER_2, int32_t (*)(uintptr_t, const void *, uint32_t)),
    FX_PORT_FN(FX_PORT_USB_HELPER_3, int32_t (*)(uintptr_t)),
    4u, 1u
};

static const FxPortHal z9_hal = {
    .menu = {
        .state_magic = UINT32_C(0x465a394d),
        .startup_meta_magic = UINT32_C(0x46585339),
        .ptp_meta_magic = UINT32_C(0x46585039),
        .nav_terminal = 0x3cau,
        .nav_back_event = 0x297u,
        .nav_select_events = {0x298u, 0x29du, 0x2b1u, 0x2c0u},
        .nav_compact_prefix = 0u,
        .nav_compact_terminal_index = 0u,
        .page_close_cb = UINT64_C(0x403b2748),
        .entry_link_action = 0u,
        .setup_row_id_fenestra = 0x7ff0u,
        .setup_row_id_wonder = 0x7ff1u,
    },
    .ui = {
        .current_page = z9_current_page,
        .layout = &z9_ui_layout,
        .visibility = &z9_ui_visibility,
        .text = &z9_ui_text,
        .editor = &z9_ui_editor,
        .reader = &z9_ui_reader,
        .title = &z9_ui_title,
        .dialog = &z9_ui_dialog,
        .menu_draw = {0x403f196cu, 0x403266ecu, 0x403ebfb8u, 0x403efcecu, 0x40c7cb34u,
                      FX_PORT_GUI_FIND_ROW, FX_PORT_GUI_TITLE_CHILD_ID, 0u},
    },
    .comm = {
        .ptp_capabilities = Z9_PTP_CAPS,
        .ptp_identity = &z9_ptp_identity,
        .system_original = fx_z9_system_original,
        .navigate_original = fx_z9_navigate_original,
        .ptp_original_lookup = fx_z9_ptp_original_lookup,
        .ptp_original_session = fx_z9_ptp_original_session,
        .ptp_original_operations = fx_z9_ptp_original_operations,
    },
    .features = 0,
};

const FxPortHal *fx_port_hal(void) { return &z9_hal; }

/* Target-prefixed entry/metadata adapters preserving existing hook & tool tables. */
FxNativePage *fx_z9_menu_page(uint32_t g, uint32_t id) { return fx_port_menu_page(g, id); }
void fx_z9_menu_text(int32_t l, int32_t id, const uint16_t **t, uint32_t *b) { fx_port_menu_text(l, id, t, b); }
uint64_t fx_z9_menu_navigate(uint32_t p) { return fx_port_menu_navigate(p); }
uint64_t fx_z9_system_dispatch(void *m, uint32_t s) { return fx_port_system_dispatch(m, s); }
void fx_z9_font_enter(const void *r) { fx_port_font_enter(r); }
uint32_t fx_z9_font_line_metrics(uintptr_t e, uintptr_t l, int32_t d[2]) { return fx_port_font_line_metrics(e, l, d); }
void fx_z9_font_leave(void) { fx_port_font_leave(); }
void fx_z9_ptp_init(FxPtp *p) { fx_port_ptp_init(p); }
const FxNativePtpDescriptor *fx_z9_ptp_lookup(uint32_t o) { return fx_port_ptp_lookup(o); }
void fx_z9_ptp_session(uint32_t s) { fx_port_ptp_session(s); }
uint32_t fx_z9_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { return fx_port_ptp_operations(o, c, ops); }
void fx_z9_ptp_poll(void) { fx_port_ptp_poll(); }
FxPtp *fx_z9_menu_ptp(void) { return fx_port_menu_ptp(); }
FxRtos *fx_z9_menu_rtos(void) { return fx_port_menu_rtos(); }
FxLinuxBridge *fx_z9_menu_linux(void) { return fx_port_menu_linux(); }
int fx_z9_menu_ptp_active(void) { return fx_port_menu_ptp_active(); }
#ifdef FX_CARD_PORT_INPUTS
FxResult fx_z9_card_port_attach(void) { return fx_port_card_port_attach(); }
#endif

FX_PORT_DEFINE_METADATA(z9, UINT32_C(0x465a394d), UINT32_C(0x46585339), UINT32_C(0x46585039));
