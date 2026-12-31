#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R440/obj
rm -f R440/obj/*.gcda R440/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in hud scene memory; do gcc $flags -c source/src/$x.c -o R440/obj/$x.o; done
gcc $flags R440/tests/hud_legacy_unicode.c R440/obj/*.o -Wl,--gc-sections -o R440/hud_legacy_unicode
R440/hud_legacy_unicode | tee R440/run.log
for x in hud scene memory; do gcov -j -o R440/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R440/; done
