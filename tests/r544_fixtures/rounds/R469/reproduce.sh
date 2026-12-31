#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R469/obj
rm -f R469/obj/*.gcda R469/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
sources='module_manager module services platform binding_store memory native_call slot_pool accounting capacity extensions module_bus stream ui_document sha256'
for x in $sources; do gcc $flags -c source/src/$x.c -o R469/obj/$x.o; done
gcc $flags -c R469/tests/native_rename_conflict.c -o R469/obj/native_rename_conflict.o
gcc $flags R469/obj/*.o -Wl,--gc-sections -o R469/native_rename_conflict
R469/native_rename_conflict | tee R469/run.log
gcov -j R469/obj/native_rename_conflict.gcno >/dev/null; mv native_rename_conflict.gcov.json.gz R469/
