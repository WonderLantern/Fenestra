#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='frame_broker memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R260/obj/$src.o; done
gcc $CFLAGS R260/tests/shared_consumer.c R260/obj/*.o -pthread -Wl,--gc-sections -o R260/shared_consumer
rm -f R260/obj/*.gcda R260/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R260/shared_consumer @ 0 > R260/seed_@.log; R260/shared_consumer @ 1 > R260/control_@.log'
cat R260/seed_*.log R260/control_*.log | tee R260/run.log
for src in $sources; do gcov -j -o R260/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R260/; done
python R260/merge_delta.py
