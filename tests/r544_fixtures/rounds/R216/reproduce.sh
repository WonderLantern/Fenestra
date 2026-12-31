#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call module_bus ui_document slot_pool accounting capacity services sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R216/obj/$src.o; done
gcc $CFLAGS R216/tests/clock_timer.c R216/obj/*.o -Wl,--gc-sections -o R216/clock_timer
rm -f R216/obj/*.gcda R216/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R216/clock_timer @ > R216/seed_@.log'
cat R216/seed_*.log | tee R216/run.log
for src in $sources; do gcov -j -o R216/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R216/; done
python R216/merge_delta.py
