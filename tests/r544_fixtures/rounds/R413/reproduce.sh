#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R413/obj
rm -f R413/obj/*.gcda R413/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R413/obj/$src.o; done
gcc $CFLAGS R413/tests/legacy_retirement.c R413/obj/*.o -Wl,--gc-sections -o R413/legacy_retirement
seq 1 9 | xargs -P9 -I@ sh -c 'R413/legacy_retirement @ > R413/seed_@.log'
cat R413/seed_*.log | tee R413/run.log
for src in $sources; do gcov -j -o R413/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R413/; done
