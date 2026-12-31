#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R392/obj
rm -f R392/obj/*.gcda R392/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R392/obj/$src.o; done
gcc $CFLAGS R392/tests/pager_modal.c R392/obj/*.o -Wl,--gc-sections -o R392/pager_modal
seq 1 9 | xargs -P9 -I@ sh -c 'R392/pager_modal @ > R392/seed_@.log'
cat R392/seed_*.log | tee R392/run.log
for src in $sources; do gcov -j -o R392/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R392/; done
