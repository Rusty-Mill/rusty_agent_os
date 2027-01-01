# M1 · standalone ELF launch probe

This is a networkless x86-64 QEMU test for a trusted, separately built Rust
application. It is not a general ELF runtime or a sandbox for arbitrary code.
Do not run the guest executable on the host. Use the supplied fixture.

## Run the prebuilt probe

With Python 3 and `qemu-system-x86_64` on PATH, unpack the archive and run
from its root as an unprivileged user:

```sh
umask 077
out=$(mktemp -d)
python3 -B tests/loader.py m1-loader.iso app.elf "$out/results"
```

The probe starts fresh single-CPU TCG guests with no NIC and a read-only CD.
It keeps interrupt traces and test inputs in the new results directory.
A failed assertion or timeout returns a nonzero exit status.

## Rebuild from the source tree

Use the [K0 toolchain](k0.md), including the offline Rust `x86_64-unknown-none`
target. The default boot image and the [ordinary M1 test](m1.md) do not
accept external programs. The two build commands are independent.

```sh
umask 077
out=$(mktemp -d)
sh tools/build-kernel.sh "$out/m1-loader.iso" m1-loader
sh tools/build-app.sh "$out/app.elf"
python3 -B tests/loader.py "$out/m1-loader.iso" "$out/app.elf" "$out/results"
```

## Authority and scope

The trusted VM owner supplies the exact six-byte `Launch` profile and one
`opt/raos/app` file through QEMU fw_cfg. This is boot configuration, not
signature verification. The loader snapshots up to 12 KiB in reserved
supervisor memory at 0x10000. The caller cannot change the snapshot or pass
an address, path, or executable bytes through IPC. Missing or Worker profiles
do not enable launch; an invalid profile enters status-only Recovery.

The peer submits a scalar seed via INT 81h (0xd00 + byte). Only the peer can
launch. Revocation (0x500) prevents a later start. The peer waits for the
running app; this is not mid-execution cancellation. A valid app gets three
charged frames: RX code, RW/NX data, and a fresh RW/NX stack. An exit, handled
fault or eight-tick timeout returns control to the peer and retires the frames.
The app cannot launch another job, use serial or extend its allocation. It
returns a byte via 0x700 + byte. Unhandled CPU exceptions may stop the VM.

## Accepted layout

Only little-endian ELF64 System V AMD64 ET_EXEC version 1, 64-byte ELF header,
entry 0xd000, two 56-byte PT_LOAD headers at offset 64, 4096-byte alignment:

| Segment | File offset | Virtual and physical header address | Flags |
| --- | ---: | ---: | --- |
| Code | 4096 | 0xd000 | R-X |
| Data | 8192 | 0x35000 | RW- |

Each segment has 1 to 4096 file bytes, no more than its memory size of at
most one page. The kernel chooses actual physical frames. It clears pages
before copying, leaving BSS and padding zero. Section tables are not used;
no interpreter, dynamic linking, relocations, filesystem or standard ABI.
D25: reuse the existing freestanding Rust linker, bounded fw_cfg directory
reader, M1 frame pool, scheduler and Recovery harness. The ecosystem inventory
does not establish a freestanding ELF loader for this restricted layout.

## Evidence

The probe repeats launch after mutating initialized data and BSS, checks RX
and NX fault addresses and codes, nested launch refusal, timeout, denied
allocation, frame accounting and revoked replay. Changing the packaged data
word changes the response with the same ISO. Separate negative boots exercise
malformed headers, size limits, absent input, authority and Recovery.
