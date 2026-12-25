#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R425/obj
rm -f R425/obj/*.gcda R425/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in hud scene memory; do gcc $flags -c source/src/$x.c -o R425/obj/$x.o; done
gcc $flags R425/tests/hud_gestures_edges.c R425/obj/*.o -Wl,--gc-sections -o R425/hud_gestures_edges
R425/hud_gestures_edges | tee R425/run.log
for x in hud scene memory; do gcov -j -o R425/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R425/; done
