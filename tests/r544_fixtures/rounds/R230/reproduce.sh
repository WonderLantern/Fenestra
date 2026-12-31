#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='hud scene memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R230/obj/$src.o; done
gcc $CFLAGS R230/tests/hud_compile.c R230/obj/*.o -Wl,--gc-sections -o R230/hud_compile
rm -f R230/obj/*.gcda R230/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R230/hud_compile @ > R230/seed_@.log'
cat R230/seed_*.log | tee R230/run.log
for src in $sources; do gcov -j -o R230/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R230/; done
python R230/merge_delta.py
