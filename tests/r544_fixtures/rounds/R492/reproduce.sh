#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R492/obj
rm -f R492/obj/*.gcda R492/*.gcda R492/run.log
CFLAGS='-std=gnu11 -D_POSIX_C_SOURCE=200809L -O2 -g --coverage -ffunction-sections -fdata-sections -IR492/tests -Isource/include -Isource/src'
sources='accounting binding_store capacity extensions memory module_bus native_call native_editor native_menu native_title native_ui native_ui_editor native_ui_pager native_ui_reader native_ui_routes platform services sha256 slot_pool stream text_page text_regions ui_dispatch ui_document core_runtime'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R492/obj/$src.o; done
gcc $CFLAGS R492/tests/test.c R492/obj/*.o -Wl,--gc-sections -pthread -lm -o R492/test_bin
R492/test_bin 0 | tee -a R492/run.log
R492/test_bin 1 | tee -a R492/run.log
R492/test_bin 2 | tee -a R492/run.log
for src in $sources; do gcov -j -o R492/obj source/src/$src.c >/dev/null 2>&1 || true; done
for gz in *.gcov.json.gz; do [ -f "$gz" ] && mv "$gz" R492/ || true; done
