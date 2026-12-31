#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform binding_store extensions stream memory native_call module_bus ui_document slot_pool accounting capacity services sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R217/obj/$src.o; done
gcc $CFLAGS R217/tests/log_resize.c R217/obj/*.o -Wl,--gc-sections -o R217/log_resize
rm -f R217/obj/*.gcda R217/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R217/log_resize @ > R217/seed_@.log'
cat R217/seed_*.log | tee R217/run.log
for src in $sources; do gcov -j -o R217/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R217/; done
python R217/merge_delta.py
