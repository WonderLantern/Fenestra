#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R398/obj
rm -f R398/obj/*.gcda R398/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in card memory sha256; do gcc $flags -c source/src/$x.c -o R398/obj/$x.o; done
gcc $flags R398/tests/card_read_recovery.c R398/obj/*.o -Wl,--gc-sections -o R398/card_read_recovery
R398/card_read_recovery | tee R398/run.log
for x in card memory sha256; do gcov -j -o R398/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R398/;done
