#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R366/obj
rm -f R366/obj/*.gcda R366/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in platform binding_store memory native_call ui_document accounting extensions capacity slot_pool stream module_bus worker_wait sha256; do gcc $flags -c source/src/$x.c -o R366/obj/$x.o; done
gcc $flags R366/tests/ui_budget.c R366/obj/*.o -Wl,--gc-sections -o R366/ui_budget
R366/ui_budget | tee R366/run.log
for file in R366/obj/*.gcda;do x=$(basename "${file%.gcda}");gcov -j -o R366/obj source/src/$x.c >/dev/null;mv "$x.gcov.json.gz" R366/;done
