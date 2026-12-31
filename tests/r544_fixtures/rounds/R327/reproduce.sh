#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R327/obj
rm -f R327/obj/*.gcda R327/*.gcda
flags='-O2 -g -pthread --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in extensions_native extensions module_bus slot_pool memory; do gcc $flags -c source/src/$x.c -o R327/obj/$x.o; done
gcc $flags R327/tests/domain_race.c R327/obj/*.o -Wl,--gc-sections -o R327/domain_race
R327/domain_race | tee R327/run.log
for x in extensions_native extensions module_bus slot_pool memory; do gcov -j -o R327/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R327/; done
