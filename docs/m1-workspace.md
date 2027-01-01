# Native M1 · private workspaces

This opt-in QEMU image adds three-component paths, persistent file handles,
incremental I/O and a dynamic block pool. Use Linux with Python 3 and QEMU
x86-64. Use only new disposable virtual disks, never secrets or real devices.
Each CLI command boots a new guest. The `WSP1` disk does not replace the
[flat FILE image](m1-files.md); that image retains copy, rename and sharing.
Workspaces intentionally have private roots and no share operation.

For booting installed ELF programs from a separate disk format, see [runtime](m1-runtime.md).

## Try the unpacked archive

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
python3 -B tools/make-store.py "$out/work.raw" --workspace
ws() { python3 -B tools/workspace.py --disk "$out/work.raw" "$@"; }
ws mkdir work
ws mkdir work/logs
ws create work/logs/build.txt
h=$(ws open work/logs/build.txt | python3 -c 'import sys,json; print(json.load(sys.stdin)["handle"])')
printf 'Review the build log.\n' > "$out/note"
ws write "$h" 0 "$out/note"
ws read "$h" 0 "$out/result"
cmp "$out/note" "$out/result"
ws list work/logs
ws usage
ws --id 96 list
ws remove work/logs/build.txt
ws usage
```

Paths are relative to the caller's root. Components have 1–12 ASCII characters,
start with an alphanumeric and otherwise allow letters, digits, dot, underscore
and hyphen. `list` without a path lists the root. `remove` accepts a file or
empty directory. There are six entries total, including directories; empty
files cost one entry and zero content blocks. Each file holds up to 3072 bytes.
A write accepts 1–512 bytes from a regular host file, within a single 512-byte
block, at any byte offset up to EOF. To append, use the current byte length.
Reads return up to the next block boundary or EOF and require a new output
path. Split longer transfers at multiples of 512. Each write commits separately.

`usage` reports the caller's entry count, logical bytes and allocated blocks.
`free_blocks` is global and includes one reserved replacement block. Up to
15 of 16 blocks may be live, at most eight per owner. Capacity is visible to
other callers. There is no per-owner metadata reservation. The kernel stamps
identity; the host selects test IDs 83, 96 or 97 and must not reassign them
on an existing volume. A handle identifies an object, not permission to open it.
This is not multi-user host authentication. Do not run two writers at once.

## Reproduce

```sh
umask 077
out=$(mktemp -d)
python3 -B tests/workspace.py . "$out/checks"
# Optional: rebuild with the K0 toolchain (docs/k0.md)
for role in workspace fileprobe; do sh tools/build-app.sh "$out/$role.elf" "$role"; done
sh tools/build-kernel.sh "$out/workspace.iso" m1-workspace
sh tools/build-kernel.sh "$out/workspace-cut.iso" m1-workspace-cut
python3 -B tests/workspace.py "$out" "$out/rebuilt"
```

Tests corrupt their own exclusively created disk. The test-only cut ISO halts
after the new content block is flushed but before committing its mapping.
The CLI reuses the FILE probe and QEMU trace transport, not host lookups of
guest files. D25: reuse M1's IDE driver, fixed IPC window and directory gates;
no host filesystem adapter or additional runtime is linked into the guest.

## Recovery model

The 16 KiB RAOSWSP1 disk uses sector 0 for its label and 1–4 for alternating
paired directory snapshots. Each contains six 12-word entries and a generation
high water mark. An entry stores a name, generation, owner/parent/length,
six packed block indices and six CRCs. Sectors 5–20 hold the shared content
pool. Allocation is derived from the committed map; no separate free list can
leak an uncommitted reservation. Writers select an unused block, preserve
untouched bytes, flush and verify data, then commit the new directory. Readers
verify payload checksums. Mount rejects aliases, cycles, duplicate names within
a parent, missing or foreign parents, excess allocations and invalid data.

Sector 21 is a separate CRC-checked generation counter. Creation reserves,
flushes and verifies a fresh number before publishing the entry. Gaps are safe;
wrap is refused. A damaged counter prevents mounting. Falling back to an older
directory can restore deleted files or older bytes, but does not recycle the
lost creation's handle for another file while the counter is intact. This is
not protection against replacing or replaying an entire disk. Deletion is not
secure erasure. Inspect state after an uncertain outcome. These tests model
specific interruption points under QEMU, not hardware power-loss guarantees.
