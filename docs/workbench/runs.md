# Scoped edit runs · #2050

This is a local Linux demonstration for a dedicated non-root service, not a
multi-tenant sandbox. The only tool is the [fixed #2048 helper](execution.md).
No shell, model, workspace executable, caller-selected path, or network service.
The service and local CLI/stdio adapter are trusted. An untrusted agent must
**not** have their account, filesystem access, owner input, or a choice of
installation or private directory. Keep the adapter's environment trusted too.

## Setup and wire contract

Use the existing local service setup, a fresh private prefix, and a trusted
x86-64 Linux host with procfs, seccomp and a dedicated service account. From
the repository root with `PREFIX` set to that absolute private prefix:

```sh
umask 077
cargo install --offline --locked --path workbench --root "$PREFIX"
chmod 700 "$PREFIX/bin"
rustc --edition=2024 -O -Cpanic=abort workbench/src/execution/worker.rs -o "$PREFIX/bin/raos-edit"
```

Run `raosd COMMAND PRIVATE_DIR ARGS...` using that installed binary. Supply
one key on stdin (64 hex digits, LF, EOF); never put keys in args or prompts.
The existing Unix wire frame is key followed by command and space-separated
arguments, then write half-close. Successful CLI output omits the wire's final
`ok` line. Errors exit nonzero. IDs are 32 lowercase hex digits.

* Owner: `grant PRIVATE_DIR WORKSPACE TTL_SECONDS` prints **only a new agent
  secret** plus LF. Capture directly into a protected pipe or fresh 0600 file
  outside workspaces, not logs or a terminal. TTL 1–3600 seconds. No second
  live grant for that workspace. `revoke PRIVATE_DIR WORKSPACE` removes it
  and stops any active run on that grant. Restart drops all grants. Each grant
  has a fresh principal and allows at most eight accepted starts; replacement
  grants cannot read or cancel old runs. The service stores secrets in memory,
  not the journal. Expiry uses both elapsed and system time.
* Agent only: `scope PRIVATE_DIR` → `scope WORKSPACE HEAD edit-note`.
  `run PRIVATE_DIR WORKSPACE HEAD WALL_MS` → `run RUNID` after durable
  acceptance and synchronous checkpoint preparation. The edit is asynchronous;
  acceptance does not promise dispatch or success. Budget is 1–5000 ms,
  including worker setup and checked again before commit, not the initial
  input snapshot. The helper pauses 500 ms. Use 5000 for the normal path.
* Owner or originating live grant: `status-run PRIVATE_DIR RUNID` →
  `status RUNID STATE`. Live: `accepted`, `running`, `stopping`. Settled:
  `completed`, `failed`, `cancelled`, `timed_out`, `denied` (expired or
  revoked). `unknown` means quarantined, not safe to retry. `cancel PRIVATE_DIR
  RUNID` returns a status line; poll for confirmation. The daemon resolves a
  separate per-run cancellation grant issued at acceptance, not a caller-sent
  grant ID. Owner intervention is audited as owner. Already settled runs are
  not undone by cancellation.
* `result PRIVATE_DIR RUNID` on success returns
  `result RUNID PARENT INPUT_CHECKPOINT CHILD OUTPUT_CHECKPOINT` followed by
  `M note`, computed from saved images, never file contents. Owner can inspect
  `events PRIVATE_DIR PARENT 0`, `evidence PRIVATE_DIR CHILD` and history.
  Only a separate owner `promote PRIVATE_DIR PARENT CHILD OUTPUT_CHECKPOINT`
  can apply the candidate to its unchanged parent. The approved source is
  never modified. No automatic approval, verification, or branch deletion.

## Invariants and limits

One service per dedicated host. One global writer reservation; even unrelated
workspace mutations are busy during a run. No queue. A small managed tree
(≤1 MiB encoded input body) must have a regular 0600 root `note` fitting the
4096-byte cap after the append. Normal import rules and catalog limits still
apply. Reserve one parent history slot for promotion. Failed or cancelled starts
may retain the automatic input checkpoint. Output is a fresh branch and first
snapshot published together by rename only after confirmed exit, exact append,
whole-parent match, pin recheck and live authority. Cancellation/revocation
serialize with publication in the main loop; only requests **processed** before
commit can prevent it. A disconnected client does not cancel. The worker
supervisor independently polls stop, lease, memory headroom and journal health.
A 512 MiB MemAvailable floor and one slot are admission checks, not host-wide
reservation against unrelated workloads. Provision separate headroom for
storage, descriptors and service memory. No cgroup, real-time I/O or scheduling
guarantees, shared-host qualification, power-loss claim, or arbitrary programs.

[Protected journal](events.md) decisions use service IDs. `run=` binds job
lifecycle events on the parent; `job_id=` correlates input snapshot and child
branch publications. Successful setup records running at the dispatch gate;
only verified zero exit is recorded numerically. Missing helper or failed setup
fails the run without dispatch. After interruption, a durable exit and committed
branch recover success; a durable exit without publication recovers failure.
Missing containment proof freezes writes and new starts, reports unknown and
fails health, even on restart. No automatic operator override or command replay.
Keep the store for investigation. Grants, cancellation and run queries are a
narrow CLI projection, not the full draft contracts API.

Run `python3 -B workbench/test_service.py -k test_run_` with trusted Rust tools
and a short private executable TMPDIR. These tests install in disposable
prefixes, exercise the real helper, interrupt the daemon, and reproduce the
journal anchor boundary. They do not test an MCP transport or production host.
