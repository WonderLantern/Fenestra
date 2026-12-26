#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R337/obj
rm -f R337/obj/*.gcda R337/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in native_menu native_display memory; do gcc $flags -c source/src/$x.c -o R337/obj/$x.o; done
gcc $flags R337/tests/menu_depth.c R337/obj/*.o -Wl,--gc-sections -o R337/menu_depth
R337/menu_depth | tee R337/run.log
for x in native_menu native_display memory; do gcov -j -o R337/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R337/; done
