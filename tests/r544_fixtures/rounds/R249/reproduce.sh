#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R249/obj
rm -f R249/obj/*.gcda R249/*.gcda
CFLAGS='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='platform extensions binding_store memory native_call slot_pool accounting capacity services module_bus stream ui_document sha256'
for src in $sources; do gcc $CFLAGS -c source/src/$src.c -o R249/obj/$src.o; done
gcc $CFLAGS R249/tests/text_purge.c R249/obj/*.o -Wl,--gc-sections -pthread -o R249/text_purge
seq 1 9 | xargs -P9 -I@ sh -c 'R249/text_purge @ > R249/seed_@.log'
cat R249/seed_*.log | tee R249/run.log
for src in $sources; do gcov -j -o R249/obj source/src/$src.c >/dev/null; mv "$src.gcov.json.gz" R249/; done
python R249/merge_delta.py
