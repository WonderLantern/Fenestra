#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R423/obj
rm -f R423/obj/*.gcda R423/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R423/obj/$src.o; done
gcc $CFLAGS R423/tests/root_visibility.c R423/obj/*.o -Wl,--gc-sections -o R423/root_visibility
seq 1 9 | xargs -P9 -I@ sh -c 'R423/root_visibility @ > R423/seed_@.log'
cat R423/seed_*.log | tee R423/run.log
for src in $sources; do gcov -j -o R423/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R423/; done
