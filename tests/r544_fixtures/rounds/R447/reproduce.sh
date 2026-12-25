#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R447/obj
rm -f R447/obj/*.gcda R447/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in native_scene scene accounting memory; do gcc $flags -c source/src/$x.c -o R447/obj/$x.o; done
gcc $flags R447/tests/scene_initial_sync_failure.c R447/obj/*.o -Wl,--gc-sections -o R447/scene_initial_sync_failure
R447/scene_initial_sync_failure | tee R447/run.log
for x in native_scene scene accounting memory; do gcov -j -o R447/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R447/; done
