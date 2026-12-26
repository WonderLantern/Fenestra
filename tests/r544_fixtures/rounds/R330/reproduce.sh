#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R330/obj
rm -f R330/obj/*.gcda R330/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in card_payload memory; do gcc $flags -c source/src/$x.c -o R330/obj/$x.o; done
gcc $flags R330/tests/card_growth.c R330/obj/*.o -Wl,--gc-sections -o R330/card_growth
R330/card_growth | tee R330/run.log
for x in card_payload memory; do gcov -j -o R330/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R330/; done
