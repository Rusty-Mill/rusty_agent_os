# M1 · named binary objects

`OBJS` is a userspace service in a separate opt-in four-process image.
It stores four objects, up to two per owner. Each has a two-letter uppercase
name, a 0–16 byte binary value and at most one previous version. This is a
bounded proof of concept, **not** a filesystem or secure storage for real data.
Use only new disposable files on Linux with Python 3 and QEMU x86-64.

For longer names and multi-sector contents use the separate [FILE image](m1-files.md).

## Try it from the unpacked package

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
python3 tools/make-store.py "$out/demo.raw" --objects
obj() { python3 tools/object-client.py --disk "$out/demo.raw" "$@"; }
obj create NT 00ff4142
obj share NT 96
obj --id 96 read NT
obj update NT 1234
obj previous NT
obj revoke NT
obj --id 96 read NT   # expected: denied (nonzero exit)
obj capacity
obj delete NT
obj capacity
```

Each command boots a fresh guest. The launcher embeds a small command list
in the probe ELF, checks the client exit and extracts tagged provider replies
from the QEMU interrupt trace. It does not look up object values in the raw
file. The factory opens only new files. Never attach a physical disk. Use one
launcher at a time. The selectable IDs (83, 96 and 97) are test identities,
not host authentication. The owner of the host can impersonate any ID.

## Acceptance and offline build

```sh
python3 -B tests/directory.py objects.iso objects.elf probe.elf "$out/checks" \
  --objects --store "$out/test.raw" --cut objects-cut.iso
```

The test deliberately corrupts an exclusively created scratch volume. Do not
reuse the demo path. The cut ISO is a test-only halt after flushing data and
before writing a commit. The [K0 build environment](k0.md) can rebuild:

```sh
umask 077
out=$(mktemp -d)
sh tools/build-app.sh "$out/objects.elf" objects
sh tools/build-app.sh "$out/probe.elf" probe
sh tools/build-kernel.sh "$out/objects.iso" m1-objects
sh tools/build-kernel.sh "$out/objects-cut.iso" m1-objects-cut
python3 -B tests/directory.py "$out/objects.iso" "$out/objects.elf" "$out/probe.elf" \
  "$out/checks" --objects --store "$out/new.raw" --cut "$out/objects-cut.iso"
```

## Identity and operations

The `OBJ1` manifest follows the [live directory](m1-directory.md) layout.
Only the OBJS provider gets grant 3. The clients have directory access to
OBJS and no checkpoint access. Sender ID and generation are taken from the
kernel-delivered request. The stable owner is the boot binding ID, so the
boot owner must never reassign existing IDs to unrelated code on this disk.
A draft belongs to one generation. A new begin replaces that process's draft.
A successful update retains only the immediately preceding value. A delete
removes both versions from the active directory and releases quota; it is
not secure erasure. Only the owner can modify, share or inspect history.
One optional reader can see the current value including subsequent updates.
The global namespace and free count are not secret.

Requests carry four bytes: opcode, two name bytes, argument. All unused
fields must be zero unless indicated. Replies are 32-bit words.

| Opcode | Request and response |
| --- | --- |
| 1 / 2 | Begin create / update, argument = length. Returns zero. |
| 3 | Next three bytes of data, zero-pad final chunk. Returns zero. |
| 4 | Commit completed draft. Returns new content revision. |
| 5 | Capacity: free slots in bits 15–8, remaining owner quota in 7–0. |
| 6 / 7 | Current / previous byte at argument offset. |
| 8 | Replace read grant with argument ID; zero revokes. |
| 9 | Delete both versions. |
| 10 / 11 | Current / previous revision shifted left eight bits, plus length. |

Errors `fffffff1`–`fffffff8` mean bad argument, denied, missing, exists,
owner quota, full, conflict and storage failure. The 24-bit content counter
is shared across objects; it refuses wrap. It is not an anti-rollback counter.

## Disk and recovery limits

D25: reuse the [M1 IDE driver and paired snapshots](m1-storage.md), not a
host FUSE or database dependency. The `RAOSOBJ1` label is incompatible with
`RAOSVOL1`. The 8 KiB disk stores one directory in sectors 1–2 or 3–4. Each
snapshot has 45 little-endian words after its header: a content counter, then
four records of eleven words (name, owner and reader packed in one word;
current revision/length plus four data words; previous revision/length plus
four data words). The provider reads with C, stages all words in order with
D and commits with E. Interrupted transfers do not publish partial images.

Mount chooses the latest structurally valid matching data and commit pair.
With only one valid pair, shared readers are cleared in memory, even if the
surviving copy predates a revocation. The next commit saves this restriction.
Both copies invalid means refusal, not formatting. Recovery is whole-volume:
rollback can restore older owner data, names and deletions. There is no
protection against malicious image replacement, no encryption, no hardware
power-loss guarantee and no atomicity with the separate LOGS/CONF volume.
