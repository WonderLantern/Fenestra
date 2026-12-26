#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R357/obj
rm -f R357/obj/*.gcda R357/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in overlay overlay_file overlay_bulk sha256 memory; do gcc $flags -c source/src/$x.c -o R357/obj/$x.o; done
gcc $flags R357/tests/card_nested.c R357/obj/*.o -Wl,--gc-sections -o R357/card_nested
R357/card_nested | tee R357/run.log
for x in overlay overlay_file overlay_bulk sha256 memory; do gcov -j -o R357/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R357/; done
