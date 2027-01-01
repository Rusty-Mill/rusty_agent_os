# Offline Workbench for x86-64 Linux (#2053)

Use a dedicated, **non-root** service account on a trusted VM. An existing
Linux host needs the same trust boundary: no untrusted code, agents or other
users with access to this UID, its processes, terminal, files or pipes. This
is a local demonstration, not shared-host isolation. Use one service at a time.
No system install, service manager, network download or root action is needed.

## Build and verify

Use a trusted checkout, stock x86-64 GNU/Linux Rust and Cargo 1.101.0,
system C linker, Python 3.11+ (stdlib), Bash and GNU tar. Use an absolute,
short, private, executable `TMPDIR` on local storage. First prepare the
[pinned Rusty Mill archive](native-mcp.md#build-and-verify) there from a trusted
local checkout. From the repository root:

```bash
set -euo pipefail
umask 077
build=$(mktemp -d)
archive="$build/workbench-linux-x86_64.tar"
export RAOS_MILL_ARCHIVE="$TMPDIR/source.tar"
python3 -I workbench/package.py --mill-archive "$RAOS_MILL_ARCHIVE" "$archive"
sha256sum "$archive"
python3 -B workbench/test_package.py -v
```

`--mill-archive` overrides `RAOS_MILL_ARCHIVE`. Missing or mismatched input
fails the build; there is no download or Python-only package. The builder runs
`tools/native-mcp/build.sh` and ships `bin/raos-mcp` plus the upstream
`licenses/LICENSE-APACHE` and `licenses/LICENSE-MIT`, not the source tar.

Each build uses a fresh target beside the output, locked offline Cargo release
and an optimized panic-abort worker. Use a new archive name; publication needs
hard links and refuses overwrite. The test compares two independent builds byte
for byte, checks the payload and modes, then exercises both installations,
restart, stopped backup, removal and restore. Reproduce with identical source,
toolchain, linker, target, build settings and **absolute output directory**.
Cargo hashes external crate paths and compiled diagnostics may contain them.
Build serially: the builder reserves `.raos-native-build` in that directory
and refuses to reuse it. After interruption, check for active builds before
moving any stale reservation aside. Do not use a sensitive path name.
The binaries require a compatible GNU loader, glibc and libgcc_s. Build on a
matching system if necessary. The destination needs no Rust, Node or MCP SDK.
See [execution prerequisites](execution.md) and [run limits](runs.md), including
procfs, seccomp and local storage with hard links and rename exchange.

## Install, start and restart

Transfer only the trusted archive. Compare its SHA-256 against the build result
obtained independently before extracting. Set `archive` to its absolute path.
Use a fresh private Bash session, not a shared or recorded terminal. Use an
absolute owner-controlled home without symlinks or writable-by-others ancestors;
keep the socket path below 108 bytes. Run these blocks in order. `mkdir`
intentionally fails on an existing install. Never unpack over a live prefix.

```bash
set -euo pipefail
set +ax
umask 077
test "$EUID" -ne 0
base="$HOME/wb"
prefix="$base/release"
run="$base/state"
mkdir "$base"
mkdir "$prefix" "$run"
tar -xf "$archive" -C "$prefix"
test "$(stat -c %a "$prefix/bin")" = 700
printf 'request_timeout_ms=1000\n' > "$run/workbench.conf"
mkdir -p "$run/approved/sample"
printf 'original\n' > "$run/approved/sample/note"
```

`bin/raosd` is both CLI and daemon. Keep `bin/raos-edit` beside it. Keep
configuration, approvals, workspaces and journal **outside** the release.
For an existing stopped instance, set the three paths above and skip creation.
Use a new random owner key per start, only in shell memory and private pipes.
Keep this controller alive until stopped; restart invalidates all agent grants.

```bash
unset owner_key
manage() { printf '%s\n' "$owner_key" | "$prefix/bin/raosd" "$1" "$run" "${@:2}"; }
start() {
  owner_key=$(python3 -I -c 'import secrets; print(secrets.token_hex(32))')
  coproc SERVICE { manage serve; }
  pid=$SERVICE_PID
  read -r ready <&"${SERVICE[0]}"
  test "$ready" = ready
  manage status  # running
}
stop() {
  manage stop
  wait "$pid"
  test ! -e "$run/control.sock"
  unset owner_key
}
start
row=$(manage create sample)
read -r kind id head source <<< "$row"
receipt=$(manage snapshot "$id" "$head")
stop
start
test "$(manage inspect "$id")" = "$row"
test "$(manage history "$id")" = "$receipt"
```

While running, launch the [console](../../workbench/console/README.md) via
`printf '%s\n' "$owner_key" | python3 -I -S "$prefix/console/serve.py" "$run"`
in the controller (foreground; Ctrl-C to close). Only use the displayed loopback
address and code locally. Never forward, share or log them. The trusted
[MCP host](../../workbench/mcp/README.md) uses stdio with argv
`"$prefix/bin/raos-mcp" "$prefix/bin/raosd" "$run" "$agent_key_file"`.
Startup failure is fatal. For an explicit [Python rollback](../../workbench/mcp/README.md#host-launch),
close the client, reconcile outstanding jobs and rotate the grant first.
Supply a fresh 0600 [limited grant file](runs.md) outside the release, state,
workspaces and backups. Never give the adapter the owner key. Revoke and
remove the file after use. Keep all credentials out of arguments and logs.

## Stopped backup, restore and removal

Finish jobs, close clients and editors, then stop cleanly. After abnormal exit
follow the [service recovery notes](../../README.md#workbench--local-service-2041);
do not back up live state, discard audit records or bypass quarantine. Store the
whole state as sensitive data, with its matching release archive and checksum.
A backup cannot preserve later events. Restore into a fresh directory on the
same trusted account; never merge into an existing store.

```bash
stop
backup=$(mktemp "$base/backup.XXXXXXXX")
tar -cf "$backup" -C "$run" .
run="$base/restored"
mkdir "$run"
tar -xpf "$backup" -C "$run"
start
test "$(manage inspect "$id")" = "$row"
test "$(manage history "$id")" = "$receipt"
stop
```

To rehearse a candidate, build from its own trusted checkout to a **new** output
and repeat installation with `base="$HOME/wb-trial"` in a fresh controller.
Use fresh sample data, keys and state. Never point candidate code at the live
store or overwrite release binaries. Paths prevent accidents, not malicious
access by the same UID; use a separate disposable VM for untrusted builds.

To uninstall after confirmed stop, verify the exact prefix, then remove only
that release (`rm -r -- "$HOME/wb/release"` for the example). State, restored
copy and backup survive; retain them under the owner's data policy. Reinstall
into a fresh prefix and select **one** stopped state directory to resume.

## 0.8 supervised coding preview (opt-in)

Use the full [desktop build inputs](desktop.md) and a fresh private directory.
The default and desktop-only packages do not include the coding preview.

```bash
set -euo pipefail
umask 077
private=$(mktemp -d)
python3 -IB workbench/package.py "$private/coding.tar" --coding \
  --mill-archive "$RAOS_MILL_ARCHIVE" --mux-archive "$RAOS_MUX_ARCHIVE" \
  --attest-cli "$ATTEST_CLI"
mkdir -m700 "$private/app"
tar -xf "$private/coding.tar" -C "$private/app"
app="$private/app"
python3 -ISB "$app/tools/flow/start.py" --help
python3 -ISB "$app/tools/flow/coding_history.py" --help
```

Run the [owner flow](flow.md) using the installed `tools/flow/start.py`,
`--raosd "$app/bin/raosd"`, `--patchlab "$app/bin/patchlab"` and
`--attest-cli "$app/bin/attest-cli"`. Use that same daemon for the private
service. Keep all sessions, service state, scratch and evidence outside the
installation. The coding entry point is separate from the desktop launcher.
The archive includes the BuildVM runner, **not** the pinned VM assets, Rust
sysroot, system libraries, QEMU, provider CLIs or credentials. Provision and
verify those independently before use. Never run the proposed code on the
host when guest prerequisites are unavailable.

### Before sending a coding request

Run the same local BuildVM input check without a session, owner key, provider
or guest boot. Use absolute paths and the trusted runtime environment:

```bash
python3 -ISB "$app/tools/buildvm/run.py" "$ASSETS" "$SCRATCH" --check-only
```

Coding mode checks the daemon and Patchlab executables and runs this check
before reading the owner key and again after `SEND`, before invoking the CLI.
A second-check failure closes the grant. Fix the named prerequisite and start a
fresh session; never replay a request with an uncertain outcome. `BUILD` still
requires separate consent and the runner checks the inputs again at build time.

The check validates the kernel and base image against built-in pins, compares
the sandbox helper with the owner-provisioned checksum, and checks private
scratch, QEMU, cpio, Rust toolchain files and guest runtime inputs. It does not
authenticate the helper and checksum together, prove that QEMU can boot, check
provider access, or reserve resources. Keep the trusted inputs immutable.

### Verify an installed coding runtime independently

Use `workbench/installation.py` from a separately trusted checkout or read-only
owner location, **not** from the installation being inspected. With Python 3.11+
use `-ISB` to isolate imports and prevent bytecode writes. During the trusted
build, take `SANDBOX_SHA256` from a separately verified supervisor build, not
from the runtime assets. Generate a manifest from the trusted archive:

```bash
verify=/absolute/trusted/workbench/installation.py
manifest="$private/coding.json"
python3 -ISB "$verify" create "$private/coding.tar" "$SANDBOX_SHA256" > "$manifest"
sha256sum "$manifest"
```

Record that digest independently of the installation and manifest, then supply
it as `PIN` on the owner machine. Never derive `PIN` from the file being checked.
Use a fresh private install with absolute canonical paths. Verify before starting
the daemon, then replace `python3 -ISB .../start.py` in the coding command with:

```bash
python3 -ISB "$verify" verify "$app" "$ASSETS" "$manifest" "$PIN"
python3 -ISB "$verify" start "$app" "$ASSETS" "$manifest" "$PIN" --help
```

For the actual start, replace `--help` with the owner flow arguments (including
`--assets "$ASSETS"`, the installed daemon, Patchlab and optional Attest paths).
The launcher checks before loading installed code and repeats the check before
owner input, dispatch and approved build using the pinned manifest held in memory.
It checks the exact archive tree, private modes, ownership, file lengths and
hashes, rejects links, and independently checks the sandbox binary. Direct
`start.py` invocation does **not** enforce the external manifest. Provider CLIs,
QEMU, system dependencies and Rust remain operator-trusted. This is a snapshot
check, not a signature or a lock against concurrent writers. Keep the app and
assets immutable during use. On failure, inspect private state before any retry.

### Verified daemon startup

Use the trusted external launcher, original build manifest and independently
recorded `PIN` above. In the private owner process, replace the direct
`raosd serve` command with the following command, retaining the existing
private stdin pipe and readiness handling:

```bash
python3 -ISB "$verify" serve "$app" "$manifest" "$PIN" "$ROOT"
```

`ROOT` must be an absolute, canonical, owner-only (0700) service directory
separate from the install, with private `workbench.conf` (0600). Use a dedicated
non-root Linux account. Supply exactly one owner key line and close the pipe.
Do not use a terminal, regular input file, argument or environment variable.
The launcher checks the installation without consuming stdin, hashes the open
`bin/raosd` file again and executes that same descriptor with an empty environment.
It does not start a child or print a readiness message. Wait for the daemon's
`ready` line and verify status before use. An unsupported descriptor execution
platform fails closed; do not fall back to an unchecked path.

Run this command again for each restart. It checks neither guest assets nor
an already-running service. Keep the installation immutable: holding the daemon
file descriptor prevents a pathname substitution at launch but does not freeze
file contents or subsequent worker loads. Direct `raosd serve` and other
launchers are not covered by this check.

### Checking the running service

The Linux `raosd` client and packaged owner console check the connected Unix
socket before sending credentials or a command. They require the owner UID,
the same running executable (device and inode, not just identical bytes), and
the peer's exclusive service lock on the requested state directory. The console
uses its sibling `bin/raosd`; source test harnesses supply an explicit trusted
binary. These checks require a shared PID namespace and readable Linux `/proc`
peer executable, descriptor and `fdinfo` lock metadata. A mismatch or unavailable
identity fails closed. The client can already have read its private stdin; it
sends no request bytes to a rejected peer.

Keep the matching client and daemon installation together. Stop the old service
using its original client before replacing files, then verify and start the new
installation. Do not remove sockets or retry uncertain changes on a mismatch.
This is not authentication against arbitrary code running as the service UID;
retain the dedicated account, immutable installation and external launcher.

### Verified history and interrupted-promotion inspection

Use the same separately trusted launcher and manifest digest. These readers
check the installed tree, **not** VM assets: the guest is never started. They
select the installed `bin/attest-cli` and, only for daemon queries, `bin/raosd`.
Do not pass executable overrides. Use the package and manifest from the same
build. Keep the private sessions, ledger and reports outside the installation.

```bash
# Completed review: no daemon or owner key. Add --html for a static report.
python3 -ISB "$verify" history "$app" "$manifest" "$PIN" \
  --attest-dir "$ATTEST_DIR" --session "$COMPLETED"

# The following require a running trusted daemon and the owner key from
# private stdin, supplied by the owner process, never as an argument.
python3 -ISB "$verify" history "$app" "$manifest" "$PIN" \
  --attest-dir "$ATTEST_DIR" --html --reconcile --root "$ROOT" \
  --session "$COMPLETED" --session "$INTERRUPTED"
python3 -ISB "$verify" recover "$app" "$manifest" "$PIN" \
  --attest-dir "$ATTEST_DIR" --root "$ROOT" --session "$INTERRUPTED"
```

The launcher verifies before loading the reader. The reader rechecks after
owner input and before releasing a successful result. Save output only on
success; never redirect into an existing report. Recovery only inspects the
recorded decision and daemon state. An unknown result or verification failure
is not permission to repeat the operation. Running the scripts directly does
not enforce the external manifest. See the [flow guide](flow.md) for evidence
requirements and the distinction between committed and current.

### Interrupted package selection (stopped copies only)

`workbench/release_slot.py` and its sibling `installation.py` must be separately
trusted. This is a rehearsal tool, not a live updater. Finish all jobs and
stop the daemon cleanly. Use a new private copy of the data, **never** the
live store. Keep the original stopped backup. Check compatibility separately:
the selector verifies package integrity, not data format or downgrade safety.

Use absolute canonical directories, mode 0700. Under `$TRIAL` keep the stopped
service directory `daemon/` and two preinstalled packages, each under a directory
named by its independently recorded manifest SHA-256. Each has `app/` and
`coding.json`. Keep review sessions and evidence outside the package directories.
`OLD` and `NEW` below are full trusted manifest pins, not tree IDs. Keep all
other writers and launchers stopped, including between inspection and startup.

```bash
# Once only, on a deliberately prepared copy without a current marker:
python3 -ISB "$selector" init "$TRIAL" "$ASSETS" "$OLD"
# Explicit transition from the expected current package:
python3 -ISB "$selector" switch "$TRIAL" "$ASSETS" "$OLD" "$NEW"
# After a lost reply, inspect instead of resubmitting the switch:
selected=$(python3 -ISB "$selector" inspect "$TRIAL" "$ASSETS" "$OLD" "$NEW") || exit 1
```

For an explicitly approved start, use the expected full manifest pin from the
owner's release decision, not a pin learned from `current`. Supply the owner
key via a private pipe on stdin as for the external launcher:

```bash
python3 -ISB "$selector" serve "$TRIAL" "$ASSETS" "$EXPECTED" <&3
```

Here descriptor 3 is the read end of the already prepared private pipe. Use
one pin only. The selector checks the current selection and verifies the package
and sandbox without reading stdin. It keeps a lock on the trial directory across
exec of the verified launcher and daemon, including the wait for private input.
The daemon takes its own service lock. Wait for `ready`, then use the matching
`$TRIAL/$EXPECTED/app/bin/raosd` client with `$TRIAL/daemon`. Stop cleanly
before inspecting or switching. An interrupted start is not permission to retry.
Direct launcher calls and older selectors do not honor this handoff lock; do
not mix entry points. Locks coordinate cooperating processes, not hostile writers.

The selector locks the trial and state directories, refuses a remaining socket,
verifies both packages
on switch, syncs the new marker, replaces `current` by same-directory rename,
and syncs the directory before reporting success. `inspect` verifies the named
package and ignores temporary files. A missing, malformed or untrusted marker
is unresolved: do not initialize over a lost selection, infer a choice from
temporary files, remove a socket or start either service automatically.
A rollback is a separate explicit switch with the pins reversed. Process-kill
checks do not establish durability through machine or storage power loss.

#### Socket present but startup was not confirmed

A missing `ready` does not mean that startup failed. Check the original child
and confirm it has exited and been reaped. If it is still running or its status
is unknown, stop here. Never unlink or replace `control.sock`. Keep other writers
stopped, preserve the original trial and do not retry any interrupted operation.

For an explicitly requested **offline rehearsal copy** only, prepare a fresh,
empty, private `0700` directory outside the trial. Use canonical absolute paths
and a separately trusted expected pin. The command accepts no owner credential:

```bash
python3 -ISB "$selector" copy-state "$TRIAL" "$ASSETS" "$EXPECTED" --destination "$EMPTY"
```

Both source locks must be available. The package and selected pin must match.
The owner-only socket must refuse a nonblocking connection before and after
copying; the probe sends no request. This is a consistency check, not proof of
process death. The command holds the destination lock and checks file contents,
paths and modes against the source before publishing `$EMPTY/daemon`. It skips
only the root control socket and rejects links and special files in the copy.
It does not copy the external evidence ledger, sessions, packages or selection,
start a daemon, or restore grants. Keep all copies private. Check the separate
sessions and evidence, install the independently verified package, and review
the copy before any separate initialization or start with a fresh key.

If interrupted, leave the result for inspection. Never activate `.incomplete-*`,
reuse a nonempty destination or infer success from a directory alone. A matching
copy is not a durable backup or proof of application-level consistency.

#### Storage failures during selection

The selector requires a complete write, syncs and reads back the closed
pending file before rename, then syncs the directory and reads back `current`
before printing a success pin. On a nonzero exit, keep the service stopped.
Inspect only with separately trusted pins; never promote a temporary file.

- Before rename the old marker should remain. A short write or corrupt staged
  marker is not a transition. An incomplete first initialization may have no marker.
- A rename error or a directory sync failure may leave the new marker visible.
  Inspection establishes what can be read **now**, not what reached durable
  storage. Do not retry, assume a rollback, or start a service based solely on
  the visible value after an I/O error. Resolve storage health independently.
- A malformed or untrusted marker blocks inspection and switching. Preserve
  the stopped copy and evidence; use a separately verified recovery copy for
  investigation. Never choose either package simply because its files exist.

These checks cannot detect substitution of one valid independently authorized
pin for another, or prove media durability. Protect the selector directory
against other writers and retain the independently recorded release decision.

### Complete coding recovery rehearsal

Keep `recovery.py`, `release_slot.py` and `installation.py` together in a
separately trusted directory. This opt-in workflow is for an isolated trial
only. It does not change `init` or `copy-state` and never starts the daemon.
It requires a selected, verified package, `daemon/`, `evidence/` and explicitly
named private session directories immediately under `$TRIAL`. Each session
must contain only `proposal.bin` and `review/`. No Inbox may remain. Use the
full independently trusted manifest SHA-256 as `$EXPECTED`.

1. While cleanly stopped, with all writers closed and no control socket,
   list every session to retain. The tool cannot discover omitted sessions.
   Record the printed recovery digest separately from this trial, together
   with the package pin and session list. Repeat after legitimate changes.

   ```bash
   python3 -ISB "$tools/recovery.py" checkpoint "$TRIAL" "$ASSETS" "$EXPECTED" review-a review-b
   ```

2. Only after a later interrupted startup, independently confirm the original
   child exited and was reaped. Keep all writers stopped. Use a new empty
   absolute private 0700 directory outside the trial and the previously
   recorded digest as `$SAVED`. Never generate a replacement from suspect data.

   ```bash
   python3 -ISB "$tools/recovery.py" recover-init "$TRIAL" "$ASSETS" "$EXPECTED" review-a review-b \
       --destination "$EMPTY" --checkpoint "$SAVED"
   ```

The digest covers the package pin and paths, modes and content hashes for the
service, ledger and named sessions. Only the abandoned root socket is excluded.
The tool checks both locks and the socket, copies the verified app and manifest,
checks the copy against the saved digest, verifies completed reviews and
interrupted intents with the installed readers, then checks both inventories
again. It rejects duplicate run IDs and missing referenced workspaces. An
intent does not establish that promotion committed. No daemon key is required.

Success prints the expected pin and publishes `$EMPTY/trial` with its selection
initialized. Review this copy separately before a deliberate fresh-key start.
On failure or lost reply inspect privately; do not reuse the destination,
start a `.incomplete-*` directory, or replay a promotion. The original trial
remains untouched. This checks a stopped snapshot, not physical durability,
live migration, or the correctness of a guest's reported results.

#### Lost recovery confirmation

If `recover-init` exits without confirmation, keep all writers stopped. Do not
run it again. Inspect the original destination **parent**, not the source, its
`trial/` child or a staging directory. Supply the same independently trusted
package pin, session set and saved pre-failure checkpoint:

```bash
python3 -ISB "$tools/recovery.py" inspect "$EMPTY" "$ASSETS" "$EXPECTED" review-a review-b \
    --checkpoint "$SAVED"
```

Exit zero and `published-match` mean that the exact final name `trial/` is
present, its selection, package and sandbox verify, and the stopped service,
ledger and named sessions match the independently retained checkpoint. This
compares bytes and modes against a checkpoint that already verified the reviews;
it does not run installed code, open an owner channel or repeat recovery. It
does not prove which process published the copy, storage durability or that a
start is authorized. A separate decision is still required before startup.

Any other result is unresolved. A busy lock, socket, missing final directory,
extra staging directory, damaged selection or changed data all block a match.
Preserve the private destination for investigation. Do not rename, repair,
start or discard a partial copy based on this result.
