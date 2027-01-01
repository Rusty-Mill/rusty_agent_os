#!/bin/sh
# Same trusted local source/toolchain; all guest inputs are disposable.
set -eu
umask 077
unset CDPATH
out=${1:?usage: sh tests/native-m5.sh NEW_OUTPUT_DIRECTORY}
case $out in /*) ;; *) out=./$out ;; esac
mkdir -- "$out"
out=$(cd "$out" && pwd -P)
mkdir "$out/logs"
for role in collective collective-drop member member-drop; do
    sh tools/build-app.sh "$out/$role.elf" "$role"
done
sh tools/build-kernel.sh "$out/directory.iso" m1-directory
python3 -B tests/collective.py "$out" "$out/collective" >"$out/logs/collective.log" 2>"$out/logs/collective.stderr"
printf 'collective: passed\n'
python3 -B tests/blueprints.py "$out/blueprints" >"$out/logs/blueprints.log" 2>"$out/logs/blueprints.stderr"
printf 'blueprints: passed\n'
