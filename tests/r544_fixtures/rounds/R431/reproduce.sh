#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R431/obj
rm -f R431/obj/*.gcda R431/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in native_scene scene accounting memory; do gcc $flags -c source/src/$x.c -o R431/obj/$x.o; done
gcc $flags R431/tests/scene_tie_order.c R431/obj/*.o -Wl,--gc-sections -o R431/scene_tie_order
R431/scene_tie_order | tee R431/run.log
for x in native_scene scene accounting memory; do gcov -j -o R431/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R431/; done
