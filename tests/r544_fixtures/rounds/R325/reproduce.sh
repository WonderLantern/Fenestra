#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R325/obj
rm -f R325/obj/*.gcda R325/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in hud memory; do gcc $flags -c source/src/$x.c -o R325/obj/$x.o; done
gcc $flags R325/tests/hud_occlusion.c R325/obj/*.o -Wl,--gc-sections -o R325/hud_occlusion
R325/hud_occlusion | tee R325/run.log
for x in hud memory; do gcov -j -o R325/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R325/; done
