#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R441/obj
rm -f R441/obj/*.gcda R441/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in worker_wait capacity memory; do gcc $CFLAGS -c source/src/$src.c -o R441/obj/$src.o; done
gcc $CFLAGS R441/tests/schedule_query.c R441/obj/*.o -Wl,--gc-sections -o R441/schedule_query
R441/schedule_query | tee R441/run.log
for src in worker_wait capacity memory; do gcov -j -o R441/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R441/; done
