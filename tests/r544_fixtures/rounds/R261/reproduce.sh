#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='frame_broker memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R261/obj/$src.o; done
gcc $CFLAGS R261/tests/drop_shared.c R261/obj/*.o -pthread -Wl,--gc-sections -o R261/drop_shared
rm -f R261/obj/*.gcda R261/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R261/drop_shared @ 0 > R261/seed_@.log; R261/drop_shared @ 1 > R261/control_@.log'
cat R261/seed_*.log R261/control_*.log | tee R261/run.log
for src in $sources; do gcov -j -o R261/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R261/; done
python R261/merge_delta.py
