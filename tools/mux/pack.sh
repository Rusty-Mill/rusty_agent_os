#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $# == 2 && ! -e $2 && ! -L $2 ]] || { echo 'usage: pack.sh MILL_REPO NEW_TAR' >&2; exit 2; }
rev=a7b63faa71126abc0e65f7fdc4551993a956f522
set -C
GIT_NO_LAZY_FETCH=1 GIT_ALLOW_PROTOCOL='' git -C "$1" --no-replace-objects archive --format=tar "$rev" \
    Cargo.toml LICENSE-MIT LICENSE-APACHE crates/apps/rusty_mux/crates/core \
    crates/foundation/{rusty_uuid,rusty_rand,rusty_libc} > "$2"
sha256sum -- "$2"
