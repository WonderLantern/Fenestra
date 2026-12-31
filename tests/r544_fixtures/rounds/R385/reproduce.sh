#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R385/obj
rm -f R385/obj/*.gcda R385/*.gcda
flags='-O2 -g -pthread --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in frame_broker memory; do gcc $flags -c source/src/$x.c -o R385/obj/$x.o; done
gcc $flags R385/tests/frame_registration.c R385/obj/*.o -Wl,--gc-sections -o R385/frame_registration
R385/frame_registration | tee R385/run.log
for x in frame_broker memory; do gcov -j -o R385/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R385/; done
