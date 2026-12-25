#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R347/obj
rm -f R347/obj/*.gcda R347/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in native_scene scene accounting memory; do gcc $flags -c source/src/$x.c -o R347/obj/$x.o; done
gcc $flags R347/tests/scene_detach.c R347/obj/*.o -Wl,--gc-sections -o R347/scene_detach
R347/scene_detach | tee R347/run.log
for x in native_scene scene accounting memory; do gcov -j -o R347/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R347/; done
