#!/bin/sh
# One fresh owner-private bundle per qualification run. Keep the evidence.
set -eu
umask 077
unset CDPATH
out=${1:?usage: sh tests/native-m4.sh NEW_OUTPUT_DIRECTORY}
case $out in /*) ;; *) out=./$out ;; esac
mkdir -- "$out"
out=$(cd "$out" && pwd -P)
mkdir "$out/logs"
for role in workspace sum primes issuer executor peer receipt receipt-cut receipt-early; do
    sh tools/build-app.sh "$out/$role.elf" "$role"
done
cp "$out/receipt.elf" "$out/dispatch.elf"
for profile in directory agents; do
    sh tools/build-kernel.sh "$out/$profile.iso" "m1-$profile"
done
for suite in federation receipts reconciliation; do
    python3 -B "tests/$suite.py" "$out" "$out/$suite" >"$out/logs/$suite.log" 2>"$out/logs/$suite.stderr"
    printf '%s: passed\n' "$suite"
done
