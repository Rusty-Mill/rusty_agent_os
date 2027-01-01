#!/bin/sh
set -eu
image=${1:?usage: sh tools/build-kernel.sh OUTPUT.iso [worker|m1|m1-pressure|m1-loader|m1-registry|m1-pair-pressure|m1-directory|m1-directory-pressure|m1-store|m1-store-cut|m1-objects|m1-objects-cut|m1-files|m1-files-cut|m1-workspace|m1-workspace-cut|m1-runtime|m1-agents|normal|panic] [reserved|copied|committed]}
profile_name=${2-worker}
image_cut=${3-}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/cd"
case ${2-worker} in
    worker|m1|m1-pressure|m1-loader|m1-registry|m1-pair-pressure|m1-directory|m1-directory-pressure|m1-store|m1-store-cut|m1-objects|m1-objects-cut|m1-files|m1-files-cut|m1-workspace|m1-workspace-cut|m1-runtime|m1-agents)
        variant=${2-worker}
        agents=no
        if [ "$variant" = m1-agents ]; then agents=yes; variant=m1-runtime; fi
        runtime=no
        if [ "$variant" = m1-runtime ]; then runtime=yes; variant=m1-workspace; fi
        workspace_mode=no
        if [ "${variant%-cut}" = m1-workspace ]; then
            workspace_mode=yes
            variant=m1-files${variant#m1-workspace}
        fi
        file_mode=no
        if [ "${variant%-cut}" = m1-files ]; then
            file_mode=yes
            variant=m1-objects${variant#m1-files}
        fi
        object_mode=no
        if [ "${variant%-cut}" = m1-objects ]; then
            object_mode=yes
            variant=m1-store${variant#m1-objects}
        fi
        if [ "$variant" != worker ]; then
            for job in alpha beta; do
                rustc --cfg "$job" --edition=2021 --target x86_64-unknown-none \
                    -C opt-level=z -C lto=fat -C codegen-units=1 \
                    -C relocation-model=static -C panic=abort -C link-arg=-Tuserspace/worker.ld \
                    userspace/job.rs -o "$work/$job.elf"
                objcopy -O binary "$work/$job.elf" "$work/$job.bin"
            done
            set -- --cfg m1
            if [ "$agents" = yes ]; then set -- "$@" --cfg agents; fi
            if [ "$runtime" = yes ]; then set -- "$@" --cfg runtime; fi
            if [ "$workspace_mode" = yes ]; then set -- "$@" --cfg workspace; fi
            if [ "$file_mode" = yes ]; then set -- "$@" --cfg files; fi
            if [ "$object_mode" = yes ]; then set -- "$@" --cfg objects; fi
            case $variant in
                m1-registry|m1-pair-pressure|m1-directory|m1-directory-pressure|m1-store|m1-store-cut) set -- "$@" --cfg loader --cfg registry ;;
            esac
            if [ "${variant%-pressure}" = m1-directory ] || [ "${variant%-cut}" = m1-store ]; then set -- "$@" --cfg directory; fi
            if [ "${variant%-cut}" = m1-store ]; then set -- "$@" --cfg storage; fi
            if [ "$variant" = m1-store-cut ]; then set -- "$@" --cfg storage_cut; fi
            if [ "$variant" = m1-directory-pressure ]; then set -- "$@" --cfg directory_pressure; fi
            if [ "$variant" = m1-pair-pressure ]; then set -- "$@" --cfg pair_pressure; fi
            if [ "$variant" = m1-loader ]; then set -- "$@" --cfg loader; fi
            if [ "$variant" = m1-pressure ]; then set -- "$@" --cfg pressure; fi
        else
            set --
        fi
        rustc "$@" --edition=2021 --target x86_64-unknown-none -C opt-level=s \
            -C relocation-model=static -C panic=abort -C link-arg=-Tuserspace/worker.ld \
            userspace/worker.rs -o "$work/worker.elf"
        objcopy -O binary "$work/worker.elf" "$work/worker.bin"
        # Resolve .incbin in the private build directory, not the checkout.
        root=$PWD
        (cd "$work"
         if [ "$#" -gt 0 ]; then set -- --defsym m1=1; fi
         if [ "$agents" = yes ]; then set -- "$@" --defsym agents=1; fi
         # This loader-only profile never dispatches built-in job images.
         if [ "$workspace_mode" = yes ] && [ "$runtime" = no ]; then set -- "$@" --defsym history=1; fi
         case $variant in
             m1-registry|m1-pair-pressure|m1-directory|m1-directory-pressure|m1-store|m1-store-cut) set -- "$@" --defsym registry=1 ;;
         esac
         if [ "${variant%-pressure}" = m1-directory ] || [ "${variant%-cut}" = m1-store ]; then set -- "$@" --defsym directory=1; fi
         as --64 --defsym worker=1 "$@" -I "$root" "$root/kernel/entry.S" -o entry.o)
        # Storage adds a bounded PIO driver within the original boot limit.
        if [ "${variant%-cut}" = m1-store ]; then
            set -- "$@" -C opt-level=z -C lto=fat -C codegen-units=1
        fi
        set -- --cfg worker "$@" ;;
    normal|panic)
        as --64 kernel/entry.S -o "$work/entry.o"
        if [ "$2" = panic ]; then set -- --cfg panic_fixture; else set --; fi ;;
    *) echo 'unknown kernel variant' >&2; exit 2 ;;
esac
# Optional explicit qualification builds; no runtime cut selector.
case $image_cut in
    '') ;;
    reserved|copied|committed)
        test "$profile_name" = m1-workspace || exit 2
        set -- "$@" --cfg "restore_cut=\"$image_cut\"" ;;
    *) exit 2 ;;
esac
rustc --edition=2021 --target x86_64-unknown-none -C opt-level=s \
    -C relocation-model=static -C panic=abort -C link-arg="$work/entry.o" \
    -C link-arg=-Tkernel/image.ld "$@" kernel/main.rs -o "$work/kernel.elf"
boot=$work/cd/boot.bin
objcopy -O binary "$work/kernel.elf" "$boot"
# Fixed 64 virtual sectors of 512 bytes. Never truncate the payload.
test "$(wc -c < "$boot")" -le 32768
truncate -s 32768 "$boot"
set --
if [ "${RAOS_FIXED_ISO:-0}" = 1 ]; then
    # Fixed metadata only for offline blueprint builds, never a guest clock.
    set -- --modification-date=2000010100000000 --set_all_file_dates 2000010100000000
fi
xorriso -as mkisofs -quiet "$@" -o "$image" -b boot.bin -no-emul-boot \
    -boot-load-size 64 "$work/cd"
