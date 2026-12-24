"""Single source of truth for Fenestra Core C/assembly source lists and optimization tiers (A1)."""
from __future__ import annotations

# Canonical universal PIE Core sources (BOOT.BIN).
# Dead unbacked src/audio.c is excluded from Core SHARED (SL-22; kept in repo/SDK for modules).
CORE_SHARED_SOURCES = tuple('src/' + name for name in '''
    accounting.c binding_store.c capacity.c capture_profile.c card.c core_runtime.c exec.c
    extensions.c extensions_native.c extensions_providers.c extensions_streams.c file_card.c hook_vm.c hooks.c loader.c machine.c memory.c module.c module_bus.c
    module_load_buffer.c module_manager.c native_apps.c native_call.c
    native_call_a64.S native_display.c native_display_restore.c native_display_vg.c native_editor.c native_font.c
    native_hook_pages.c native_linux.c native_menu.c mmu_geometry.c native_mmu_engine.c native_modules.c
    native_ptp.c native_resources.c native_res_files.c native_res_mapping.c native_res_events.c native_rtos.c native_rtos_monitor.c native_scene.c
    native_tasks.c native_text.c native_title.c native_ui.c native_ui_build.c native_ui_callbacks.c
    native_ui_dispatch.c native_ui_editor.c native_ui_pager.c native_ui_reader.c
    native_ui_routes.c native_ui_values.c native_vg_call.S native_visibility.c nvm_virtual.c nvm_virtual_codec.c observation.c overlay.c
    overlay_bulk.c overlay_file.c overlay_ranges.c overlay_service.c nor.c native_nor.c
    nor_redirect.c nor_redirect_spans.c nor_redirect_dma.c nor_redirect_shadow.c nor_redirect_file.c native_nor_redirect.c nor_cpu.c native_nor_cpu.c
    platform.c platform_bindings.c platform_ui_events.c platform_ui_snapshot.c platform_ui_store.c ptp.c
    ptp_device_info.c records.c resident.c resident_native.c runtime.c scene.c services.c sha256.c slot_pool.c
    startup.c startup_files.c startup_service.c stream.c tasks.c text_fit.c text_page.c text_regions.c
    transfers.c ui_dispatch.c ui_document.c video_configuration.c worker_wait.c
'''.split())

# Optional capture-configuration Core modules (always linked in universal Core & Z9/Z6III;
# conditionally linked when --native-capture is active in legacy ZR embedded builds).
CORE_CAPTURE_SOURCES = (
    'src/capture_profile.c',
    'src/records.c',
    'src/video_configuration.c',
)

# Card-boot-only Core modules (not linked into standalone NOR embedded builds).
CORE_CARD_ONLY_SOURCES = (
    'src/nvm_virtual.c',
    'src/nvm_virtual_codec.c',
    'src/overlay.c',
    'src/overlay_bulk.c',
    'src/overlay_file.c',
    'src/overlay_service.c',
)

# Core modules shared unconditionally across universal Core and all 3 embedded camera builders.
CORE_COMMON_SOURCES = tuple(
    src for src in CORE_SHARED_SOURCES
    if src not in CORE_CAPTURE_SOURCES and src not in CORE_CARD_ONLY_SOURCES
)

# Embedded Core translation units shared across all 3 camera builders (Z9, Z6III, ZR).
EMBEDDED_CORE_SOURCES = (
    *CORE_COMMON_SOURCES,
    *CORE_CAPTURE_SOURCES,
    'src/platform_native.c',
)

# Shared EXPEED-7 Port runtime shell translation units (Z9, Z6III, ZR).
PORT_COMMON_SOURCES = (
    'src/platform/common/private_call.S',
    'src/platform/common/user_call.S',
    'src/platform/common/port_address_space.c',
    'src/platform/common/port_exec_context.c',
    'src/platform/common/port_task.c',
    'src/platform/common/port_card.c',
    'src/platform/common/port_module_stage.c',
    'src/platform/common/port_services.c',
    'src/platform/common/port_module_session.c',
    'src/platform/common/port_module_worker.c',
    'src/platform/common/port_state.c',
    'src/platform/common/port_ptp_shell.c',
    'src/platform/common/port_loader.c',
    'src/platform/common/port_lifecycle.c',
    'src/platform/common/port_about_ui.c',
    'src/platform/common/port_module_ui.c',
    'src/platform/common/port_menu_ui.c',
)

# Performance-critical Core sources compiled at -O2 -fno-unroll-loops instead of -Oz.
HOT_CORE_SOURCES = frozenset({
    'src/memory.c',
    'src/sha256.c',
    'src/native_nor_redirect.c',
    'src/scene.c',
})
