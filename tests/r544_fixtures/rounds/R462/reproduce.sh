#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R462/obj
rm -f R462/obj/*.gcda R462/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R462/obj/$src.o; done
gcc $CFLAGS R462/tests/pager_region_retry.c R462/obj/*.o -Wl,--gc-sections -o R462/pager_region_retry
seq 1 9 | xargs -P9 -I@ sh -c 'R462/pager_region_retry @ > R462/seed_@.log'
cat R462/seed_*.log | tee R462/run.log
for src in $sources; do gcov -j -o R462/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R462/; done
