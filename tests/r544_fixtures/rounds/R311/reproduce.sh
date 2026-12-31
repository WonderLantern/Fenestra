#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R311/obj
rm -f R311/obj/*.gcda R311/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in nvm_virtual memory; do gcc $CFLAGS -c source/src/$src.c -o R311/obj/$src.o; done
gcc $CFLAGS R311/tests/nvm_probe.c R311/obj/*.o -Wl,--gc-sections -o R311/nvm_probe
R311/nvm_probe | tee R311/run.log
for src in nvm_virtual memory; do gcov -j -o R311/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R311/; done
python R311/merge_delta.py
