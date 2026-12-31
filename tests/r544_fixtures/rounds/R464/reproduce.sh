#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R464/obj
rm -f R464/obj/*.gcda R464/*.gcda
CFLAGS='-O2 -g --coverage -fprofile-update=atomic -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R464/obj/$src.o; done
gcc $CFLAGS R464/tests/picker_snapshot_contention.c R464/obj/*.o -pthread -Wl,--gc-sections -o R464/picker_snapshot_contention
R464/picker_snapshot_contention 1 > R464/run.log
cat R464/run.log
for src in $sources; do gcov -j -o R464/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R464/; done
