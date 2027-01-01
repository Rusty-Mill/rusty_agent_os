# M1 · a flat file directory

The FILE userspace service supports create, update, read, list, rename, copy,
delete, share and revoke. It runs in the separate `m1-files` image, not in
K0 or the [object store](m1-objects.md). One disposable virtual disk holds
four files, at most two per owner. Each file contains 0–1024 binary bytes.
Names are case-sensitive, start with an ASCII letter or digit and contain
1–20 letters, digits, dots, underscores or hyphens. There are no subdirectories.

See [private workspaces](m1-workspace.md) for separate hierarchical storage.

## Try the unpacked package on Linux

Use Python 3 and QEMU x86-64. Never point these tools at real disks, existing
user data or secrets. Every command starts a new networkless QEMU guest.

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
python3 tools/make-store.py "$out/files.raw" --files
fileop() { python3 tools/file-client.py --disk "$out/files.raw" "$@"; }
printf 'Review the build log.\n' > "$out/note"
fileop create instructions.txt "$out/note"
fileop share instructions.txt 96
fileop --id 96 list
fileop --id 96 read instructions.txt "$out/result"
cmp "$out/note" "$out/result"
fileop copy instructions.txt backup.txt
fileop rename instructions.txt task.txt
fileop revoke task.txt
fileop delete backup.txt
fileop list
```

`update NAME SOURCE` replaces contents. Host read destinations must not exist.
CLI ID 83 is the default; 96 and 97 are other test bindings. Only the owner
can change a file or its single reader, rename it, copy it within the guest
or delete it. A reader can still save the bytes it reads. Copies start private;
renames and updates preserve permissions. Lists show owned and shared entries.
Names are global; collisions can reveal existence. The boot owner controls
all binding IDs and ELFs. Do not reassign IDs to unrelated applications.
These IDs are not an authentication mechanism.

## Run the checks or build offline

```sh
umask 077
out=$(mktemp -d)
python3 -B tests/files.py . "$out/checks"
# Optional: with the K0 toolchain, rebuild from source and retest.
for role in files fileprobe; do sh tools/build-app.sh "$out/$role.elf" "$role"; done
sh tools/build-kernel.sh "$out/files.iso" m1-files
sh tools/build-kernel.sh "$out/files-cut.iso" m1-files-cut
python3 -B tests/files.py "$out" "$out/rebuilt"
```

The test creates and damages a fresh disk. The cut ISO halts after the first
inactive content sector is flushed. It is for tests only. See [K0](k0.md)
for the build environment. The CLI packages a request in the client ELF,
checks serial completion, and extracts the client's received words from
QEMU's interrupt trace. It does not read file data from the host disk image
to satisfy a read. The host sees the trace and controls the machine.

## Design and recovery limits

D25: reuse the [live directory](m1-directory.md), private frames, fixed
ELF loader, IDE driver and [checkpoint format](m1-storage.md). Host FUSE
adapters are not a verified freestanding alternative. The `FIL1` manifest
requires FILE grant 4. Only FILE can invoke the kernel's checkpoint and
content operations. The kernel copies a fixed 1088-byte window at 0x35400
on matched request delivery and successful reply, not an application pointer.
The first 64 bytes hold names and command, followed by two 512-byte sectors.
No general shared-memory API is exposed. The service applies permissions
using the kernel-stamped sender ID, not data in the window.

A 16 KiB RAOSFIL1 image has a label at sector 0 and alternating directory
pairs at 1–2 and 3–4. Sectors 5–20 hold four slots with two banks of two
sectors each. Entries store a zero-padded name, owner, reader, size, bank
and two CRCs. Content writes use the inactive bank and zero unused bytes.
The kernel verifies referenced sectors before publishing a directory pair.
Mount checks each pair and its content, chooses the highest valid sequence
and clears sharing when only one pair survives. Neither valid means refusal.
Rollback is whole-directory: an older state can undo a rename or deletion.
Deletion is not secure erasure. CRC does not authenticate a disk. A missing
reply is not proof of failure; inspect state before retrying. This demonstrates
controlled interruption and corruption recovery in QEMU, not physical power
loss safety, a POSIX filesystem, or concurrency guarantees.
