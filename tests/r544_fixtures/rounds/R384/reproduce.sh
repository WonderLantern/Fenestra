#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch native_ui_callbacks'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R384/obj/$src.o; done
gcc $CFLAGS R384/tests/native_text_resources.c R384/obj/*.o -Wl,--gc-sections -o R384/native_text_resources
rm -f R384/obj/*.gcda R384/*.gcda
R384/native_text_resources > R384/seed_1.log
cat R384/seed_*.log | tee R384/run.log
for src in $sources; do gcov -j -o R384/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R384/; done
