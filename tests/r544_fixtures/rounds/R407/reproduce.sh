#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R407/obj
rm -f R407/obj/*.gcda R407/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R407/obj/$src.o; done
gcc $CFLAGS R407/tests/capacity_catalog.c R407/obj/*.o -Wl,--gc-sections -o R407/capacity_catalog
R407/capacity_catalog > R407/run.log
cat R407/run.log
for src in $sources; do gcov -j -o R407/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R407/; done
