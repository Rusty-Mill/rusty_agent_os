#!/bin/sh
# Native M3 gate: independent disposable sessions and saved suite evidence.
set -eu
umask 077
out=${1:?usage: sh tests/native-m3.sh NEW_OUTPUT_DIRECTORY}
unset CDPATH
case $out in /*) ;; *) out=./$out ;; esac
mkdir -- "$out"
out=$(cd "$out" && pwd -P)
mkdir "$out/logs"
run() {
    suite=$1
    shift
    python3 -B "tests/$suite.py" "$@" >"$out/logs/$suite.log" 2>"$out/logs/$suite.stderr"
    printf '%s: passed\n' "$suite"
}
for role in quota resident adapter provider consumer workspace dispatch dispatch-cut sum primes sum-fault sum-bad; do
    sh tools/build-app.sh "$out/$role.elf" "$role"
done
sh tools/build-app.sh "$out/app.elf" primary
sh tools/build-kernel.sh "$out/directory.iso" m1-directory
sh tools/build-kernel.sh "$out/agents.iso" m1-agents
sh tools/build-kernel.sh "$out/m1.iso" m1
run m1 "$out/m1.iso" "$out/protected"
run directory "$out/directory.iso" "$out/provider.elf" "$out/consumer.elf" "$out/live" --live
run scopes "$out"
run session_limits "$out"
for name in replay agents workflows pipelines; do
    run "$name" "$out" "$out/$name-results"
done
