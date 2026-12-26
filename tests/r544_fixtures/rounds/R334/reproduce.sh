#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R334/obj
rm -f R334/obj/*.gcda R334/*.gcda
flags='-O2 -g -pthread --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in nvm_virtual memory; do gcc $flags -c source/src/$x.c -o R334/obj/$x.o; done
gcc $flags R334/tests/nvm_growth.c R334/obj/*.o -Wl,--gc-sections -o R334/nvm_growth
R334/nvm_growth | tee R334/run.log
for x in nvm_virtual memory; do gcov -j -o R334/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R334/; done
