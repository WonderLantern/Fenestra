#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R405/obj
rm -f R405/obj/*.gcda R405/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R405/obj/$src.o; done
gcc $CFLAGS R405/tests/editor_cancel.c R405/obj/*.o -Wl,--gc-sections -o R405/editor_cancel
seq 1 9 | xargs -P9 -I@ sh -c 'R405/editor_cancel @ > R405/seed_@.log'
cat R405/seed_*.log | tee R405/run.log
for src in $sources; do gcov -j -o R405/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R405/; done
