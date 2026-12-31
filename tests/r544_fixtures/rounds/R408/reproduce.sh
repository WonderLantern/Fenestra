#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R408/obj
rm -f R408/obj/*.gcda R408/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in native_text text_fit memory; do gcc $CFLAGS -c source/src/$src.c -o R408/obj/$src.o; done
gcc $CFLAGS R408/tests/native_text_retry.c R408/obj/*.o -Wl,--gc-sections -o R408/native_text_retry
R408/native_text_retry | tee R408/run.log
for src in native_text text_fit memory; do gcov -j -o R408/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R408/; done
