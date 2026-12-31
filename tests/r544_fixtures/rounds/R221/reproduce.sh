#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call module_bus ui_document slot_pool accounting capacity services sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R221/obj/$src.o; done
gcc $CFLAGS R221/tests/queue_resize.c R221/obj/*.o -Wl,--gc-sections -o R221/queue_resize
rm -f R221/obj/*.gcda R221/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R221/queue_resize @ > R221/seed_@.log'
cat R221/seed_*.log | tee R221/run.log
for src in $sources; do gcov -j -o R221/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R221/; done
python R221/merge_delta.py
