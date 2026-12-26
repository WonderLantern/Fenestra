#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R202/obj/$src.o; done
gcc $CFLAGS R202/tests/pager_title.c R202/obj/*.o -Wl,--gc-sections -o R202/pager_title
rm -f R202/obj/*.gcda R202/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R202/pager_title @ > R202/seed_@.log'
cat R202/seed_*.log | tee R202/run.log
for src in $sources; do gcov -j -o R202/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R202/; done
python R202/merge_delta.py
