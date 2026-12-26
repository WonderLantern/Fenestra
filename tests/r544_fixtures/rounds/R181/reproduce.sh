#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R181/obj
rm -f R181/obj/*.gcda R181/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='module_manager module platform extensions binding_store memory native_call slot_pool accounting capacity services module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R181/obj/$src.o; done
gcc $CFLAGS R181/tests/manager_account.c R181/obj/*.o -Wl,--gc-sections -pthread -o R181/manager_account
seq 1 9 | xargs -P9 -I@ sh -c 'R181/manager_account @ > R181/seed_@.log'
cat R181/seed_*.log | tee R181/run.log
for src in $sources; do gcov -j -o R181/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R181/; done
python R181/merge_delta.py
