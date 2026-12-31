#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R250/obj
rm -f R250/obj/*.gcda R250/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform extensions binding_store memory native_call slot_pool accounting capacity services module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R250/obj/$src.o; done
gcc $CFLAGS R250/tests/queue_fault.c R250/obj/*.o -Wl,--gc-sections -pthread -o R250/queue_fault
seq 1 9 | xargs -P9 -I@ sh -c 'R250/queue_fault @ > R250/seed_@.log'
cat R250/seed_*.log | tee R250/run.log
for src in $sources; do gcov -j -o R250/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R250/; done
python R250/merge_delta.py
