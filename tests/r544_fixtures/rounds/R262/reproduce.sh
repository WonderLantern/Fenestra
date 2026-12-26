#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='frame_broker memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R262/obj/$src.o; done
gcc $CFLAGS R262/tests/lease_budget.c R262/obj/*.o -pthread -Wl,--gc-sections -o R262/lease_budget
rm -f R262/obj/*.gcda R262/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R262/lease_budget @ > R262/seed_@.log'
cat R262/seed_*.log | tee R262/run.log
for src in $sources; do gcov -j -o R262/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R262/; done
python R262/merge_delta.py
