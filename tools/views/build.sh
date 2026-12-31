#!/usr/bin/env bash
set -euo pipefail
[[ $# == 2 ]] || { echo "usage: $0 ARCHIVE NEWDIR" >&2; exit 2; }
[[ ! -e $2 && ! -L $2 ]] || { echo 'need a new output directory' >&2; exit 1; }
here=$(dirname "$(realpath "$0")")
pin=610ec03d6d2b25bbbb065c410d76c90e1dcf507556c9956084cb70e9e4f83d2d
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cp -- "$1" "$work/sources.tar"
if [[ $(sha256sum < "$work/sources.tar") != "$pin  -" ]]; then
    echo 'view source checksum mismatch' >&2
    exit 1
fi
tar -xf "$work/sources.tar" -C "$work"
mkdir "$work/consumer" "$work/cargo"
cp -R "$here"/Cargo.{toml,lock} "$here/src" "$work/consumer/"
(
    cd "$work/consumer"
    export CARGO_HOME="$work/cargo" RUSTUP_AUTO_INSTALL=0
    cargo build --frozen --release --target-dir "$work/target" --bin raos-view
)
mkdir -- "$2"
install -Dm755 "$work/target/release/raos-view" "$2/bin/raos-view"
