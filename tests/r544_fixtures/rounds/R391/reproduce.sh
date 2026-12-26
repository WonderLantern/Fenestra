#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R391/obj
rm -f R391/obj/*.gcda R391/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R391/obj/$src.o; done
gcc $CFLAGS R391/tests/pager_writer_busy.c R391/obj/*.o -Wl,--gc-sections -o R391/pager_writer_busy
seq 1 9 | xargs -P9 -I@ sh -c 'R391/pager_writer_busy @ > R391/seed_@.log'
cat R391/seed_*.log | tee R391/run.log
for src in $sources; do gcov -j -o R391/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R391/; done
