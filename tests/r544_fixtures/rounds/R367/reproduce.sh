#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R367/obj
rm -f R367/obj/*.gcda R367/*.gcda
flags='-O0 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in platform binding_store memory native_call ui_document accounting extensions capacity slot_pool stream module_bus worker_wait sha256; do gcc $flags -c source/src/$x.c -o R367/obj/$x.o; done
gcc $flags R367/tests/ui_budget.c R367/obj/*.o -Wl,--gc-sections -o R367/ui_budget
R367/ui_budget | tee R367/run.log
for file in R367/obj/*.gcda;do x=$(basename "${file%.gcda}");gcov -j -o R367/obj source/src/$x.c >/dev/null;mv "$x.gcov.json.gz" R367/;done
