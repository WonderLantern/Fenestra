#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R450/obj
rm -f R450/obj/*.gcda R450/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R450/obj/$src.o; done
gcc $CFLAGS R450/tests/document_attach_serial.c R450/obj/*.o -pthread -Wl,--gc-sections -o R450/document_attach_serial
R450/document_attach_serial > R450/run.log
cat R450/run.log
for src in $sources; do gcov -j -o R450/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R450/; done
