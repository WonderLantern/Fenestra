#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R259/obj/$src.o; done
gcc $CFLAGS R259/tests/retire_parent.c R259/obj/*.o -Wl,--gc-sections -o R259/retire_parent
rm -f R259/obj/*.gcda R259/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R259/retire_parent @ > R259/seed_@.log'
cat R259/seed_*.log | tee R259/run.log
for src in $sources; do gcov -j -o R259/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R259/; done
python R259/merge_delta.py
