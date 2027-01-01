# Native M1 · offline packages for application 83

The owner can update, remove and reinstall the Journal binding on an existing
[RUN1 virtual disk](m1-runtime.md). The kernel reads the resulting catalog,
checks executable mirrors, excludes an absent application from discovery and
refuses to launch it. The FILE provider and programs 96/97 remain fixed.

Use Linux, Python 3 and QEMU x86-64 in a private directory on a local filesystem.
Use only disposable images and trusted programs. Shut down the guest before
package management. Never use a real disk, a symlink or a shared image.

## Try the upgrade from the unpacked package

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
cp examples/system.raw "$out/system.raw"
app() { python3 -B tools/runtime.py --disk "$out/system.raw" "$@"; }
pkg() { python3 -B tools/package.py "$@"; }
app 'version 83' 'start 41' 'run 83 72'
pkg plan "$out/system.raw" examples/journal-v2.pkg
pkg apply "$out/system.raw" examples/journal-v2.pkg
app 'version 83' 'start 41' 'run 83 0' 'run 83 91'
app 'start 41' 'run 83 0'
```

Version 1 returns the previous byte after a write. Version 2 returns the new
byte. Both read with seed zero. Expect version 1 and result 0 on a fresh disk,
then version 2, saved byte 72, write acknowledgment 91 and a fresh-boot read
of 91. The original example disk is not modified. `pkg status DISK` checks
the catalogs and executable mirrors offline. `app 'version 83'` asks the
running guest instead. The current ISO also accepts unmodified RUN1 disks;
older ISOs do not support updated catalogs.

## Owner review and removal

`pkg build ELF OUTPUT --version N [--workspace] [--ticks 1..8]` creates a new
package without replacing an existing output. Omitting `--workspace` requests
no FILE access. The default CPU budget is eight ticks. Versions are increasing
positive 32-bit integers, including across removal. A package must fit the
existing fixed ELF contract. The package is not proof of publisher identity.

* `pkg plan DISK PACKAGE` previews a replacement. Check the binary's provenance,
  version, CPU budget and workspace access. `apply` itself authorizes an
  ordinary same-permission upgrade. New code inherits slot 83's identity.
* FILE grant or budget changes, removal and reinstalls require a separate
  acknowledgment. Review the plan and pass its exact `approval` value as
  `--approve VALUE` on `pkg apply DISK PACKAGE` or `pkg remove DISK`.
  Do not automatically pipe plan output into these commands. The digest binds
  the original and proposed disk bytes; a changed workspace invalidates it.
  It is a local confirmation check, not a signature or user authentication.
* `pkg plan DISK` with no package previews removal. Removal clears both on-disk
  executable slots and the grant but retains private data. This is not secure
  erasure. Reinstall only trusted code intended to inherit that workspace.

## Failure model

The installer and updater share ELF validation. RPK1 packages contain a
little-endian version, ID, grant, tick limit and size, the ELF and a CRC-32.
Catalog word 17 records the latest version (zero means legacy v1); word 18
marks removal. A removed slot must have zero length, checksum and grant.
Other slots cannot be removed. The `M` response 0x40 denotes an absent slot;
`P,83,0..3` returns its installed version bytes when present.

D25: reuse the RUN1 format, boot validator, existing runtime console and
workspace. No package installer or raw-disk interface is granted to guest code.
The offline tool requires consistent catalogs and mirrors. It stages a complete
copy beside the original, verifies the staged bytes after fsync, checks that
the original has not changed, replaces the path with one atomic rename, then
syncs the directory. Before rename, interruption leaves the old disk active;
after rename, the new disk is active. A crash may leave a private `.run1-*`
staging file that is never booted automatically. After uncertain errors inspect
status and boot before retrying. The tools use advisory locks; an uncooperative
host can bypass them. Tests kill the updater at both publication boundaries,
not the host machine. There is no power-loss guarantee, automatic rollback
of a faulty but valid program, workspace schema migration or in-guest update.

## Checks and rebuild

```sh
umask 077
out=$(mktemp -d)
python3 -B tests/packages.py . "$out/checks"
# Optional rebuild with the K0 toolchain:
sh tools/build-kernel.sh "$out/runtime.iso" m1-runtime
sh tools/build-app.sh "$out/app.elf" primary
for role in workspace journal journal2 companion; do
  sh tools/build-app.sh "$out/$role.elf" "$role"
done
python3 -B tests/packages.py "$out" "$out/rebuilt"
```
