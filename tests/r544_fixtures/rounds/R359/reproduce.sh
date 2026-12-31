#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R359/obj
rm -f R359/obj/*.gcda R359/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in runtime memory; do gcc $flags -c source/src/$x.c -o R359/obj/$x.o; done
gcc $flags R359/tests/runtime_boundary.c R359/obj/*.o -Wl,--gc-sections -o R359/runtime_boundary
R359/runtime_boundary | tee R359/run.log
for x in runtime memory; do gcov -j -o R359/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R359/; done
