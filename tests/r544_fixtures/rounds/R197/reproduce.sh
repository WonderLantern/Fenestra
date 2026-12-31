#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R197/obj
rm -f R197/obj/*.gcda R197/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='audio memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R197/obj/$src.o; done
gcc $CFLAGS R197/tests/audio_lifecycle.c R197/obj/*.o -Wl,--gc-sections -pthread -o R197/audio_lifecycle
seq 1 9 | xargs -P9 -I@ sh -c 'R197/audio_lifecycle @ > R197/seed_@.log'
cat R197/seed_*.log | tee R197/run.log
for src in $sources; do gcov -j -o R197/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R197/; done
python R197/merge_delta.py
