#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R354/obj
rm -f R354/obj/*.gcda R354/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in memory; do gcc $flags -c source/src/$x.c -o R354/obj/$x.o; done
gcc $flags R354/tests/memory_overlap.c R354/obj/*.o -Wl,--gc-sections -o R354/memory_overlap
R354/memory_overlap | tee R354/run.log
for x in memory; do gcov -j -o R354/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R354/; done
