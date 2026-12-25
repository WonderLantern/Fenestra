#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R166/obj
rm -f R166/obj/*.gcda R166/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='tasks native_tasks platform extensions binding_store memory native_call slot_pool accounting capacity services module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R166/obj/$src.o; done
gcc $CFLAGS R166/tests/task_queues.c R166/obj/*.o -Wl,--gc-sections -pthread -o R166/task_queues
seq 1 9 | xargs -P9 -I@ sh -c 'R166/task_queues @ > R166/seed_@.log'
cat R166/seed_*.log | tee R166/run.log
for src in $sources; do gcov -j -o R166/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R166/; done
python R166/merge_delta.py
