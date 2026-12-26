#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='services memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R237/obj/$src.o; done
gcc $CFLAGS R237/tests/index_compact.c R237/obj/*.o -Wl,--gc-sections -o R237/index_compact
rm -f R237/obj/*.gcda R237/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R237/index_compact @ > R237/seed_@.log'
cat R237/seed_*.log | tee R237/run.log
for src in $sources; do gcov -j -o R237/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R237/; done
python R237/merge_delta.py
