#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R452/obj
rm -f R452/obj/*.gcda R452/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R452/obj/$src.o; done
gcc $CFLAGS R452/tests/paged_route_retry.c R452/obj/*.o -Wl,--gc-sections -o R452/paged_route_retry
seq 1 9 | xargs -P9 -I@ sh -c 'R452/paged_route_retry @ > R452/seed_@.log'
cat R452/seed_*.log | tee R452/run.log
for src in $sources; do gcov -j -o R452/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R452/; done
