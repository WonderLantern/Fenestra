#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R335/obj
rm -f R335/obj/*.gcda R335/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in card_safe_format memory; do gcc $flags -c source/src/$x.c -o R335/obj/$x.o; done
gcc $flags R335/tests/safe_batch.c R335/obj/*.o -Wl,--gc-sections -o R335/safe_batch
R335/safe_batch | tee R335/run.log
for x in card_safe_format memory; do gcov -j -o R335/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R335/; done
