#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R365/obj
rm -f R365/obj/*.gcda R365/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in audio memory; do gcc $CFLAGS -c source/src/$src.c -o R365/obj/$src.o; done
gcc $CFLAGS R365/tests/audio_close_guard.c R365/obj/*.o -Wl,--gc-sections -o R365/audio_close_guard
R365/audio_close_guard | tee R365/run.log
for src in audio memory; do gcov -j -o R365/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R365/; done
