#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R333/obj
rm -f R333/obj/*.gcda
flags='-O2 -g -pthread --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src -Isource/src/platform/zr_c110'
for x in platform/zr_c110/event_trace ptp sha256 memory; do gcc $flags -c source/src/$x.c -o R333/obj/${x##*/}.o; done
gcc $flags R333/tests/event_trace.c R333/obj/*.o -Wl,--gc-sections -o R333/event_trace
R333/event_trace | tee R333/run.log
for x in platform/zr_c110/event_trace ptp sha256 memory; do gcov -j -o R333/obj source/src/$x.c >/dev/null; mv "${x##*/}.gcov.json.gz" R333/; done
