#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R328/obj
rm -f R328/obj/*.gcda R328/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in startup memory; do gcc $flags -c source/src/$x.c -o R328/obj/$x.o; done
gcc $flags R328/tests/startup_reset.c R328/obj/*.o -Wl,--gc-sections -o R328/startup_reset
R328/startup_reset | tee R328/run.log
for x in startup memory; do gcov -j -o R328/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R328/; done
