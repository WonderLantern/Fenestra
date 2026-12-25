#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R302/obj
rm -f R302/obj/*.gcda R302/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='module_manager module services platform binding_store memory native_call slot_pool accounting capacity extensions module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R302/obj/$src.o; done
gcc $CFLAGS R302/tests/manager_queue.c R302/obj/*.o -Wl,--gc-sections -pthread -o R302/manager_queue
seq 1 9 | xargs -P9 -I@ sh -c 'R302/manager_queue @ > R302/seed_@.log'
cat R302/seed_*.log | tee R302/run.log
for src in $sources; do gcov -j -o R302/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R302/; done
python R302/merge_delta.py
