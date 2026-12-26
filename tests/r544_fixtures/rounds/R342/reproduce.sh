#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R342/obj
rm -f R342/obj/*.gcda R342/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in startup memory; do gcc $flags -c source/src/$x.c -o R342/obj/$x.o; done
gcc $flags R342/tests/startup_reverse.c R342/obj/*.o -Wl,--gc-sections -o R342/startup_reverse
R342/startup_reverse | tee R342/run.log
for x in startup memory; do gcov -j -o R342/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R342/; done
