#!/usr/bin/env bash
set -euo pipefail
umask 077
[[ $# == 2 && ! -e $2 && ! -L $2 && $(id -u) != 0 ]] || { echo 'usage: build.sh PINNED_TAR NEW_DIRECTORY (non-root)' >&2; exit 2; }
here=$(dirname "$(realpath "$0")")
mkdir -m700 -- "$2"
dest=$(realpath "$2")
cp -- "$1" "$dest/sources.tar"
if [[ $(sha256sum < "$dest/sources.tar") != 'fbee73f6290fc38e8be67d5d178fb5306ce94f1e46a2fd5071d9291f80268432  -' ]]; then
    echo 'mux source checksum mismatch' >&2
    exit 1
fi
mkdir "$dest"/{mill,consumer,cargo-home,bin}
tar xf "$dest/sources.tar" -C "$dest/mill"
cp -R "$here"/{Cargo.toml,Cargo.lock,src} "$dest/consumer/"
cd "$dest/consumer"
export CARGO_HOME="$dest/cargo-home" CARGO_TARGET_DIR="$dest/target" RUSTUP_AUTO_INSTALL=0
cargo test --frozen
cargo build --release --frozen
install -m700 "$dest/target/release/raos-mux" "$dest/bin/raos-mux"
cp "$dest"/mill/LICENSE-{APACHE,MIT} "$dest/bin/"
