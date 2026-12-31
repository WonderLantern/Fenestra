#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R225/obj/$src.o; done
gcc $CFLAGS R225/tests/pager_recover.c R225/obj/*.o -Wl,--gc-sections -o R225/pager_recover
rm -f R225/obj/*.gcda R225/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R225/pager_recover @ > R225/seed_@.log'
cat R225/seed_*.log | tee R225/run.log
for src in $sources; do gcov -j -o R225/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R225/; done
python R225/merge_delta.py
