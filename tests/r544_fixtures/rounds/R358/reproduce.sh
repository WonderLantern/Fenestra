#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R358/obj
rm -f R358/obj/*.gcda R358/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in audio memory; do gcc $CFLAGS -c source/src/$src.c -o R358/obj/$src.o; done
gcc $CFLAGS R358/tests/audio_pending.c R358/obj/*.o -Wl,--gc-sections -o R358/audio_pending
R358/audio_pending | tee R358/run.log
for src in audio memory; do gcov -j -o R358/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R358/; done
