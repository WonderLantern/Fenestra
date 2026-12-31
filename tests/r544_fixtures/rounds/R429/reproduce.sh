#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R429/obj
rm -f R429/obj/*.gcda R429/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in binding_store memory; do gcc $CFLAGS -c source/src/$src.c -o R429/obj/$src.o; done
gcc $CFLAGS R429/tests/binding_growth.c R429/obj/*.o -Wl,--gc-sections -o R429/binding_growth
R429/binding_growth | tee R429/run.log
for src in binding_store memory; do gcov -j -o R429/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R429/; done
