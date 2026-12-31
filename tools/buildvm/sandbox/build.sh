#!/usr/bin/env bash
set -euo pipefail
[[ $# == 2 ]] || { echo "usage: $0 ARCHIVE NEWDIR" >&2; exit 2; }
here=$(dirname "$(realpath "$0")")
pin=af3e0621a052551bc6b0e360da6e4350747f73270e176209613edcbfd7a0b402
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cp -- "$1" "$work/sources.tar"
if [[ $(sha256sum < "$work/sources.tar") != "$pin  -" ]]; then
    echo 'sandbox source checksum mismatch' >&2
    exit 1
fi
[[ ! -e $2 && ! -L $2 ]] || { echo 'need a new output directory' >&2; exit 1; }
tar -xf "$work/sources.tar" -C "$work"
mkdir -p "$work/consumer/src" "$work/cargo"
cp "$here"/Cargo.{toml,lock} "$work/consumer/"
cp "$here/src/main.rs" "$work/consumer/src/"
cat > "$work/cargo/config.toml" <<'EOF'
[source.crates-io]
replace-with = "vendored"
[source.vendored]
directory = "vendor"
EOF
(
    cd "$work/consumer"
    export CARGO_HOME="$work/cargo" RUSTUP_AUTO_INSTALL=0
    cargo build --frozen --release --target-dir "$work/target" --bin sandbox-check
)
mkdir -- "$2"
install -Dm755 "$work/target/release/sandbox-check" "$2/bin/raos-sandbox"
