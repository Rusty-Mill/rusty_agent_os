#!/bin/sh
# Run from a clean export with the project-local Rust and QEMU tools on PATH.
set -eu
umask 077
out=${1:?usage: sh tests/native-m2.sh NEW_OUTPUT_DIRECTORY}
mkdir -- "$out"
out=$(cd "$out" && pwd -P)
mkdir "$out/logs"
run() {
    name=$1
    shift
    python3 -B "tests/$name.py" "$@" >"$out/logs/$label.log" 2>"$out/logs/$label.stderr"
    printf '%s: passed\n' "$label"
}
label=worker
run worker "$out/worker"
for role in files objects probe provider consumer logger settings agent workspace fileprobe restoreprobe journal journal2 companion dispatch dispatch-cut sum primes sum-fault sum-bad; do
    sh tools/build-app.sh "$out/$role.elf" "$role"
done
sh tools/build-app.sh "$out/app.elf" primary
for profile in m1-store m1-store-cut m1-objects m1-objects-cut m1-files m1-files-cut m1-directory m1 m1-pressure m1-workspace m1-workspace-cut m1-runtime m1-agents; do
    sh tools/build-kernel.sh "$out/${profile#m1-}.iso" "$profile"
done
for point in reserved copied committed; do
    sh tools/build-kernel.sh "$out/$point.iso" m1-workspace "$point"
done
label=store
run directory "$out/store.iso" "$out/logger.elf" "$out/settings.elf" "$out/store" --system "$out/agent.elf" --store "$out/test.raw" --cut "$out/store-cut.iso"
label=objects
run directory "$out/objects.iso" "$out/objects.elf" "$out/probe.elf" "$out/objects" --objects --store "$out/new.raw" --cut "$out/objects-cut.iso"
label=files
run files "$out" "$out/files-results"
label=live
run directory "$out/directory.iso" "$out/provider.elf" "$out/consumer.elf" "$out/live" --live
label=system
run directory "$out/directory.iso" "$out/logger.elf" "$out/settings.elf" "$out/system" --system "$out/agent.elf"
label=m1
run m1 "$out/m1.iso" "$out/probe"
label=pressure
run m1 "$out/pressure.iso" "$out/tiny" --pressure
for label in qualification_native restore snapshots transactions workspace recovery runtime packages agents workflows pipelines; do
    run "$label" "$out" "$out/$label-results"
done
