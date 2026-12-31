#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R323/obj
rm -f R323/obj/*.gcda R323/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in audio memory; do gcc $flags -c source/src/$x.c -o R323/obj/$x.o; done
gcc $flags R323/tests/audio_query.c R323/obj/*.o -Wl,--gc-sections -o R323/audio_query
R323/audio_query | tee R323/run.log
for x in audio memory; do gcov -j -o R323/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R323/; done
