#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R383/obj
rm -f R383/obj/*.gcda R383/*.gcda
flags='-O2 -g -pthread --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in audio memory; do gcc $flags -c source/src/$x.c -o R383/obj/$x.o; done
gcc $flags R383/tests/audio_negotiation.c R383/obj/*.o -Wl,--gc-sections -o R383/audio_negotiation
R383/audio_negotiation | tee R383/run.log
for x in audio memory; do gcov -j -o R383/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R383/; done
