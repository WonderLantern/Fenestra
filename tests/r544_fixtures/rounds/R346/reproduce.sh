#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R346/obj
rm -f R346/obj/*.gcda R346/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in services module sha256 memory; do gcc $flags -c source/src/$x.c -o R346/obj/$x.o; done
gcc $flags R346/tests/loadord_enum.c R346/obj/*.o -Wl,--gc-sections -o R346/loadord_enum
R346/loadord_enum | tee R346/run.log
for x in services module sha256 memory; do gcov -j -o R346/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R346/; done
