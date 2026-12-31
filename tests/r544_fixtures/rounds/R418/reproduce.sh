#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R418/obj
rm -f R418/obj/*.gcda R418/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in capacity memory; do gcc $CFLAGS -DFX_UNIVERSAL_CORE -c source/src/$src.c -o R418/obj/$src.o; done
gcc $CFLAGS R418/tests/file_observer.c R418/obj/*.o -Wl,--gc-sections -o R418/file_observer
R418/file_observer | tee R418/run.log
for src in capacity memory; do gcov -j -o R418/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R418/; done
