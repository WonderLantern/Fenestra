#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R310/obj
rm -f R310/obj/*.gcda R310/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in extensions stream memory; do gcc $CFLAGS -c source/src/$src.c -o R310/obj/$src.o; done
gcc $CFLAGS R310/tests/extension_faults.c R310/obj/*.o -Wl,--gc-sections -o R310/extension_faults
R310/extension_faults | tee R310/run.log
for src in extensions stream memory; do gcov -j -o R310/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R310/; done
python R310/merge_delta.py
