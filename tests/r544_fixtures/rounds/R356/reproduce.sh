#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R356/obj
rm -f R356/obj/*.gcda R356/*.gcda
flags='-O0 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in memory; do gcc $flags -c source/src/$x.c -o R356/obj/$x.o; done
gcc $flags R356/tests/memory_overlap.c R356/obj/*.o -Wl,--gc-sections -o R356/memory_overlap
R356/memory_overlap | tee R356/run.log
for x in memory; do gcov -j -o R356/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R356/; done
