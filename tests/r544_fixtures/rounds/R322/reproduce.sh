#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R322/obj
rm -f R322/obj/*.gcda R322/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in overlay overlay_file overlay_bulk sha256 memory; do gcc $flags -c source/src/$x.c -o R322/obj/$x.o; done
gcc $flags R322/tests/card_names.c R322/obj/*.o -Wl,--gc-sections -o R322/card_names
R322/card_names | tee R322/run.log
for x in overlay overlay_file overlay_bulk sha256 memory; do gcov -j -o R322/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R322/; done
