#!/usr/bin/env bash
set -euo pipefail
[[ $# == 2 ]] || { echo "usage: $0 MILL_REPO NEW_ARCHIVE" >&2; exit 2; }
rev=a7b63faa71126abc0e65f7fdc4551993a956f522
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
GIT_NO_LAZY_FETCH=1 GIT_ALLOW_PROTOCOL='' git -C "$1" --no-replace-objects archive --prefix=mill/ "$rev" \
    Cargo.toml LICENSE-APACHE LICENSE-MIT crates/foundation/rusty_libc/{Cargo.toml,src,LICENSE-APACHE,LICENSE-MIT} \
    crates/libs/storage/rusty_fuse/crates/{rusty_fuse,rusty_fuse_linux,rusty_fuse_passthrough} \
    | tar -xf - -C "$work"
LC_ALL=C tar --sort=name --format=gnu --mtime=@0 --owner=0 --group=0 \
    --numeric-owner --mode='u=rwX,go=rX' -C "$work" -cf "$work/sources.tar" mill
[[ ! -e $2 && ! -L $2 ]] || { echo 'need a new archive' >&2; exit 1; }
set -C
cat "$work/sources.tar" > "$2"
sha256sum -- "$2"
