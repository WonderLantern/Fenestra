#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R426/obj
rm -f R426/obj/*.gcda R426/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in slot_pool memory; do gcc $CFLAGS -c source/src/$src.c -o R426/obj/$src.o; done
gcc $CFLAGS R426/tests/slot_grow_retry.c R426/obj/*.o -Wl,--gc-sections -o R426/slot_grow_retry
R426/slot_grow_retry | tee R426/run.log
for src in slot_pool memory; do gcov -j -o R426/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R426/; done
