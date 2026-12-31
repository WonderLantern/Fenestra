#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R389/obj
rm -f R389/obj/*.gcda R389/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in native_scene scene accounting memory; do gcc $flags -c source/src/$x.c -o R389/obj/$x.o; done
gcc $flags R389/tests/scene_close_during_attach.c R389/obj/*.o -Wl,--gc-sections -o R389/scene_close_during_attach
R389/scene_close_during_attach | tee R389/run.log
for x in native_scene scene accounting memory; do gcov -j -o R389/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R389/; done
