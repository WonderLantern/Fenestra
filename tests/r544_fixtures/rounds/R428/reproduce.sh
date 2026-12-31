#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R428/obj
rm -f R428/obj/*.gcda R428/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in transfers accounting memory; do gcc $CFLAGS -c source/src/$src.c -o R428/obj/$src.o; done
gcc $CFLAGS R428/tests/transfer_accounting.c R428/obj/*.o -Wl,--gc-sections -o R428/transfer_accounting
R428/transfer_accounting | tee R428/run.log
for src in transfers accounting memory; do gcov -j -o R428/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R428/; done
