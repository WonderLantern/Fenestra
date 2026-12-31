#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R336/obj
rm -f R336/obj/*.gcda R336/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in card_safe_format memory; do gcc $flags -c source/src/$x.c -o R336/obj/$x.o; done
gcc $flags R336/tests/root_prefix.c R336/obj/*.o -Wl,--gc-sections -o R336/root_prefix
R336/root_prefix | tee R336/run.log
for x in card_safe_format memory; do gcov -j -o R336/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R336/; done
