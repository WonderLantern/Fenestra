#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R460/obj
rm -f R460/obj/*.gcda R460/*.gcda
CFLAGS='-O2 -g --coverage -fprofile-update=atomic -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R460/obj/$src.o; done
gcc $CFLAGS R460/tests/ui_stop_race.c R460/obj/*.o -pthread -Wl,--gc-sections -o R460/ui_stop_race
R460/ui_stop_race > R460/run.log
cat R460/run.log
for src in $sources; do gcov -j -o R460/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R460/; done
