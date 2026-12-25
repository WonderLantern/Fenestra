#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call native_ui native_menu native_ui_editor native_editor native_ui_routes native_ui_reader native_title ui_document text_page text_regions slot_pool accounting capacity services module_bus sha256 native_ui_pager ui_dispatch native_scene scene'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R263/obj/$src.o; done
gcc $CFLAGS R263/tests/paged_scene.c R263/obj/*.o -Wl,--gc-sections -o R263/paged_scene
rm -f R263/obj/*.gcda R263/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R263/paged_scene @ > R263/seed_@.log'
cat R263/seed_*.log | tee R263/run.log
for src in $sources; do gcov -j -o R263/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R263/; done
python R263/merge_delta.py
