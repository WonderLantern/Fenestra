#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R467/obj
rm -f R467/obj/*.gcda R467/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='module_manager module services platform binding_store memory native_call slot_pool accounting capacity extensions module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R467/obj/$src.o; done
gcc $CFLAGS R467/tests/duplicate_catalog.c R467/obj/*.o -Wl,--gc-sections -pthread -o R467/duplicate_catalog
seq 1 9 | xargs -P9 -I@ sh -c 'R467/duplicate_catalog @ > R467/seed_@.log'
cat R467/seed_*.log | tee R467/run.log
for src in $sources; do gcov -j -o R467/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R467/; done
