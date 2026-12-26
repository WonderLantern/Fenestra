#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R375/obj
rm -f R375/obj/*.gcda R375/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in frame_broker memory; do gcc $flags -c source/src/$x.c -o R375/obj/$x.o; done
gcc $flags R375/tests/frame_terminal.c R375/obj/*.o -Wl,--gc-sections -o R375/frame_terminal
R375/frame_terminal | tee R375/run.log
for x in frame_broker memory; do gcov -j -o R375/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R375/; done
