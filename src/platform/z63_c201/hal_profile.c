/* Thin Nikon Z6III C2.01 HAL profile and target symbol adapters.
 * All runtime logic lives in src/platform/common/port_*.c. */
#include "port_state.h"
#include "z63_debug_identity.h"

#define Z63_PTP_CAPS ((1u << (FX_PTP_STATUS - 1u)) | (1u << (FX_PTP_ECHO - 1u)) | \
                      (1u << (FX_PTP_IDENTITY - 1u)) | (1u << (FX_PTP_RTOS_MONITOR - 1u)) | \
                      (1u << (FX_PTP_LINUX_BRIDGE - 1u)))

extern void *fx_z63_current_page(void);
extern uint64_t fx_z63_system_original(void *, uint32_t);
extern uint64_t fx_z63_navigate_original(uint32_t);
extern const FxNativePtpDescriptor *fx_z63_ptp_original_lookup(uint32_t);
extern void fx_z63_ptp_original_session(uint32_t);
extern uint32_t fx_z63_ptp_original_operations(uint8_t *, uint32_t, const uint8_t *);

static const FxNativeLayoutProfile z63_ui_layout = {
    (uintptr_t)fx_z63_current_page,
    (uintptr_t)FX_PORT_FN(0x403c0d9c, uint32_t (*)(void *, uint32_t)),
    (uintptr_t)FX_PORT_FN(0x403c0eac, void (*)(void *, uint32_t, uint32_t)),
    (uintptr_t)FX_PORT_FN(0x403c0ffc, void (*)(void *, uint32_t, uint32_t)),
    (uintptr_t)FX_PORT_FN(0x403c0e14, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(0x403bf82c, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(0x403bfaf0, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(0x403c1290, void (*)(void *)),
    (uintptr_t)FX_PORT_FN(0x403bfd54, void (*)(void *))
};

static const FxNativeVisibilityProfile z63_ui_visibility = {
    (uintptr_t)fx_z63_current_page,
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_FIND_ROW, void *(*)(uint32_t, void *)),
    (uintptr_t)FX_PORT_FN(0x404054c8, void (*)(void *, uint32_t)),
    UINT64_C(0x4032b3dc),
    (uintptr_t)FX_PORT_FN(FX_PORT_GUI_ROW_CHILD, void *(*)(void *, uint32_t)),
    FX_PORT_GUI_ROW_STRIDE, FX_PORT_GUI_ARROW_CHILD_ID, FX_PORT_GUI_VALUE_CHILD_ID
};

static const FxNativeTextProfile z63_ui_text = {
    (uintptr_t)fx_z63_current_page, FX_PORT_GUI_FIND_ROW, FX_PORT_GUI_ROW_CHILD,
    0x404054a8u, 0x404054e8u, 0x40337910u, 0x4032b3dcu,
    FX_PORT_GUI_VALUE_CHILD_ID, FX_PORT_GUI_ROW_STRIDE, FX_PORT_GUI_VALUE_STRIDE,
    0x404056b0u, 0x4032a814u, 0x4032a6fcu
};

static const FxNativeEvent z63_editor_events[] = {
    {0x2b0u, 0x4052f0a8u, 0x0u, 0u}, {0x2b1u, 0x4052f0acu, 0x0u, 0u},
    {0x2b2u, 0x4052f0b0u, 0x0u, 0u}, {0x2b3u, 0x4052f0b4u, 0x0u, 0u},
    {0x2cau, 0x4052f0c0u, 0x0u, 0u}, {0x2cbu, 0x4052f0c4u, 0x0u, 0u},
    {0x2ccu, 0x4052f0c4u, 0x403c2d14u, 0u}, {0x2cdu, 0x4052f0c0u, 0x403c2d14u, 0u},
    {0x2dbu, 0x4052f0fcu, 0x0u, 0u}, {0x2deu, 0x4052f100u, 0x0u, 0u},
    {0x334u, 0x4052f108u, 0x0u, 0u}, {0x336u, 0x4052f10cu, 0x0u, 0u},
};

static const FxNativeUiEditorProfile z63_ui_editor = {
    (const FxNativePage *)(uintptr_t)UINT64_C(0xa029140d0), z63_editor_events,
    12u, 0x2dcu, 0x2abu, 0x338u,
    0x4063cc9cu, 0x4063f0b8u, 0x40534e74u, 0x403c3384u, (uintptr_t)fx_z63_current_page
};

static const FxNativeUiReaderProfile z63_ui_reader = {
    {(uintptr_t)fx_z63_current_page, FX_PORT_GUI_FIND_ROW, 0x40337910u, FX_PORT_GUI_MARK_DIRTY,
     0x40332accu, 0x4033082cu, FX_PORT_GUI_TITLE_CHILD_ID},
    0x4032a814u, 0x4032a6fcu, 720u, 480u
};

static const FxNativeTitleProfile z63_ui_title = {
    (uintptr_t)fx_z63_current_page, FX_PORT_GUI_FIND_ROW, 0x40337910u, FX_PORT_GUI_MARK_DIRTY,
    0x40332accu, 0x4033082cu, FX_PORT_GUI_TITLE_CHILD_ID
};

static const FxNativeDialogStyle z63_ui_dialog = {
    (const FxNativeDescriptor *)(uintptr_t)UINT64_C(0xa028c17c0),
    (const FxNativeRow *)(uintptr_t)UINT64_C(0x43b35004), 340u, 2u
};

FX_PORT_DEFINE_PTP_IDENTITY(z63_ptp_identity, Z63_PTP_CAPS,
                            fx_z63_debug_application, fx_z63_debug_module, fx_z63_debug_build);

const FxNativePtpProfile fx_native_ptp_profile = {
    fx_port_menu_ptp, fx_port_menu_ptp_active,
    FX_PORT_FN(UINT64_C(0x40831300), uint8_t *(*)(void)),
    FX_PORT_FN(UINT64_C(0x4083133c), uint32_t (*)(void)),
    FX_PORT_FN(UINT64_C(0x408313e4), const uint8_t *(*)(void)),
    FX_PORT_FN(UINT64_C(0x408313f0), void (*)(const uint8_t *, uint32_t, uint32_t, const void *, uint32_t)),
    FX_PORT_FN(UINT64_C(0x408316c0), uint32_t (*)(const uint8_t *, const uint8_t *, uint32_t, uint32_t)),
    fx_z63_ptp_original_lookup, fx_z63_ptp_original_session, fx_z63_ptp_original_operations,
    fx_port_ptp_disconnect,
    (const volatile uint32_t *)(uintptr_t)UINT64_C(0xa04afda4c),
    (const uint8_t *)(uintptr_t)UINT64_C(0xa04afe2f0), 0x200u
};

const FxNativeLinuxProfile fx_native_linux_profile = {
    fx_port_menu_linux, fx_port_menu_ptp,
    FX_PORT_FN(UINT64_C(0xa02fc7b90), const volatile uint8_t *),
    FX_PORT_FN(UINT64_C(0xa02fc7b98), const volatile uint64_t *),
    FX_PORT_FN(UINT64_C(0xa02fc7ba0), const volatile uint32_t *),
    FX_PORT_FN(UINT64_C(0xa02fc7530), _Atomic uintptr_t *),
    FX_PORT_FN(UINT64_C(0xa02fc5230), const volatile uintptr_t *),
    UINT64_C(0xa14c00000), UINT64_C(0xa15bff000), 0xfff000u, "FXL3",
    FX_PORT_FN(UINT64_C(0x40c9ead8), uint32_t (*)(uint32_t, const uint8_t *)),
    FX_PORT_FN(UINT64_C(0x40c9f4d4), uint8_t *(*)(uint32_t)),
    FX_PORT_FN(UINT64_C(0x40c9f6a4), void (*)(void *)),
    FX_PORT_FN(UINT64_C(0x40c9f864), int32_t (*)(const void *)),
    FX_PORT_FN(UINT64_C(0x41635980), int32_t (*)(void *)),
    FX_PORT_FN(UINT64_C(0x41635a38), int32_t (*)(void *)),
    FX_PORT_FN(UINT64_C(0x41635438), int32_t (*)(uintptr_t, const void *, uint32_t)),
    FX_PORT_FN(UINT64_C(0x41634a40), int32_t (*)(uintptr_t)),
    4u, 0u
};

static const FxPortHal z63_hal = {
    .menu = {
        .state_magic = UINT32_C(0x465a364d),
        .startup_meta_magic = UINT32_C(0x46585336),
        .ptp_meta_magic = UINT32_C(0x46585036),
        .nav_terminal = 0x3f2u,
        .nav_back_event = 0x2b2u,
        .nav_select_events = {0x2b3u, 0x2b8u, 0x2ccu, 0x2dbu},
        .nav_compact_prefix = 14u,
        .nav_compact_terminal_index = 55u,
        .page_close_cb = UINT64_C(0x403c32c8),
        .entry_link_action = 0u,
        .setup_row_id_fenestra = 0x7ff0u,
        .setup_row_id_wonder = 0x7ff1u,
    },
    .ui = {
        .current_page = fx_z63_current_page,
        .layout = &z63_ui_layout,
        .visibility = &z63_ui_visibility,
        .text = &z63_ui_text,
        .editor = &z63_ui_editor,
        .reader = &z63_ui_reader,
        .title = &z63_ui_title,
        .dialog = &z63_ui_dialog,
        .menu_draw = {0x4040a4b0u, 0x40332240u, 0x40404a08u, 0x404087acu, 0x40c79d80u,
                      FX_PORT_GUI_FIND_ROW, FX_PORT_GUI_TITLE_CHILD_ID, 0u},
    },
    .comm = {
        .ptp_capabilities = Z63_PTP_CAPS,
        .ptp_identity = &z63_ptp_identity,
        .system_original = fx_z63_system_original,
        .navigate_original = fx_z63_navigate_original,
        .ptp_original_lookup = fx_z63_ptp_original_lookup,
        .ptp_original_session = fx_z63_ptp_original_session,
        .ptp_original_operations = fx_z63_ptp_original_operations,
    },
    .features = 0,
};

const FxPortHal *fx_port_hal(void) { return &z63_hal; }

/* Target-prefixed entry/metadata adapters preserving existing hook & tool tables. */
FxNativePage *fx_z63_menu_page(uint32_t g, uint32_t id) { return fx_port_menu_page(g, id); }
void fx_z63_menu_text(int32_t l, int32_t id, const uint16_t **t, uint32_t *b) { fx_port_menu_text(l, id, t, b); }
uint64_t fx_z63_menu_navigate(uint32_t p) { return fx_port_menu_navigate(p); }
uint64_t fx_z63_system_dispatch(void *m, uint32_t s) { return fx_port_system_dispatch(m, s); }
void fx_z63_font_enter(const void *r) { fx_port_font_enter(r); }
uint32_t fx_z63_font_line_metrics(uintptr_t e, uintptr_t l, int32_t d[2]) { return fx_port_font_line_metrics(e, l, d); }
void fx_z63_font_leave(void) { fx_port_font_leave(); }
void fx_z63_ptp_init(FxPtp *p) { fx_port_ptp_init(p); }
const FxNativePtpDescriptor *fx_z63_ptp_lookup(uint32_t o) { return fx_port_ptp_lookup(o); }
void fx_z63_ptp_session(uint32_t s) { fx_port_ptp_session(s); }
uint32_t fx_z63_ptp_operations(uint8_t *o, uint32_t c, const uint8_t *ops) { return fx_port_ptp_operations(o, c, ops); }
void fx_z63_ptp_poll(void) { fx_port_ptp_poll(); }
FxPtp *fx_z63_menu_ptp(void) { return fx_port_menu_ptp(); }
FxRtos *fx_z63_menu_rtos(void) { return fx_port_menu_rtos(); }
FxLinuxBridge *fx_z63_menu_linux(void) { return fx_port_menu_linux(); }
int fx_z63_menu_ptp_active(void) { return fx_port_menu_ptp_active(); }
#ifdef FX_CARD_PORT_INPUTS
FxResult fx_z63_card_port_attach(void) { return fx_port_card_port_attach(); }
#endif

FX_PORT_DEFINE_METADATA(z63, UINT32_C(0x465a364d), UINT32_C(0x46585336), UINT32_C(0x46585036));
