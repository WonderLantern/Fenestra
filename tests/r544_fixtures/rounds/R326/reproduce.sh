#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R326/obj
rm -f R326/obj/*.gcda R326/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in startup memory; do gcc $flags -c source/src/$x.c -o R326/obj/$x.o; done
gcc $flags R326/tests/startup_journal.c R326/obj/*.o -Wl,--gc-sections -o R326/startup_journal
R326/startup_journal | tee R326/run.log
for x in startup memory; do gcov -j -o R326/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R326/; done
