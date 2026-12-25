#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R313/obj
rm -f R313/obj/*.gcda R313/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in audio memory; do gcc $CFLAGS -c source/src/$src.c -o R313/obj/$src.o; done
gcc $CFLAGS R313/tests/audio_async.c R313/obj/*.o -Wl,--gc-sections -o R313/audio_async
R313/audio_async | tee R313/run.log
for src in audio memory; do gcov -j -o R313/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R313/; done
python R313/merge_delta.py
