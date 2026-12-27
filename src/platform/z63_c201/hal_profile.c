/* Pure-data Nikon Z6III C2.01 HAL & FxPortServicesV4 descriptor.
 * All shared runtime logic (menu, lifecycle, PTP, observation, installer,
 * safe-format, NVM guard) lives once in Core (BOOT.BIN). */
#include "platform_port_profile.h"
#include "port_state.h"
#include "z63_debug_identity.h"
#ifdef FX_CARD_PORT_INPUTS
#include "platform_bindings.h"
extern const FxPortInstallSpec fx_card_port_install_spec;
extern const FxPortSafeFormatSpec fx_card_port_safe_format_spec;
extern const FxPortNvmSpec fx_card_port_nvm_spec;
extern const FxNorCpuNativeProfile fx_card_nor_cpu_profile;
#endif

extern void *fx_z63_current_page(void);
FX_PORT_DECLARE_TRAMPOLINES(z63);

FX_PORT_DEFINE_UI_LAYOUT(z63_ui_layout, fx_z63_current_page,
                         0x403c0d9c, 0x403c0eac, 0x403c0ffc, 0x403c0e14,
                         0x403bf82c, 0x403bfaf0, 0x403c1290, 0x403bfd54);

static const FxNativeVisibilityProfile z63_ui_visibility = {
    (uintptr_t)fx_z63_current_page, FX_PORT_GUI_FIND_ROW, 0x404054c8u, UINT64_C(0x4032b3dc),
    FX_PORT_GUI_ROW_CHILD, FX_PORT_GUI_ROW_STRIDE, FX_PORT_GUI_ARROW_CHILD_ID, FX_PORT_GUI_VALUE_CHILD_ID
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

FX_PORT_DEFINE_PTP_IDENTITY(z63_ptp_identity, FX_PTP_CAPABILITIES,
                            fx_z63_debug_application, fx_z63_debug_module, fx_z63_debug_build);

FX_PORT_DEFINE_PTP_PROFILE(z63, UINT64_C(0x40831300), UINT64_C(0x4083133c), UINT64_C(0x408313e4),
                           UINT64_C(0x408313f0), UINT64_C(0x408316c0),
                           UINT64_C(0xa04afda4c), UINT64_C(0xa04afe2f0), 0x200u);

FX_PORT_DEFINE_LINUX_PROFILE(UINT64_C(0xa02fc7b90), UINT64_C(0xa02fc7b98), UINT64_C(0xa02fc7ba0),
                             UINT64_C(0xa02fc7530), UINT64_C(0xa02fc5230),
                             UINT64_C(0xa14c00000), UINT64_C(0xa15bff000), 0xfff000u, "FXL3",
                             UINT64_C(0x40c9ead8), UINT64_C(0x40c9f4d4), UINT64_C(0x40c9f6a4),
                             UINT64_C(0x40c9f864),
                             UINT64_C(0x41635980), UINT64_C(0x41635a38),
                             UINT64_C(0x41635438), UINT64_C(0x41634a40), 4u, 0u);

static const FxPortHal z63_hal = {
    .menu = {
        .state_magic = UINT32_C(0x465a364d), .startup_meta_magic = UINT32_C(0x46585336),
        .ptp_meta_magic = UINT32_C(0x46585036), .nav_terminal = 0x3f2u, .nav_back_event = 0x2b2u,
        .nav_select_events = {0x2b3u, 0x2b8u, 0x2ccu, 0x2dbu},
        .nav_compact_prefix = 14u, .nav_compact_terminal_index = 55u,
        .page_close_cb = UINT64_C(0x403c32c8), .entry_link_action = 0u,
        .setup_row_id_fenestra = 0x7ff0u, .setup_row_id_wonder = 0x7ff1u, .reserved0 = 0u,
    },
    .ui = {
        .current_page = fx_z63_current_page, .layout = &z63_ui_layout, .visibility = &z63_ui_visibility,
        .text = &z63_ui_text, .editor = &z63_ui_editor, .reader = &z63_ui_reader,
        .title = &z63_ui_title, .dialog = &z63_ui_dialog,
        .menu_draw = {0x4040a4b0u, 0x40332240u, 0x40404a08u, 0x404087acu, 0x40c79d80u,
                      FX_PORT_GUI_FIND_ROW, FX_PORT_GUI_TITLE_CHILD_ID, 0u},
    },
    .comm = FX_PORT_COMM_BUNDLE(z63, FX_PTP_CAPABILITIES, &z63_ptp_identity),
};

FX_PORT_DEFINE_BOARD_PROFILE(z63_board, FX_ABOUT_FENESTRA_AUTHOR, "Copyright (c) 2026 Xizhe Wang", 0);
FX_PORT_DEFINE_FONT_PROFILE(z63_font);

const FxPortServicesV4 fx_port_services = {
    .abi = FX_PORT_SERVICES_ABI,
    .bytes = (uint32_t)sizeof(FxPortServicesV4),
    .callbacks = {0},
    .hal = &z63_hal,
    .board = &z63_board,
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
        .font = &z63_font,
    },
    .comm = {
        .ptp = &fx_native_ptp_profile,
        .linux_ipc = &fx_native_linux_profile,
        .rtos = &fx_native_rtos_profile,
        .startup_files = 0,
    },
};

FX_PORT_DEFINE_TARGET_EXPORTS(z63)

FX_PORT_DEFINE_METADATA(z63, UINT32_C(0x465a364d), UINT32_C(0x46585336), UINT32_C(0x46585036));
