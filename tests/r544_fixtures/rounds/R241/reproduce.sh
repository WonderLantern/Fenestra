#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='frame_broker memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R241/obj/$src.o; done
gcc $CFLAGS R241/tests/broker_threads.c R241/obj/*.o -pthread -Wl,--gc-sections -o R241/broker_threads
rm -f R241/obj/*.gcda R241/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R241/broker_threads @ > R241/seed_@.log'
cat R241/seed_*.log | tee R241/run.log
for src in $sources; do gcov -j -o R241/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R241/; done
python R241/merge_delta.py
