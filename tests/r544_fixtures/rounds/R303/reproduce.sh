#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R303/obj
rm -f R303/obj/*.gcda R303/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='module_manager module services platform binding_store memory native_call slot_pool accounting capacity extensions module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R303/obj/$src.o; done
gcc $CFLAGS R303/tests/scan_retry.c R303/obj/*.o -Wl,--gc-sections -pthread -o R303/scan_retry
seq 1 9 | xargs -P9 -I@ sh -c 'R303/scan_retry @ > R303/seed_@.log'
cat R303/seed_*.log | tee R303/run.log
for src in $sources; do gcov -j -o R303/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R303/; done
python R303/merge_delta.py
