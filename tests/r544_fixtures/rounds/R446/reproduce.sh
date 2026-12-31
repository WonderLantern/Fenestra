#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R446/obj
rm -f R446/obj/*.gcda R446/*.gcda
CFLAGS='-O2 -g --coverage -fprofile-update=atomic -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in frame_broker memory; do gcc $CFLAGS -c source/src/$src.c -o R446/obj/$src.o; done
gcc $CFLAGS R446/tests/frame_subscribe_close.c R446/obj/*.o -pthread -Wl,--gc-sections -o R446/frame_subscribe_close
R446/frame_subscribe_close | tee R446/run.log
for src in frame_broker memory; do gcov -j -o R446/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R446/; done
