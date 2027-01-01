# rusty_agent_os

A portable, headless Rust operating system for resident and external agents.
The kernel protects resources. Userspace understands agents.

**[Workbench 0.6 quick start](docs/workbench/desktop.md).** Launch the local owner dashboard, register a built-in agent profile, and review a managed edit.

[Workbench 0.9 offline self-hosting rehearsal](docs/workbench/self-hosting.md) · real crate and browser, recording only.

[Workbench 0.8 offline qualification and release checklist](docs/workbench/qualification.md) · `bash tests/qualification/run.sh "$PRIVATE_PARENT/q08"` after provisioning the pinned inputs.

**Workbench bootstrap.** The Linux service has an owner-only management CLI.
Owners can import managed copies, checkpoint, compare, branch, restore and
promote revisions without Git. The [offline Linux package](docs/workbench/package.md)
includes the [fixed edit helper](docs/workbench/runs.md), [native stdio MCP adapter](workbench/mcp/README.md)
and [local owner console](workbench/console/README.md), including an optional
[Rusty Mux run monitor](docs/workbench/mux.md).
Build with `python3 -I workbench/package.py --mill-archive "$RAOS_MILL_ARCHIVE" "$archive"`
using the [pinned Rusty Mill source tar](docs/workbench/native-mcp.md#build-and-verify).
Launch `"$prefix/bin/raos-mcp" "$prefix/bin/raosd" "$run" "$agent_key_file"` over
private pipes. Python is an explicit rollback only, never an automatic retry.
The native kernel is a parallel track, not a prerequisite for Workbench.

## Workbench · local service (#2041)

Use an unprivileged account reserved for the trusted service and its owner on
Linux (prefer a dedicated VM). **Never run agents as this user** or give them
its files, descriptors, processes or owner key. A private directory and a bearer
key are not isolation from arbitrary code running under the same UID. This is
a management example, not the workspace admission protocol or a qualified job host.

Tested on x86-64 Linux with rustc and Cargo 1.101.0, a system C linker, Bash
and Python 3.14 (stdlib; use 3.11+). The daemon alone needs no external crates. From the repository
root, use a short, executable temporary path on a trusted local filesystem.
The following Bash example installs into a fresh user prefix, starts the
foreground daemon, imports an approved sample twice, checkpoints one copy
before and after an edit, restarts with a new key and checks both IDs and
the diff. It then promotes a branch and restores the first checkpoint.
Use a fresh directory for this example:

```bash
(
  set -eu
  set +ax
  umask 077
  prefix=$(mktemp -d)
  run=$(mktemp -d)
  export CARGO_TARGET_DIR="$prefix/target"
  cargo build --offline --locked --release --manifest-path workbench/Cargo.toml
  cargo install --offline --locked --path workbench --root "$prefix"
  daemon="$prefix/bin/raosd"
  printf 'request_timeout_ms=1000\n' > "$run/workbench.conf"
  mkdir -p "$run/approved/sample"
  printf 'original\n' > "$run/approved/sample/note"
  unset owner_key
  manage() { printf '%s\n' "$owner_key" | "$daemon" "$1" "$run" "${@:2}"; }
  launch() {
    owner_key=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
    coproc SERVICE { manage serve; }
    pid=$SERVICE_PID
    read -r ready <&"${SERVICE[0]}"
    test "$ready" = ready
  }
  launch
  manage status  # running
  first=$(manage create sample)
  second=$(manage create sample)
  read -r kind a head rest <<< "$first"
  read -r kind b rest <<< "$second"
  test "$a" != "$b"
  before=$(manage snapshot "$a" "$head")
  read -r kind workspace from rest <<< "$before"
  printf 'edited\n' > "$run/workspaces/$a/tree/note"
  after=$(manage snapshot "$a" "$head")
  read -r kind workspace to rest <<< "$after"
  manage stop    # stopping
  wait "$pid"    # verify exit, not just acknowledgment
  launch
  test "$(manage inspect "$a")" = "$first"
  test "$(manage inspect "$b")" = "$second"
  test "$(manage history "$a")" = "$(printf '%s\n%s' "$before" "$after")"
  test "$(manage diff "$a" "$from" "$to")" = 'M note'
  test "$(<"$run/workspaces/$a/tree/note")" = edited
  fork=$(manage branch "$a" "$to")
  read -r kind child child_head rest <<< "$fork"
  printf 'proposal\n' > "$run/workspaces/$child/tree/note"
  candidate=$(manage snapshot "$child" "$child_head")
  read -r kind workspace rev rest <<< "$candidate"
  accepted=$(manage promote "$a" "$child" "$rev")
  read -r kind workspace new_head rest <<< "$accepted"
  test "$new_head" != "$head"
  test "$(<"$run/workspaces/$a/tree/note")" = proposal
  manage restore "$a" "$new_head" "$from"
  manage evidence "$a"
  test "$(<"$run/workspaces/$a/tree/note")" = original
  test "$(<"$run/workspaces/$child/tree/note")" = proposal
  test "$(<"$run/approved/sample/note")" = original
  cmp "$run/approved/sample/note" "$run/workspaces/$b/tree/note"
  manage list
  manage stop
  wait "$pid"
  printf 'Installation: %s · configuration: %s\n' "$prefix" "$run"
)
```

`raosd serve|status|stop PRIVATE_DIR` reads exactly 64 hex digits, LF and
EOF from stdin. Generate a fresh random key on each launch and use it only
for that instance. Supply it by private pipe, never in arguments, files, logs
or exported variables. Keep tracing off. For a longer run, retain the key in
the trusted controller until stop. No service manager or global install is required.

- Use an absolute, owner-owned 0700 directory without symlinks or `..`.
  Ancestors must belong to root or this account and not be writable by others
  unless sticky. Keep the path stable, with `control.sock` under 108 bytes total.
- `serve` requires a private 0600 regular `workbench.conf` with just
  `request_timeout_ms=1000` (100–5000 ms, optional final LF). Invalid settings
  fail before listening. A duplicate bind fails without removing anything.
  After abnormal exit, verify the daemon is gone and the stale socket belongs
  to that instance before removing just the socket and restarting in place.
- The only listener is `control.sock` (Unix stream, 0600). One request per
  connection: key line, exact `status`, `stop` or workspace request bytes, then
  write half-close. Service replies are LF-terminated `running`, `stopping`,
  `unauthenticated` or `invalid_request`. Frames must be under 128 bytes
  (192 for `snapshot`, `diff`, `branch`, `restore` and `promote`), including key. Oversize or timed-out
  reads are dropped.
  The daemon handles one connection at a time; this is not flood protection.

## Managed copies (#2042)

Use the same owner key on stdin for `raosd create PRIVATE_DIR SOURCE`,
`raosd list PRIVATE_DIR` and `raosd inspect PRIVATE_DIR ID`. Only the daemon
reads or publishes workspace records. Wire commands are `create SOURCE`, `list`
and `inspect ID`. Success returns `workspace ID CURRENT_HEAD SOURCE` lines
(list sorted by ID) followed by `ok` on its own line, which the CLI strips.
The two opaque IDs are 32 lowercase hex digits each. Denials include `forbidden`
and `enforcement_unavailable`. After `commit_unknown`, timeout or disconnect,
check `list` before retrying: every successful create makes a **new** copy.

- Approval is an owner action **before startup**. Populate the dedicated 0700
  `PRIVATE_DIR/approved/` directory only with approved, quiescent project trees.
  Each immediate directory name is a source ID (1–32 ASCII letters, digits,
  `_` or `-`), never a client-supplied path. No registry means no imports.
  Source roots are pinned at startup and rechecked before publication.
- Use x86-64 Linux with `/proc`, one trusted local mount, service-owned entries,
  no group/other writes, links, special files, concurrent writers or submounts.
  The daemon checks for changes during copying; this is not a live filesystem
  snapshot. Allow one open descriptor per entry plus overhead. Limits: 8192
  entries including root, depth 64, 64 MiB of regular file data per import,
  512 workspaces. Lower host limits can refuse an import.
- The daemon reserves `PRIVATE_DIR/workspaces/`, including `.import` for staging
  (discarded on restart). It publishes a private receipt and independent `tree/`
  together by rename. Copies preserve names, bytes and empty directories, not
  permissions or extended metadata. Only the trusted owner may edit files under
  `workspaces/ID/tree/`; never edit the store, receipts or approval policy while
  running. Manual edits do not advance the head. There is no agent
  grant or event API here. Never run imported files as the service user.

## Owner checkpoints (#2043 · Workbench 0.2 history)

Use the same private pipe as above. On the wire omit `raosd` and `PRIVATE_DIR`;
the CLI strips the final `ok` line.

| Command | Result |
| --- | --- |
| `raosd snapshot PRIVATE_DIR ID HEAD` | Save the quiescent managed tree. Supply the head from `inspect`; the checkpoint does not move it. Each save returns `snapshot ID REV HEAD SEQUENCE UNIX_MS`. |
| `raosd history PRIVATE_DIR ID` | List these receipts in commit order, starting at sequence 1. The clock is informational. |
| `raosd diff PRIVATE_DIR ID FROM TO` | Compare two saved `REV` IDs from this workspace, not an import head or the live tree. Empty output means no change. |

`REV` is a fresh opaque 32-digit lowercase hex ID, even for identical trees.
Diff reports `A path`, `D path`, `M path` (bytes or permissions), or
`R old new`. A trailing `/` marks directories, including empty ones. Names
outside ASCII letters, digits, `-._` are escaped bytewise as `%HH`. A unique
removed and added entry with identical content and mode counts as a rename;
an unchanged moved directory includes its children. This infers moves, not
intent: duplicates and edited moves can appear as deletes and adds.

- Finish all edits before saving. The import traversal and limits apply, plus
  255-byte components and 1 MiB total path budget (charge one byte for root,
  then each relative path's raw length plus two). Up to 512 saves per workspace.
  Each stores a full independent copy of names, types, permission bits (0777),
  empty directories and file bytes, not timestamps, ownership, ACLs or xattrs.
  Allow disk space for every save and RAM for both trees plus indexes on diff.
- `workspaces/ID/history/` is service-private. A single writer stages receipt
  and tree together in `.save`, makes it read-only, syncs, rechecks the input,
  renames to `REV` and syncs the directory. Startup discards abandoned stages;
  after `commit_unknown`, timeout or disconnect check history before retrying.
  This is append-only through the service, not protection against the trusted
  UID modifying the store. The interruption test terminates a disposable daemon
  mid-write with a per-process file size limit, not a power-loss simulation.
- **Optional view only:** the [rusty_fuse candidates](docs/ecosystem.md#a-storage-experiment-before-the-kernel-boots)
  could expose a read-only tree pinned to one revision. A merged or document
  view does not commit a tree and its receipt together. Keep publication and
  recovery in the daemon; before adding a mount, test revision pinning across
  renames, stale handles, byte names and empty directories. No mount or FUSE
  dependency was used or tested.

## Branch, restore and promote (#2044 · Workbench 0.2)

Use the owner pipe and ID format above. The first three commands return the
affected `workspace ID CURRENT_HEAD SOURCE` row. No command writes to the
approved source or installs a revision.

| Command | Effect |
| --- | --- |
| `raosd branch PRIVATE_DIR ID REV` | Create a new managed copy at a saved checkpoint, not at the live tree. It has an independent ID, head and empty checkpoint history. |
| `raosd restore PRIVATE_DIR ID HEAD REV` | Replace this copy with its own saved checkpoint. Supply the current head from `inspect`. |
| `raosd promote PRIVATE_DIR PARENT CHILD REV` | Accept the named child checkpoint into its direct managed parent. No merge. Both copies must still match the reviewed revisions. |
| `raosd evidence PRIVATE_DIR ID` | List the branch origin, if any, then successful head changes in commit order. |

Promotion checks the parent's head and complete live tree against the branch
point, and the child's head and live tree against `REV`. This includes unsaved
changes to bytes, names, empty directories and supported permission bits.
Known old heads or mismatches give `stale_revision`, even if a later restore
recreated the same bytes under a new head. Unknown or foreign IDs give
`forbidden`. To try again after a parent change, review a fresh branch.

Restore and promotion **always checkpoint the displaced tree** (including
unsaved on-disk edits) and issue a fresh head. Keep a free checkpoint slot;
if the automatic backup cannot be made, the replacement is refused. Read
`history` to compare or restore the backup. `evidence` reports:

```text
branch CHILD FIRST_HEAD PARENT BASE_HEAD BASE_REV
restore ID OLD_HEAD NEW_HEAD BACKUP_REV ID REV
promote ID OLD_HEAD NEW_HEAD BACKUP_REV CHILD REV
```

Only `tree/` is reconstructed. Service-private `branch`, `change-N` and
checkpoint files are append-only through the daemon. The receipt binds initial
and current heads. Configuration, current owner key and external audit are
not restored. These are local operation receipts, not a grant system or a
protected audit of all requests. Keep credentials out of managed data.

Use quiescent trees, close editors before switching and reopen by path. Reserve
space for a full replacement and backup, memory for up to three images plus
indexes and descriptors for both live trees. The local filesystem must support
hard links and Linux `renameat2(RENAME_EXCHANGE)`. A single writer stages an
entire workspace under `.import`, linking only immutable service records, never
live data. It syncs the new files and directories, rechecks the pinned inputs,
exchanges the two directories atomically and syncs the parent before cleanup.
Restart discards whichever generation is under `.import` before serving. After
`commit_unknown` or lost acknowledgment, restart if needed and check `list`,
`history` and `evidence` before retrying. No concurrent-writer, power-loss or
same-UID tamper resistance is claimed.

Run unit checks and the installed-binary acceptance suite (including unauthorized
requests, unsafe imports, copy independence, restart, diffs, interrupted
saves and restores, stale promotion and socket cleanup):

```sh
cargo test --offline --locked --manifest-path workbench/Cargo.toml
python3 -B workbench/test_service.py -v
```

For the bounded worker and scoped agent grants, see [Workbench runs](docs/workbench/runs.md)
and the [local MCP adapter](workbench/mcp/README.md). The [owner console](workbench/console/README.md)
shows real workspaces and events and supports cancellation and saved-result review.

## Foundation checks

From the repository root on Linux with Python 3.11+:

```sh
python3 -B -m unittest discover -s fixtures/workbench -v
python3 -B -m unittest discover -s tests -v
```

See the [Workbench admission contract](docs/workbench/contracts.md) and
[K0 boot contract and harness instructions](docs/k0.md). Fixture results do not
prove live Linux enforcement or a guest boot.

For a real [freestanding serial boot](docs/k0.md#boot-the-freestanding-kernel-2046),
use disposable x86-64 Linux with Rust (`x86_64-unknown-none`), GNU binutils,
xorriso, QEMU and SeaBIOS. From the repository root:

```sh
out=$(mktemp -d)
python3 -B tests/worker.py "$out/worker"  # build, gate and check ring-3 serial IPC
python3 -B tests/boot.py "$out/boots"     # pre-userspace and panic regressions
```

The default ISO runs one Rust supervisor. Two offline boots must report
`Worker executions=0`; an invalid profile must report only recovery after
an error. The two pre-userspace fixtures must still fail the Worker gate.

| Start here | Question |
| --- | --- |
| [Vision and principles](docs/vision.md) | What should an owner be able to do? |
| [System architecture](docs/architecture.md) | Where does a request run, and who can stop it? |
| [Decision register](docs/decisions/README.md) | What did we agree on, and why? |
| [Ecosystem and reuse](docs/ecosystem.md) | What can we adapt instead of rebuilding? |
| [Engineering roadmap](docs/roadmap.md) | What ships in each release, and how do we test it? |