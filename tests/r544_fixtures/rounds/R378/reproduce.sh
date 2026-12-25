#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R378/obj
rm -f R378/obj/*.gcda R378/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in runtime memory; do gcc $flags -c source/src/$x.c -o R378/obj/$x.o; done
gcc $flags R378/tests/runtime_fault.c R378/obj/*.o -Wl,--gc-sections -o R378/runtime_fault
R378/runtime_fault | tee R378/run.log
for x in runtime memory; do gcov -j -o R378/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R378/; done
