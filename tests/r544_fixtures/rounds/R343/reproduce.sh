#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R343/obj
rm -f R343/obj/*.gcda R343/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in nvm_virtual memory; do gcc $flags -c source/src/$x.c -o R343/obj/$x.o; done
gcc $flags R343/tests/nvm_replay.c R343/obj/*.o -Wl,--gc-sections -o R343/nvm_replay
R343/nvm_replay | tee R343/run.log
for x in nvm_virtual memory; do gcov -j -o R343/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R343/; done
