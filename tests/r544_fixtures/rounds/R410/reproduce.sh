#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R410/obj
rm -f R410/obj/*.gcda R410/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for src in native_apps native_menu memory; do gcc $CFLAGS -c source/src/$src.c -o R410/obj/$src.o; done
gcc $CFLAGS R410/tests/apps_retry.c R410/obj/*.o -Wl,--gc-sections -o R410/apps_retry
R410/apps_retry | tee R410/run.log
for src in native_apps native_menu memory; do gcov -j -o R410/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R410/; done
