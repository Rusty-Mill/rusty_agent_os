# M1 · disk-installed native applications

`m1-runtime` is an opt-in, single-CPU QEMU prototype. The boot CD supplies
the kernel and supervisor. The virtual disk supplies the application table,
four ELF executables and private workspace. Only `Launch` is provided via
fw_cfg; no host executable or directory arguments are needed at boot.

For a separate native task queue see [agent execution](m1-agents.md).

## Run the unpacked package

Use Linux with Python 3 and QEMU x86-64, as an unprivileged user. Use only
new disposable regular files, never physical devices, real data or secrets.

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
python3 -B tools/install-runtime.py "$out/system.raw"
app() { python3 -B tools/runtime.py --disk "$out/system.raw" "$@"; }
app list
app 'start 41' 'run 83 72' 'restart 41' 'run 83 0' 'stop 41'
app 'start 41' 'run 83 0'
app 'run 96 19' 'run 97 19'
```

Each `app` invocation boots a fresh virtual machine. Quoted commands within
one invocation share a supervisor. `run` waits for normal exit. `start`
returns an admission receipt (`H`), not a health check. `status ID` returns
state and current generation. `stop ID` requests cancellation; `restart ID`
starts a fresh generation, stopping a running instance first. `revoke ID`
denies later starts for this boot. The guest enforces generation checks;
process handles are not valid across reboots. Do not use simultaneous writers.

| ID | Installed role | Authority |
| --- | --- | --- |
| 41 | FILE workspace service | Sole storage provider, grant 4 |
| 83 | Journal | FILE client unless denied at installation |
| 96 | Primary test program | No file access |
| 97 | Companion test program | No file access |

Start FILE before Journal. Journal reads `note` in its own workspace. A
nonzero seed writes one byte and returns the previous value; zero reads
without writing. On a new installation the first result is 0, then 72 on
both reads in this example. A denied lookup returns 254. This is a demo,
not a general journal. The two independent test programs use the existing
[M1 loader probes](m1-loader.md); use ordinary seeds 1–200.

The installer runs **offline on the host**. It refuses existing paths.
`--no-workspace` removes the client grant. `--journal PATH` lets the owner
provide a compatible fixed-layout ELF for slot 83 when creating a new disk.
The installer and kernel validate the fixed ELF structure, not the code's
intent. Use only trusted binaries. For offline updates to slot 83 on an existing disk, see
[package management](m1-packages.md). There is no in-guest installer,
code signature, authenticated boot or protection against a malicious host.

## Run checks and rebuild

```sh
umask 077
out=$(mktemp -d)
python3 -B tests/runtime.py . "$out/checks"
# Optional rebuild with the K0 toolchain:
sh tools/build-kernel.sh "$out/runtime.iso" m1-runtime
sh tools/build-app.sh "$out/app.elf" primary
for role in workspace journal companion; do
  sh tools/build-app.sh "$out/$role.elf" "$role"
done
python3 -B tests/runtime.py "$out" "$out/rebuilt"
```

Tests create, mutate and corrupt only their own test volumes. The controls
use the existing [directory protocol](m1-directory.md), plus `M,id,0` for
discovery: reply `M` and a byte with tick limit in bits 0–3, FILE access
in bit 4 and provider role in bit 7. Application budgets are 1–8 CPU ticks.

## Format and failure boundaries

D25: reuse M1's bounded IDE transfers, strict ELF loader, supervisor,
[workspace](m1-workspace.md) and private frames. No dynamic linker or new
host filesystem dependency. A 224-sector `RAOSRUN1` image uses 0–21 for the
label and workspace, 22–23 for duplicate `RUN1` catalogs, 24–31 reserved,
and 32–127 / 128–223 for mirrored executable banks. Each catalog contains
36 bytes of directory records, then four little-endian length/CRC-32 pairs,
a version and removal flag at bytes 68–75, zero padding and a CRC-32 at byte 508. Each executable CRC covers its full
12 KiB zero-padded slot. The kernel reads into four reserved boot snapshots,
checks each image and validates workspace state before publishing any binding.
No application can select a catalog or executable sector through the file API.

A checksum mismatch can use the other copy; fallback does not repair the
source disk. Conflicting valid catalogs, malformed policy, an unparseable
ELF, two unusable copies, transport failure or a failed mount prevent launch.
An invalid boot profile or failed installed Launch enters [status-only Recovery](m2.md#m24--offline-recovery). CRC detects
accidental damage, not intentional replacement. This is an emulator test,
not a physical disk or power-loss guarantee.
