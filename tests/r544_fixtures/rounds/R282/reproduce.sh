#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R282/obj
rm -f R282/obj/*.gcda R282/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='audio memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R282/obj/$src.o; done
gcc $CFLAGS R282/tests/audio_optional.c R282/obj/*.o -Wl,--gc-sections -pthread -o R282/audio_optional
seq 1 9 | xargs -P9 -I@ sh -c 'R282/audio_optional @ > R282/seed_@.log'
cat R282/seed_*.log | tee R282/run.log
for src in $sources; do gcov -j -o R282/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R282/; done
python R282/merge_delta.py
