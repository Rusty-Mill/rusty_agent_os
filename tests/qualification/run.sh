#!/usr/bin/env bash
# From a trusted Git checkout. Use one fresh, short, private build directory.
set -euo pipefail
umask 077
ulimit -c 0
: "${ASSETS:?}" "${QEMU_ROOT:?}" "${RUSTUP_HOME:?}"
: "${OLD_TAR:?}" "${OLD_PIN:?}" "${OLD_SHA:?}" "${SANDBOX_PIN:?}"
: "${RAOS_MILL_ARCHIVE:?}" "${RAOS_MUX_ARCHIVE:?}" "${ATTEST_CLI:?}" "${ATTEST_PIN:?}"
[[ $# == 1 || ( $# == 2 && $2 == --host-only ) ]]
[[ $EUID != 0 && $1 == /* && $1 != *[[:space:]]* ]]
root=$(git rev-parse --show-toplevel)
cd "$root"
clean=$(git status --porcelain)
[[ -z $clean && $(realpath -m -- "$1") == "$1" && $1 != "$root"/* ]]
rev=$(git rev-parse HEAD)
mkdir -m700 -- "$1"
cd "$1"
out=$PWD
# Minimum scratch allowance, not a reservation. Check memory again before TCG.
python3 -ISB -c 'import shutil,sys; sys.exit(shutil.disk_usage(".").free < 1024**3)'
mkdir t app
export TMPDIR=$out/t
unset PYTHONPATH PYTHONOPTIMIZE VIEW_ASSETS BUILDVM_ASSETS
# The verifier fixtures use HEAD and the real Git index. No remote, no fetch.
git clone -q --local --no-hardlinks --no-checkout "$root" src
git -C src checkout -q --detach "$rev"
git -C src rev-parse HEAD 'HEAD^{tree}' | tee source.log
H=$out/src/tests/qualification
[[ $(sha256sum "$ATTEST_CLI" | cut -d' ' -f1) == "$ATTEST_PIN" ]]
for name in coding repeat; do
    python3 -IB src/workbench/package.py "$name.tar" --coding \
        --mux-archive "$RAOS_MUX_ARCHIVE" --attest-cli "$ATTEST_CLI" >"$name.log" 2>&1
    python3 -ISB src/workbench/installation.py create "$name.tar" "$SANDBOX_PIN" >"$name.json"
done
cmp coding.tar repeat.tar
cmp coding.json repeat.json
cp src/workbench/installation.py .
python3 -ISB -c 'import hashlib,json,pathlib; print(json.dumps({k:hashlib.sha256(pathlib.Path(k).read_bytes()).hexdigest() for k in ("repeat.tar","repeat.json","installation.py")}))' > pins.json
sha256sum coding.tar repeat.tar coding.json repeat.json installation.py | tee digests.log
python3 -ISB "$H/inventory.py"
tar xf coding.tar -C app
pin=$(sha256sum repeat.json | cut -d' ' -f1)
python3 -ISB installation.py verify "$out/app" "$ASSETS" "$out/coding.json" "$pin"
python3 -ISB "$H/upgrade.py" | tee upgrade.log
(
    cd src
    export PATH="$out/app/bin:$PATH" RAOS_INSTALLED="$out/app" RAOSD="$out/app/bin/raosd"
    export RAOS_MCP="$out/app/bin/raos-mcp" ATTEST_CLI="$out/app/bin/attest-cli"
    export FLOW_TEST_NATIVE=1 FLOW_TEST_PATCHLAB="$out/app/bin/patchlab" MUX_ARCHIVE="$RAOS_MUX_ARCHIVE"
    declare -A minimum=([tests]=158 [workbench/console]=64 [tools/buildvm]=7 [workbench]=181 [workbench/mcp]=10 [tools/mux]=2 [tests/qualification]=4)
    for suite in tests workbench/console tools/buildvm workbench workbench/mcp tools/mux tests/qualification; do
        python3 -B -m unittest discover -s "$suite" -v >"$out/${suite##*/}.log" 2>&1
        log="$out/${suite##*/}.log"
        awk -v min="${minimum[$suite]}" '/^Ran [0-9]+ tests? in / { count++; n=$2 } END {exit !(count==1 && n>=min)}' "$log"
        case $suite in
            tests) grep -q '^test_checkpoint_views .*skipped ' "$log"; grep -qx 'OK (skipped=1)' "$log" ;;
            tools/buildvm) grep -q '^test_disposable_build .*skipped ' "$log"; grep -qx 'OK (skipped=1)' "$log" ;;
            *) grep -qx 'OK' "$log" ;;
        esac
    done
    node --test --test-reporter=tap workbench/console/*.test.mjs >"$out/node.log" 2>&1
    awk '/^# pass / {count++; n=$3} END {exit !(count==1 && n>=44)}' "$out/node.log"
    grep -qx '# skipped 0' "$out/node.log"
)
python3 -ISB installation.py verify "$out/app" "$ASSETS" "$out/coding.json" "$pin"
if [[ ${2-} == --host-only ]]; then
    printf '%s\n' 'Host checks only. Guest qualification NOT run.'
    exit 0
fi
awk '/^MemAvailable:/ { ok=($2 >= 6291456) } END { exit !ok }' /proc/meminfo
python3 -ISB "$H/pack.py"
python3 -ISB "$H/boot.py" | tee guest.log
python3 -ISB "$H/check_log.py" guest.log
