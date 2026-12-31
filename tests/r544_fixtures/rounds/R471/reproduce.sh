#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R471/obj
rm -f R471/obj/*.gcda R471/*.gcda
CFLAGS='-O2 -g --coverage -fprofile-update=atomic -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='module_manager module services platform binding_store memory native_call slot_pool accounting capacity extensions module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R471/obj/$src.o; done
gcc $CFLAGS R471/tests/manager_account_handoff.c R471/obj/*.o -Wl,--gc-sections -pthread -o R471/manager_account_handoff
R471/manager_account_handoff > R471/run.log
cat R471/run.log
for src in $sources; do gcov -j -o R471/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R471/; done
