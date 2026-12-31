#!/bin/sh
set -eu
image=${1:?usage: sh tools/build-kernel.sh OUTPUT.iso [normal|panic]}
case ${2-normal} in
    normal) set -- ;;
    panic) set -- --cfg panic_fixture ;;
    *) echo 'unknown kernel variant' >&2; exit 2 ;;
esac
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/cd"
as --64 kernel/entry.S -o "$work/entry.o"
rustc --edition=2021 --target x86_64-unknown-none -C opt-level=s \
    -C relocation-model=static -C panic=abort -C link-arg="$work/entry.o" \
    -C link-arg=-Tkernel/image.ld "$@" kernel/main.rs -o "$work/kernel.elf"
boot=$work/cd/boot.bin
objcopy -O binary "$work/kernel.elf" "$boot"
# Fixed 64 virtual sectors of 512 bytes. Never truncate the payload.
test "$(wc -c < "$boot")" -le 32768
truncate -s 32768 "$boot"
xorriso -as mkisofs -quiet -o "$image" -b boot.bin -no-emul-boot \
    -boot-load-size 64 "$work/cd"
