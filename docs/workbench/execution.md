# One-file edit adapter · #2048

This is a **private foundation**, not a launch endpoint or a general Linux
sandbox. The default operation is `edit-note`: append `edited by Workbench` and
a newline to a disposable copy of the `note` bytes from one revision. It never
runs workspace code. Separate [usage](usage.md) and [comment](comment.md)
grants project only the authorized replacement bytes. The built-in pauses for
500 ms to exercise timeouts and in-flight cancellation. Clients cannot select
worker arguments, environment, executable, host path or syscall profile.

## Internal API

```rust
execution::execute(edit, target, input, wall, check) -> execution::Outcome
// edit: Edit = Edit::Note; target: &str = "note" (literal, NOT a path)
// input: &[u8]; wall: Duration (1–5000 ms, including setup)
// check: impl FnMut(Phase) -> Option<Stop>
```

Only a trusted service controller may call this synchronous adapter. Before
calling, reserve the workspace writer and protected host headroom, authorize
this exact operation and revision, persist acceptance and read the authorized
target bytes from committed history. Never dereference a client-supplied path.
Run supervision independently of the control loop so cancellation remains
available. The controller must be the exclusive reaper for this child.

`check` is a fast, nonblocking trusted interlock. Return `None` only while
capacity, authority, audit, lease and control are intact. `Preparing` is called
before copying or spawning and while waiting for setup. `Ready` occurs once
after kernel confinement, **before** the service sends the go byte. `Running`
occurs after dispatch, while polling and again before returning a candidate.
Return the first applicable `Stop`: `ControlLost`, `Revoked`, `Expired`,
`TimedOut`, `Cancelled`. The adapter also enforces its own monotonic deadline
before cancellation. Check the earlier lease deadline independently. A missing
initial reservation must return `ControlLost` (becomes `Unavailable`), not
`None`. This module does not measure other host tenants or authorize requests.

- `Denied`: unsupported tool, target, size or wall budget. `Busy`: one job
  already owns the process-wide slot. No queuing.
- `Unavailable`: missing prerequisite or setup failure. A trusted bootstrap
  may have run but no edit was dispatched. Never retry with fewer controls.
- `Stopped(cause)`: no dispatch or confirmed exit after a stop. `Failed`:
  abnormal exit or output mismatch. Never publish either result.
- `Unknown`: no reliable exit proof. The adapter blocks further jobs in this
  process. Quarantine the run and retain its reservation pending reconciliation.
- `Edited(Vec<u8>)`: confirmed zero exit and exact verified candidate bytes,
  **not** success or publication. Recheck authority, deadline and current head
  under reservation. Only a separate atomic commit with durable evidence may
  publish. Do not log the bytes or return them as tool output.

There is no CLI, MCP or web route. Grant and event integration, persistent
quarantine/restart reconciliation, host capacity qualification and atomic
publication are still required before exposure. See [contracts](contracts.md)
and [D24](../decisions/README.md). Treat all inputs and results as untrusted.

## Linux boundary

Use one dedicated non-root service account and one instance on a trusted,
provisioned x86-64 Linux host. Agents must not share that account. Trust the
service, its fixed bootstrap, OS loader and libraries, procfs and private
installation. The bootstrap is **not** an untrusted executable selected by a
caller. The service pins the owner-installed regular `raos-edit` beside its
own executable in a validated 0700 directory, rejects symlinks and additional
hard links, and execs through the pinned descriptor with an empty environment.
No owner key or service heap crosses exec. Non-stdio descriptors are marked
close-on-exec before exec and closed again before the filter.

| Boundary | Enforced envelope |
| --- | --- |
| Writable storage | One anonymous memfd initialized from the note or empty for a source edit, with space for exactly the authorized replacement. Growth and shrinkage sealed and checked before launch. Total at most 4096 bytes. Worker receives only a write-only descriptor at the append offset. No workspace, staging path or other file handle. |
| Output | No retained stdout/stderr logs. fd 1 is the copy, fd 2 is a readiness pipe (one byte consumed), fd 0 is the dispatch pipe (one byte, plus the bounded line only for comments). Any extra pipe writes are kernel-bounded and cannot extend the deadline. |
| Resource caps | Before readiness set and read back hard and soft CPU 1 s, address space 32 MiB, file size 4096 bytes, descriptors 3 and core size 0. Disable dumpability. Exactly one worker, with no fork, exec or thread creation after setup. One slot per service process; these are not host-wide quotas. |
| Isolation | Require no-new-privileges and seccomp. Check x86-64 architecture; permit only read, write, nanosleep and exit_group. Kill on everything else, including file lookup, socket creation, signals and process inspection. No new handles, mappings or descendants. |
| Stop | Check monotonic elapsed time and interlock at most 5 ms apart while polling, subject to scheduling and controller latency. Kill and wait before returning a stop. Arm SIGKILL on launcher death before exec, check parent identity for the setup race, and verify the signal again in the helper. No real-time scheduling guarantee. |

**Reuse decision.** The [pinned `rusty_sandbox` review](contracts.md) at
`ec2a60d` supports borrowing explicit limits and fail-closed setup, not adopting
its general executor here. Best-effort signal isolation and `NoInternet` do not
establish D24 process and host-local endpoint isolation. No upstream runtime
was installed or qualified. This profile denies native commands rather than
assuming a missing control is harmless.

## Offline verification

Follow the repository Rust prerequisites. Use an unprivileged account, a fresh
private executable scratch directory, trusted Rust toolchain and local procfs.
From the repository root:

```sh
umask 077
export TMPDIR="$(mktemp -d)"
export CARGO_TARGET_DIR="$TMPDIR/target"
cargo test --offline --locked --manifest-path workbench/Cargo.toml execution
# Standalone trusted helper build for inspection only; not a service install:
rustc --edition=2024 -O -Cpanic=abort workbench/src/execution/worker.rs -o "$TMPDIR/raos-edit"
```

Tests compile only the checked-in helper in fresh private directories, not
imported files. They require real kernel enforcement: setup refusal, a sealed
copy, normal completion, stop and reap, launcher loss, and SIGSYS on harmless
out-of-profile probes. Test variants are compile-time only. No downgraded or
mock fallback. Cargo does not install the helper with the management CLI.
