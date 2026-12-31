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
