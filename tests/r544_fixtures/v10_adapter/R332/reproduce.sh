#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R332/obj
rm -f R332/obj/*.gcda
flags='-O2 -g -pthread --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in observation ptp sha256 memory; do gcc $flags -c source/src/$x.c -o R332/obj/$x.o; done
gcc $flags R332/tests/event_trace.c R332/obj/*.o -Wl,--gc-sections -o R332/event_trace
R332/event_trace | tee R332/run.log
for x in observation ptp sha256 memory; do gcov -j -o R332/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R332/; done
