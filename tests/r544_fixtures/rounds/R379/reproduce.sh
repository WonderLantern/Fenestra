#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R379/obj
rm -f R379/obj/*.gcda R379/*.gcda
flags='-O2 -g -pthread --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in audio memory; do gcc $flags -c source/src/$x.c -o R379/obj/$x.o; done
gcc $flags R379/tests/audio_contention.c R379/obj/*.o -Wl,--gc-sections -o R379/audio_contention
R379/audio_contention | tee R379/run.log
for x in audio memory; do gcov -j -o R379/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R379/; done
