#!/usr/bin/env bash
set -euo pipefail
[[ $# == 2 ]] || { echo "usage: $0 MILL_REPO NEW_ARCHIVE" >&2; exit 2; }
here=$(dirname "$(realpath "$0")")
rev=a7b63faa71126abc0e65f7fdc4551993a956f522
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work/consumer/src"
cp "$here"/Cargo.{toml,lock} "$work/consumer/"
# Cargo needs a target to resolve the manifest; never package the guest consumer.
touch "$work/consumer/src/main.rs"
GIT_NO_LAZY_FETCH=1 GIT_ALLOW_PROTOCOL='' git -C "$1" archive --prefix=mill/ "$rev" \
    Cargo.toml LICENSE-APACHE LICENSE-MIT crates/libs/rusty_sandbox \
    crates/foundation/{rusty_base64,rusty_err,rusty_hex,rusty_libc} \
    crates/platform/rustils/LICENSE crates/platform/rustils/crates/{platform,platform-linux} | tar -xf - -C "$work"
(
    cd "$work/consumer"
    RUSTUP_AUTO_INSTALL=0 cargo vendor -q --frozen --versioned-dirs ../vendor >/dev/null
)
LC_ALL=C tar --sort=name --format=gnu --mtime=@0 --owner=0 --group=0 \
    --numeric-owner --mode='u=rwX,go=rX' -C "$work" -cf "$work/sources.tar" mill vendor
set -C
cat "$work/sources.tar" > "$2"
sha256sum -- "$2"
