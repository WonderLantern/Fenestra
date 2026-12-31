#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R185/obj
rm -f R185/obj/*.gcda R185/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform extensions binding_store memory native_call slot_pool accounting capacity services module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R185/obj/$src.o; done
gcc $CFLAGS R185/tests/reorder.c R185/obj/*.o -Wl,--gc-sections -pthread -o R185/reorder
seq 1 9 | xargs -P9 -I@ sh -c 'R185/reorder @ > R185/seed_@.log'
cat R185/seed_*.log | tee R185/run.log
for src in $sources; do gcov -j -o R185/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R185/; done
python R185/merge_delta.py
