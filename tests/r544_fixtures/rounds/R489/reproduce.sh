#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R489/obj
rm -f R489/obj/*.gcda R489/*.gcda R489/run.log
CFLAGS='-std=gnu11 -D_POSIX_C_SOURCE=200809L -O2 -g --coverage -ffunction-sections -fdata-sections -IR489/tests -Isource/include -Isource/src'
sources='accounting binding_store capacity extensions memory module_bus native_call native_editor native_menu native_title native_ui native_ui_editor native_ui_pager native_ui_reader native_ui_routes platform services sha256 slot_pool stream text_page text_regions ui_dispatch ui_document core_runtime'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R489/obj/$src.o; done
gcc $CFLAGS R489/tests/test.c R489/obj/*.o -Wl,--gc-sections -pthread -lm -o R489/test_bin
R489/test_bin 0 | tee -a R489/run.log
R489/test_bin 1 | tee -a R489/run.log
R489/test_bin 2 | tee -a R489/run.log
for src in $sources; do gcov -j -o R489/obj source/src/$src.c >/dev/null 2>&1 || true; done
for gz in *.gcov.json.gz; do [ -f "$gz" ] && mv "$gz" R489/ || true; done
