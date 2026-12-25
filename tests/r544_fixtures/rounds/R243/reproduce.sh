#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch native_ui_callbacks'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R243/obj/$src.o; done
gcc $CFLAGS R243/tests/text.c R243/obj/*.o -Wl,--gc-sections -o R243/text
rm -f R243/obj/*.gcda R243/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R243/text @ > R243/seed_@.log'
cat R243/seed_*.log | tee R243/run.log
for src in $sources; do gcov -j -o R243/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R243/; done
python R243/merge_delta.py
