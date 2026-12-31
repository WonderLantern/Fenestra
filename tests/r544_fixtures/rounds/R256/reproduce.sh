#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R256/obj
rm -f R256/obj/*.gcda R256/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='audio memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R256/obj/$src.o; done
gcc $CFLAGS R256/tests/audio_model.c R256/obj/*.o -Wl,--gc-sections -pthread -o R256/audio_model
seq 1 9 | xargs -P9 -I@ sh -c 'R256/audio_model @ > R256/seed_@.log'
cat R256/seed_*.log | tee R256/run.log
for src in $sources; do gcov -j -o R256/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R256/; done
python R256/merge_delta.py
