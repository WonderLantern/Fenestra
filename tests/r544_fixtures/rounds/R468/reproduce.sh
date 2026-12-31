#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R468/obj
rm -f R468/obj/*.gcda R468/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='module_manager module services platform binding_store memory native_call slot_pool accounting capacity extensions module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R468/obj/$src.o; done
gcc $CFLAGS R468/tests/enable_reread_failure.c R468/obj/*.o -Wl,--gc-sections -pthread -o R468/enable_reread_failure
seq 1 9 | xargs -P9 -I@ sh -c 'R468/enable_reread_failure @ > R468/seed_@.log'
cat R468/seed_*.log | tee R468/run.log
for src in $sources; do gcov -j -o R468/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R468/; done
