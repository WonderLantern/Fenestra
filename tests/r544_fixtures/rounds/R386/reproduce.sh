#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R386/obj
rm -f R386/obj/*.gcda R386/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in card_safe_format memory; do gcc $flags -c source/src/$x.c -o R386/obj/$x.o; done
gcc $flags R386/tests/format_disappear.c R386/obj/*.o -Wl,--gc-sections -o R386/format_disappear
R386/format_disappear | tee R386/run.log
for x in card_safe_format memory; do gcov -j -o R386/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R386/; done
