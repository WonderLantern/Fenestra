#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R486/obj
rm -f R486/obj/*.gcda R486/*.gcda R486/run.log
CFLAGS='-std=gnu11 -D_POSIX_C_SOURCE=200809L -O2 -g --coverage -ffunction-sections -fdata-sections -IR486/tests -Isource/include -Isource/src'
sources='accounting audio binding_store capacity capture_profile card card_payload card_safe_format core_port core_runtime debug exec extensions extensions_native extensions_providers extensions_streams file_card frame_broker hook_vm hooks hud loader machine memory mmu_geometry module module_bus module_load_buffer module_manager native_apps native_call native_display native_display_restore native_display_vg native_editor native_font native_linux native_menu native_mmu_engine native_modules native_nor native_nor_cpu native_nor_redirect native_ptp native_res_events native_res_files native_res_mapping native_resources native_rtos native_scene native_tasks native_text native_title native_ui native_ui_build native_ui_callbacks native_ui_editor native_ui_pager native_ui_reader native_ui_routes native_ui_values native_visibility nor nor_cpu nor_redirect nor_redirect_dma nor_redirect_file nor_redirect_shadow nor_redirect_spans nvm_guard nvm_virtual nvm_virtual_codec observation overlay overlay_bulk overlay_file overlay_ranges overlay_service platform platform_bindings platform_ui_events platform_ui_snapshot platform_ui_store ptp ptp_device_info records resident resident_native runtime scene services settings sha256 slot_pool startup startup_files startup_service stream tasks text text_fit text_page text_regions transfers ui_dispatch ui_document video_configuration worker_wait'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R486/obj/$src.o; done
gcc $CFLAGS R486/tests/test.c R486/obj/*.o -Wl,--gc-sections -pthread -lm -o R486/test_bin
R486/test_bin 0 | tee -a R486/run.log
R486/test_bin 1 | tee -a R486/run.log
R486/test_bin 2 | tee -a R486/run.log
for src in $sources; do gcov -j -o R486/obj source/src/$src.c >/dev/null 2>&1 || true; done
for gz in *.gcov.json.gz; do [ -f "$gz" ] && mv "$gz" R486/ || true; done
