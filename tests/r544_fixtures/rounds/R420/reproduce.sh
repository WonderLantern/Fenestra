#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R420/obj
rm -f R420/obj/*.gcda R420/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R420/obj/$src.o; done
gcc $CFLAGS R420/tests/reader_layout_retry.c R420/obj/*.o -Wl,--gc-sections -o R420/reader_layout_retry
R420/reader_layout_retry > R420/run.log
cat R420/run.log
for src in $sources; do gcov -j -o R420/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R420/; done
