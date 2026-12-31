#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R479/obj
rm -f R479/obj/*.gcda R479/*.gcda R479/run.log
CFLAGS='-std=gnu11 -D_POSIX_C_SOURCE=200809L -O2 -g --coverage -ffunction-sections -fdata-sections -IR479/tests -Isource/include -Isource/src'
sources='accounting binding_store capacity extensions memory module module_bus module_manager native_call platform services sha256 slot_pool stream ui_document core_runtime'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R479/obj/$src.o; done
gcc $CFLAGS R479/tests/test.c R479/obj/*.o -Wl,--gc-sections -pthread -lm -o R479/test_bin
R479/test_bin | tee -a R479/run.log
for src in $sources; do gcov -j -o R479/obj source/src/$src.c >/dev/null 2>&1 || true; done
for gz in *.gcov.json.gz; do [ -f "$gz" ] && mv "$gz" R479/ || true; done
