#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R199/obj/$src.o; done
gcc $CFLAGS R199/tests/unicode_ui.c R199/obj/*.o -Wl,--gc-sections -o R199/unicode_ui
rm -f R199/obj/*.gcda R199/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R199/unicode_ui @ > R199/seed_@.log'
cat R199/seed_*.log | tee R199/run.log
for src in $sources; do gcov -j -o R199/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R199/; done
python R199/merge_delta.py
