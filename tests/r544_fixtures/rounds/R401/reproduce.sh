#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R401/obj
rm -f R401/obj/*.gcda R401/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in native_font text_regions memory; do gcc $flags -c source/src/$x.c -o R401/obj/$x.o; done
gcc $flags R401/tests/font_engine_refresh.c R401/obj/*.o -Wl,--gc-sections -o R401/font_engine_refresh
R401/font_engine_refresh | tee R401/run.log
for x in native_font text_regions memory;do gcov -j -o R401/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R401/;done
