#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p R396/obj
rm -f R396/obj/*.gcda R396/*.gcda
flags='-O2 -g --coverage -ffunction-sections -fdata-sections -Isource/include -Isource/src'
for x in startup startup_service startup_files memory; do gcc $flags -c source/src/$x.c -o R396/obj/$x.o; done
gcc $flags R396/tests/startup_shutdown_window.c R396/obj/*.o -Wl,--gc-sections -o R396/startup_shutdown_window
R396/startup_shutdown_window | tee R396/run.log
for x in startup startup_service startup_files memory; do gcov -j -o R396/obj source/src/$x.c >/dev/null; mv "$x.gcov.json.gz" R396/; done
