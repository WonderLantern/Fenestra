#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R224/obj/$src.o; done
gcc $CFLAGS R224/tests/nav_retry.c R224/obj/*.o -Wl,--gc-sections -o R224/nav_retry
rm -f R224/obj/*.gcda R224/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R224/nav_retry @ > R224/seed_@.log'
cat R224/seed_*.log | tee R224/run.log
for src in $sources; do gcov -j -o R224/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R224/; done
python R224/merge_delta.py
