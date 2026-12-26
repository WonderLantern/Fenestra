#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R465/obj
rm -f R465/obj/*.gcda R465/*.gcda
CFLAGS='-O2 -g --coverage -fprofile-update=atomic -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in text_regions memory; do gcc $CFLAGS -c source/src/$src.c -o R465/obj/$src.o; done
gcc $CFLAGS R465/tests/text_region_idempotent.c R465/obj/*.o -pthread -Wl,--gc-sections -o R465/text_region_idempotent
R465/text_region_idempotent | tee R465/run.log
for src in text_regions memory; do gcov -j -o R465/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R465/; done
