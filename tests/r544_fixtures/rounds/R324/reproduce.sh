#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R324/obj
rm -f R324/obj/*.gcda R324/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in hud memory; do gcc $flags -c source/src/$x.c -o R324/obj/$x.o; done
gcc $flags R324/tests/hud_retry.c R324/obj/*.o -Wl,--gc-sections -o R324/hud_retry
R324/hud_retry | tee R324/run.log
for x in hud memory; do gcov -j -o R324/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R324/; done
