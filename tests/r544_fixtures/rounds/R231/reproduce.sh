#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='native_display native_menu scene memory'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R231/obj/$src.o; done
gcc $CFLAGS R231/tests/draw_colors.c R231/obj/*.o -Wl,--gc-sections -o R231/draw_colors
rm -f R231/obj/*.gcda R231/*.gcda
seq 1 9 | xargs -P9 -I@ sh -c 'R231/draw_colors @ > R231/seed_@.log'
cat R231/seed_*.log | tee R231/run.log
for src in $sources; do gcov -j -o R231/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R231/; done
python R231/merge_delta.py
