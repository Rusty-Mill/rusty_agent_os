#!/usr/bin/env bash
# Build in a new owner-private directory, not in the source checkout.
set -euo pipefail
umask 077
src=$(cd -- "$(dirname -- "$0")" && pwd -P)
dest=${2:?usage: build.sh PINNED_SOURCE_TAR NEW_DIRECTORY}
test "$(id -u)" != 0
mkdir -m 700 -- "$dest"
dest=$(cd -- "$dest" && pwd -P)
cp -- "$1" "$dest/source.tar"
test "$(sha256sum < "$dest/source.tar" | cut -d' ' -f1)" = a7aa31e45582fc96fb2081795f49dc9f2371cf00e8085ef58ef7f9850e46e763 || { echo 'Wrong Rusty Mill archive' >&2; exit 1; }
mkdir "$dest"/{native-mcp,mill,cargo-home,bin}
cp -R "$src"/{Cargo.toml,Cargo.lock,src} "$dest/native-mcp/"
tar xf "$dest/source.tar" -C "$dest/mill"
cd "$dest/native-mcp"
export CARGO_HOME="$dest/cargo-home" CARGO_TARGET_DIR="$dest/target"
cargo build --locked --offline --release
install -m 700 "$dest/target/release/raos-mcp" "$dest/bin/raos-mcp"
install -m 700 "$dest/target/release/raos-patch-mcp" "$dest/bin/raos-patch-mcp"
cp "$dest"/mill/LICENSE-{APACHE,MIT} "$dest/bin/"