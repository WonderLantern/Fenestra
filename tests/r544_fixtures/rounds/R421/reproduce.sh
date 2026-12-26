#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R421/obj
rm -f R421/obj/*.gcda R421/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R421/obj/$src.o; done
gcc $CFLAGS R421/tests/row_program.c R421/obj/*.o -Wl,--gc-sections -o R421/row_program
seq 1 9 | xargs -P9 -I@ sh -c 'R421/row_program @ > R421/seed_@.log'
cat R421/seed_*.log | tee R421/run.log
for src in $sources; do gcov -j -o R421/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R421/; done
