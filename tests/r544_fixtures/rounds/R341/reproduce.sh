#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R341/obj
rm -f R341/obj/*.gcda R341/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in memory; do gcc $flags -c source/src/$x.c -o R341/obj/$x.o; done
gcc $flags R341/tests/native_graph.c R341/obj/*.o -Wl,--gc-sections -o R341/native_graph
R341/native_graph | tee R341/run.log
gcov -j R341/*native_graph.gcno >/dev/null
mv *native_graph.gcov.json.gz R341/
gcov -j -o R341/obj source/src/memory.c >/dev/null; mv memory.gcov.json.gz R341/
