"""Single source of truth for Fenestra Core C/assembly source lists and optimization tiers (A1 / FxCorePort v4)."""
from __future__ import annotations

# Shared EXPEED-7 Port runtime shell translation units — compiled ONCE into Core (BOOT.BIN).
# Thin per-firmware Ports (P_<TAG6>.BIN) contain ONLY pure-data profiles, displaced ROM
# trampolines, and assembly route gates (PORT_COMMON_SOURCES == ()).
_CORE_PORT_RUNTIME_SOURCES = (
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
    'src/platform/common/port_worker_pool.c',
    'src/platform/common/port_state.c',
    'src/platform/common/port_ptp_shell.c',
    'src/platform/common/port_observation.c',
    'src/platform/common/port_loader.c',
    'src/platform/common/port_lifecycle_tier.c',
    'src/platform/common/port_lifecycle.c',
    'src/platform/common/port_about_ui.c',
    'src/platform/common/port_module_ui.c',
    'src/platform/common/port_menu_ui.c',
)

# Card-boot-only Core modules (compiled into universal BOOT.BIN, excluded from standalone NOR monoliths).
CORE_CARD_ONLY_SOURCES = (
    'src/nvm_virtual.c',
    'src/nvm_virtual_codec.c',
    'src/overlay.c',
    'src/overlay_bulk.c',
    'src/overlay_file.c',
    'src/overlay_service.c',
    'src/card_port_install.c',
    'src/card_port_xip.c',
    'src/card_safe_format.c',
    'src/platform/common/port_safe_format_glue.c',
    'src/nvm_guard.c',
    'src/platform/common/port_nvm_guard_glue.c',
)

# Canonical universal PIE Core sources (BOOT.BIN).
# Dead unbacked src/audio.c and capture-specific codecs (capture_profile.c,
# records.c, video_configuration.c) are excluded from framework runtime
# (kept in repo/SDK as standalone module utilities only).
# Frozen Card Loader src/card_boot_native.c is NEVER compiled into BOOT.BIN or P_<TAG6>.BIN.
CORE_SHARED_SOURCES = (
    *tuple('src/' + name for name in '''
        accounting.c binding_store.c capacity.c card.c card_port_install.c card_port_xip.c card_safe_format.c
        core_runtime.c exec.c extensions.c extensions_native.c extensions_providers.c
        extensions_streams.c file_card.c hook_vm.c hooks.c loader.c machine.c memory.c module.c
        module_bus.c module_index_cache.c module_load_buffer.c module_manager.c native_apps.c native_call.c
        native_call_a64.S native_display.c native_display_restore.c native_display_vg.c
        native_editor.c native_font.c native_hook_pages.c native_linux.c native_menu.c
        mmu_geometry.c native_mmu_engine.c native_modules.c native_ptp.c native_resources.c
        native_res_files.c native_res_mapping.c native_res_events.c native_rtos.c
        native_rtos_monitor.c native_scene.c native_tasks.c native_text.c native_title.c
        native_ui.c native_ui_build.c native_ui_callbacks.c native_ui_dispatch.c
        native_ui_editor.c native_ui_pager.c native_ui_reader.c native_ui_routes.c
        native_ui_values.c native_vg_call.S native_visibility.c nvm_guard.c nvm_virtual.c
        nvm_virtual_codec.c observation.c overlay.c overlay_bulk.c overlay_file.c
        overlay_ranges.c overlay_service.c nor.c native_nor.c nor_redirect.c
        nor_redirect_spans.c nor_redirect_dma.c nor_redirect_shadow.c nor_redirect_file.c
        native_nor_redirect.c nor_cpu.c native_nor_cpu.c platform.c platform_bindings.c
        platform_native.c platform_ui_events.c platform_ui_snapshot.c platform_ui_store.c ptp.c
        ptp_device_info.c resident.c resident_native.c runtime.c scene.c services.c sha256.c
        slot_pool.c startup.c startup_files.c startup_service.c stream.c tasks.c text_fit.c
        text_page.c text_regions.c transfers.c ui_dispatch.c ui_document.c worker_wait.c
    '''.split()),
    *_CORE_PORT_RUNTIME_SOURCES,
    'src/platform/common/port_safe_format_glue.c',
    'src/platform/common/port_nvm_guard_glue.c',
)

# Core modules shared unconditionally across universal Core and legacy standalone embedded builds.
CORE_COMMON_SOURCES = tuple(
    src for src in CORE_SHARED_SOURCES
    if src not in CORE_CARD_ONLY_SOURCES
)

# Embedded Core translation units shared across standalone NOR camera builders (Z9, Z6III, ZR).
EMBEDDED_CORE_SOURCES = CORE_COMMON_SOURCES

# FxCorePort v4 invariant: ZERO shared C/asm runtime files compiled into per-firmware Ports.
PORT_COMMON_SOURCES: tuple[str, ...] = ()

# Performance-critical Core sources compiled at -O2 -fno-unroll-loops instead of -Oz.
HOT_CORE_SOURCES = frozenset({
    'src/memory.c',
    'src/sha256.c',
    'src/native_nor_redirect.c',
    'src/scene.c',
})
