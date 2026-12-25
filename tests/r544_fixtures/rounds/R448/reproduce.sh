#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R448/obj
rm -f R448/obj/*.gcda R448/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R448/obj/$src.o; done
gcc $CFLAGS R448/tests/document_release_uncertainty.c R448/obj/*.o -Wl,--gc-sections -o R448/document_release_uncertainty
R448/document_release_uncertainty > R448/run.log
cat R448/run.log
for src in $sources; do gcov -j -o R448/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R448/; done
