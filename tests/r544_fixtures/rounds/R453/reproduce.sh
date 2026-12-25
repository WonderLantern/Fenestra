#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R453/obj
rm -f R453/obj/*.gcda R453/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R453/obj/$src.o; done
gcc $CFLAGS R453/tests/reader_history_release.c R453/obj/*.o -Wl,--gc-sections -o R453/reader_history_release
R453/reader_history_release > R453/run.log
cat R453/run.log
for src in $sources; do gcov -j -o R453/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R453/; done
