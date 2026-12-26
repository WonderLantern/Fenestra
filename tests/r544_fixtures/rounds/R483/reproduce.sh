#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R483/obj
rm -f R483/obj/*.gcda R483/*.gcda R483/run.log
CFLAGS='-std=gnu11 -D_POSIX_C_SOURCE=200809L -O2 -g --coverage -ffunction-sections -fdata-sections -IR483/tests -Isource/include -Isource/src'
sources='accounting binding_store capacity extensions memory module_bus native_call native_editor native_menu native_title native_ui native_ui_editor native_ui_pager native_ui_reader native_ui_routes platform services sha256 slot_pool stream text_page text_regions ui_dispatch ui_document core_runtime'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R483/obj/$src.o; done
gcc $CFLAGS R483/tests/test.c R483/obj/*.o -Wl,--gc-sections -pthread -lm -o R483/test_bin
R483/test_bin 0 | tee -a R483/run.log
R483/test_bin 1 | tee -a R483/run.log
R483/test_bin 2 | tee -a R483/run.log
for src in $sources; do gcov -j -o R483/obj source/src/$src.c >/dev/null 2>&1 || true; done
for gz in *.gcov.json.gz; do [ -f "$gz" ] && mv "$gz" R483/ || true; done
