/* Pure-data Nikon Z9 C5.32/C5.33 HAL & FxPortServicesV4 descriptor.
 * All shared runtime logic (menu, lifecycle, PTP, observation, installer,
 * safe-format, NVM guard) lives once in Core (BOOT.BIN). */
#include "platform_port_profile.h"
#include "port_state.h"
#include "z9_debug_identity.h"
#ifdef FX_CARD_PORT_INPUTS
#include "platform_bindings.h"
extern const FxPortInstallSpec fx_card_port_install_spec;
extern const FxPortSafeFormatSpec fx_card_port_safe_format_spec;
extern const FxPortNvmSpec fx_card_port_nvm_spec;
extern const FxNorCpuNativeProfile fx_card_nor_cpu_profile;
#endif

FX_PORT_DECLARE_TRAMPOLINES(z9);

FX_PORT_DEFINE_UI_LAYOUT(z9_ui_layout, FX_PORT_GUI_CURRENT_PAGE,
                         0x403b037c, 0x403b0490, 0x403b05d0, 0x403b03f8,
                         0x403aed7c, 0x403af040, 0x403b0874, 0x403af294);

static const FxNativeVisibilityProfile z9_ui_visibility = {
    FX_PORT_GUI_CURRENT_PAGE, FX_PORT_GUI_FIND_ROW, 0x403ec9d0u, UINT64_C(0x4031f4ac),
    FX_PORT_GUI_ROW_CHILD, FX_PORT_GUI_ROW_STRIDE, FX_PORT_GUI_ARROW_CHILD_ID, FX_PORT_GUI_VALUE_CHILD_ID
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

FX_PORT_DEFINE_PTP_IDENTITY(z9_ptp_identity, FX_PTP_CAPABILITIES,
                            fx_z9_debug_application, fx_z9_debug_module, fx_z9_debug_build);

FX_PORT_DEFINE_PTP_PROFILE(z9, UINT64_C(0x407e337c), UINT64_C(0x407e33b8), UINT64_C(0x407e3460),
                           UINT64_C(0x407e346c), UINT64_C(0x407e375c),
                           UINT64_C(0xa04a756c4), UINT64_C(0xa04a75f48), 0x200u);

FX_PORT_DEFINE_LINUX_PROFILE(UINT64_C(0xa02eb10c4), UINT64_C(0xa02eb2878), UINT64_C(0xa02eb2880),
                             UINT64_C(0xa02eb2538), UINT64_C(0xa02eb0010),
                             UINT64_C(0xa0f000000), UINT64_C(0xa0f801000), 0x7ff000u, "FXL3",
                             UINT64_C(0x40c9ec0c), UINT64_C(0x40c9f834), UINT64_C(0x40c9f9e4),
                             UINT64_C(0x40c9fb3c),
                             FX_PORT_USB_HELPER_0, FX_PORT_USB_HELPER_1,
                             FX_PORT_USB_HELPER_2, FX_PORT_USB_HELPER_3, 4u, 1u);

static const FxPortHal z9_hal = {
    .menu = {
        .state_magic = UINT32_C(0x465a394d), .startup_meta_magic = UINT32_C(0x46585339),
        .ptp_meta_magic = UINT32_C(0x46585039), .nav_terminal = 0x3cau, .nav_back_event = 0x297u,
        .nav_select_events = {0x298u, 0x29du, 0x2b1u, 0x2c0u},
        .nav_compact_prefix = 0u, .nav_compact_terminal_index = 0u,
        .page_close_cb = UINT64_C(0x403b2748), .entry_link_action = 0u,
        .setup_row_id_fenestra = 0x7ff0u, .setup_row_id_wonder = 0x7ff1u, .reserved0 = 0u,
    },
    .ui = {
        .current_page = FX_PORT_FN(FX_PORT_GUI_CURRENT_PAGE, void *(*)(void)),
        .layout = &z9_ui_layout, .visibility = &z9_ui_visibility,
        .text = &z9_ui_text, .editor = &z9_ui_editor, .reader = &z9_ui_reader,
        .title = &z9_ui_title, .dialog = &z9_ui_dialog,
        .menu_draw = {0x403f196cu, 0x403266ecu, 0x403ebfb8u, 0x403efcecu, 0x40c7cb34u,
                      FX_PORT_GUI_FIND_ROW, FX_PORT_GUI_TITLE_CHILD_ID, 0u},
    },
    .comm = FX_PORT_COMM_BUNDLE(z9, FX_PTP_CAPABILITIES, &z9_ptp_identity),
};

FX_PORT_DEFINE_BOARD_PROFILE(z9_board, FX_ABOUT_FENESTRA_AUTHOR, "Copyright (c) 2026 Xizhe Wang", 0);
FX_PORT_DEFINE_FONT_PROFILE(z9_font);

const FxPortServicesV4 fx_port_services = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = (uint32_t)sizeof(FxPortServicesV4),
    .callbacks = {0},
    .hal = &z9_hal,
    .board = &z9_board,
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
    .observation = 0,
    .display_ui = {
        .display = &fx_native_display_profile,
        .ui_dispatch = &fx_native_ui_dispatch_profile,
        .font = &z9_font,
    },
    .comm = {
        .ptp = &fx_native_ptp_profile,
        .linux_ipc = &fx_native_linux_profile,
        .rtos = &fx_native_rtos_profile,
        .startup_files = 0,
    },
};

FX_PORT_DEFINE_TARGET_EXPORTS(z9)

FX_PORT_DEFINE_METADATA(z9, UINT32_C(0x465a394d), UINT32_C(0x46585339), UINT32_C(0x46585039));
