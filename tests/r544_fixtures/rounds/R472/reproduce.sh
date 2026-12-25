#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R472/obj
rm -f R472/obj/*.gcda R472/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform native_modules module_manager module binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R472/obj/$src.o; done
gcc $CFLAGS R472/tests/native_catalog_current.c R472/obj/*.o -Wl,--gc-sections -o R472/native_catalog_current
R472/native_catalog_current > R472/run.log
cat R472/run.log
for src in $sources; do gcov -j -o R472/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R472/; done
