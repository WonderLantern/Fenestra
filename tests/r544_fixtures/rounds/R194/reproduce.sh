#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R194/obj
rm -f R194/obj/*.gcda R194/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='native_scene scene accounting memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R194/obj/$src.o; done
gcc $CFLAGS -c source/src/platform/zr_c110/scene.c -o R194/obj/zrscene.o
gcc $CFLAGS R194/tests/page_closed.c R194/obj/*.o -Wl,--gc-sections -pthread -o R194/page_closed
seq 1 9 | xargs -P9 -I@ sh -c 'R194/page_closed @ > R194/seed_@.log'
cat R194/seed_*.log | tee R194/run.log
for src in $sources; do gcov -j -o R194/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R194/; done
gcov -j -o R194/obj/zrscene.o source/src/platform/zr_c110/scene.c >/dev/null; mv zrscene.gcov.json.gz R194/ 2>/dev/null || mv scene.gcov.json.gz R194/zrscene.gcov.json.gz
python R194/merge_delta.py
