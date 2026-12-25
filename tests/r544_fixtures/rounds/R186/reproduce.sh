#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R186/obj
rm -f R186/obj/*.gcda R186/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='native_scene scene accounting memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R186/obj/$src.o; done
gcc $CFLAGS R186/tests/scene_evict.c R186/obj/*.o -Wl,--gc-sections -pthread -o R186/scene_evict
seq 1 9 | xargs -P9 -I@ sh -c 'R186/scene_evict @ > R186/seed_@.log'
cat R186/seed_*.log | tee R186/run.log
for src in $sources; do gcov -j -o R186/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R186/; done
python R186/merge_delta.py
