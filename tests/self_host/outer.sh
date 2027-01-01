#!/bin/bash
set -euo pipefail
owner=$(id -u)
if [[ $owner == 0 || $UID == 0 || $EUID == 0 ]]; then
    printf '%s\n' 'Run as an unprivileged owner' >&2
    exit 2
fi
umask 077
root=$(git rev-parse --show-toplevel)
changes=$(git -C "$root" status --porcelain)
test -z "$changes"
accel=()
if [[ $# == 3 && $3 == --kvm ]]; then
    if [[ ! -c /dev/kvm || ! -r /dev/kvm || ! -w /dev/kvm ]]; then
        printf '%s\n' 'Outer KVM unavailable to this user; no fallback' >&2
        exit 2
    fi
    accel=(--kvm)
elif [[ $# != 2 ]]; then
    printf '%s\n' 'Usage: outer.sh RUN IMAGES [--kvm]' >&2
    exit 2
fi
run=$(realpath -m "$1")
case "$run/" in "$root/"*) exit 2;; esac
mkdir -- "$run"
for f in machine.gz browser.gz; do ln -s "$(realpath -e "$2/$f")" "$run/$f"; done
sha=$(git rev-parse HEAD)
git rev-parse "$sha^{tree}" > "$run/source.tree"
git -C "$root" archive --format=tar "$sha" > "$run/source.tar"
cd "$run"
python3 -ISB "$root/tests/qualification/boot.py" --self-host "${accel[@]}" | tee guest.log
python3 -ISB "$root/tests/self_host/outer.py" check guest.log
