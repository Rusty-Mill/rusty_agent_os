# Native M1 · persistent service snapshots

`m1-store` adds opt-in storage to the four-process directory. Run only under
QEMU PC with a new disposable virtual disk. Do **not** attach a physical
drive, an existing disk image or sensitive data. The regular directory ISO and
`LIV1` remain memory-only. The default K0 build has no storage driver.

The [named object volume](m1-objects.md) uses a different disk label and a separate image.

## Run the prebuilt checks

From the unpacked package root on Linux with Python 3 and QEMU x86-64:

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
python3 -B tests/directory.py store.iso logger.elf settings.elf "$out/checks" \
  --system agent.elf --store "$out/test.raw" --cut cut.iso
```

The probe creates a fresh 8192-byte test volume exclusively. It changes and
corrupts that disposable copy during tests. Never point `--store` at a disk
you want to keep. It runs a new QEMU process for each boot, checks serial
results and interrupt traces, and independently decodes sector bytes in
Python. `cut.iso` is a **test-only** kernel that halts after flushing the
inactive data sector, before issuing its commit. It is not a recovery ISO.

## Build offline

Use the [K0 environment](k0.md) from the source or package root:

```sh
umask 077
out=$(mktemp -d)
sh tools/build-kernel.sh "$out/store.iso" m1-store
sh tools/build-kernel.sh "$out/cut.iso" m1-store-cut
for role in logger settings agent; do
  sh tools/build-app.sh "$out/$role.elf" "$role"
done
python3 -B tests/directory.py "$out/store.iso" "$out/logger.elf" "$out/settings.elf" \
  "$out/checks" --system "$out/agent.elf" --store "$out/test.raw" --cut "$out/cut.iso"
```

## Boot and authority

The test supplies a PC primary IDE master (raw disk index 0, write-through)
and a read-only boot CD at index 2. The kernel polls a bounded number of
status reads, transfers one 512-byte sector at a time by PIO and requests a
cache flush after every write. Disk access is synchronous with interrupts
masked. This is a single-CPU emulator prototype, not a general disk driver.

Use profile `Launch` and `examples/write.directory`. The 36-byte manifest
uses `STO1` instead of `LIV1`. In the fourth byte of each record LOGS must
have grant 1, CONF grant 2, all other bindings zero. Both providers are
required. The supervisor announces `STO1 ` and the four IDs on success.
Failed validation leaves the directory unpublished (`DIR1 ` and four zero
bytes); it never formats a disk or silently switches to volatile storage.
The [live commands and service permissions](m1-directory.md) still apply.

The kernel derives the caller from the trap stack and the validated table.
Only the bound providers can use the scalar INT 81h storage operations:
C reads one of four words, D changes a CONF key and E appends a LOGS record.
The selector is bits 33–32 for C and D. Other arguments are confined to the
low 32 bits. No application supplies a port, LBA, pointer or target area.
Success is bit 32 plus optional read data. Denial is 0x300. Uncertain I/O
returns 0x327 and disables further store operations until reboot. The
providers publish a change locally only after successful commit; write
errors return status 4 (LOGS 0x104). Reboot after an I/O error; cached reads
may still reflect the last acknowledged state. The boot owner is trusted to
bind the intended programs. No executable signatures or encryption.

## Disk layout and failure model

| Sector | Meaning |
| --- | --- |
| 0 | `RAOSVOL1` then zero padding |
| 1–2 / 3–4 | LOGS A / B |
| 5–6 / 7–8 | CONF A / B |
| 9–15 | Unused |

Each pair holds a DAT1 sector and an END1 sector. After the four-byte tag,
little-endian u32 words give area, sequence and four values. Bytes 28–507
are zero; bytes 508–511 hold CRC-32 of bytes 0–507. A has odd sequence,
B even. `tools/make-store.py` creates empty A pairs at sequence 1 and
refuses existing paths. LOGS keeps the newest four sender/epoch/event words,
oldest first with leading zero padding. CONF uses zero for absence and bit
16 plus a 16-bit value otherwise. The epoch in a log record is a boot-local
process generation; IDs and generations can repeat across boots.

Write the inactive data sector, flush, write the matching commit, flush,
read back and compare, then acknowledge. Mount selects the highest valid
matching pair **per area**. Sequence exhaustion refuses writes. Invalid
structure or checksums discard that copy. An unreadable device, wrong size,
bad label or an area without a valid pair refuses mount. A completed commit
can survive loss of its reply. A setting change and a log append are not a
transaction. CRC detects accidental corruption, not intentional changes.
Tests cover injected interruption and sector damage under QEMU, not actual
power loss, storage hardware behavior, or a general-purpose filesystem.

D25: the ecosystem inventory lists `rusty_fuse` as a host file view and
`rusty_vmd_sqlite` as a history reference. Neither is a verified freestanding
block driver. This uses the existing directory and scalar gate, without a
Linux filesystem adapter or additional dependencies.
