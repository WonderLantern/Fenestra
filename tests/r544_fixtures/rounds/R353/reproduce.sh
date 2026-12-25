#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R353/obj
rm -f R353/obj/*.gcda R353/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in services memory; do gcc $flags -c source/src/$x.c -o R353/obj/$x.o; done
gcc $flags R353/tests/compact_replay.c R353/obj/*.o -Wl,--gc-sections -o R353/compact_replay
R353/compact_replay | tee R353/run.log
for x in services memory; do gcov -j -o R353/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R353/; done
