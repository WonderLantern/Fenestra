#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R351/obj
rm -f R351/obj/*.gcda R351/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in card_safe_format memory; do gcc $flags -c source/src/$x.c -o R351/obj/$x.o; done
gcc $flags R351/tests/format_close.c R351/obj/*.o -Wl,--gc-sections -o R351/format_close
R351/format_close | tee R351/run.log
for x in card_safe_format memory; do gcov -j -o R351/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R351/; done
