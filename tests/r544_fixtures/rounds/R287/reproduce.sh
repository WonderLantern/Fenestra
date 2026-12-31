#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='frame_broker memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R287/obj/$src.o; done
gcc $CFLAGS R287/tests/close_race.c R287/obj/*.o -pthread -Wl,--gc-sections -o R287/close_race
rm -f R287/obj/*.gcda R287/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R287/close_race @ > R287/seed_@.log'
cat R287/seed_*.log | tee R287/run.log
for src in $sources; do gcov -j -o R287/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R287/; done
python R287/merge_delta.py
