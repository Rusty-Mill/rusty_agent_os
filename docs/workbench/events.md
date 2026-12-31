# Owner timeline and protected audit (#2049)

Use the [local service setup](../../README.md#workbench--local-service-2041)
as a dedicated non-root account. With the same private stdin pipe as `inspect`:

```text
raosd events PRIVATE_DIR WORKSPACE AFTER
```

`WORKSPACE` is the 32-character lowercase hex ID from `list`. Start at `0`.
`AFTER` is a nonnegative decimal u64 (1–20 digits). On the private Unix
socket send the owner key and LF, then `events WORKSPACE AFTER` without a
newline, and half-close the write side. Authenticate **every** page. There
is no client append, output upload, verification or audit-reading method.

## Reading a page (#2051)

- Parse up to 64 LF-terminated rows, each at most 1,024 bytes. Split on ASCII
  spaces, then the first `=`. Keys are unique within a row; order is not a
  contract. Values are single ASCII tokens. The last CLI line is `next N`.
  The socket additionally requires `ok` on its own line before EOF. Discard
  incomplete responses. Never put the owner key in a browser or URL.
- Render only records for the requested workspace. Deduplicate by
  `(workspace, seq)`. Save `N` after processing the page and request strictly
  after it. An empty page repeats the cursor. No history is evicted; a cursor
  past the end returns `invalid_request`. Unknown IDs give `forbidden`.
  Authorization and storage errors are not empty pages.
- `seq` starts at 1 per workspace. `time_ms` is Unix time, not an ordering
  key. Other common fields: `request_id`, `subject`, `grant`, `target`, `op`,
  `kind`, `result`. `owner` labels the existing authenticated management
  authority; it is not an issued agent grant or a credential.
- `kind=publication result=committed` records `create` (approved `source`),
  `branch` (`parent`, `checkpoint`), `snapshot` (`input`), `restore` and
  `promote` (`input`, `checkpoint`, `backup`, plus `child` for promotion).
  `revision` is the new head except for snapshot, where it is the checkpoint.
  Creation and branching appear on the new workspace, promotion on the parent.
  References do not authorize reads of other objects. This projection is for
  the owner only; **do not** expose it unfiltered to agents.
- Reads do not generate timeline traffic. Rejections of framed commands,
  including authentication failures, are private decisions without a `seq`.
  Unknown references and raw requests are omitted. Transport timeouts,
  over-limit dropped frames and local CLI usage errors are not commands.

## Persistence and failure behavior

`events.log`, `events.head`, `events.v1` and temporary `.events.head` are
reserved service files (0600, single link) under PRIVATE_DIR, **outside**
`workspaces/`, approved sources and checkpoint images. The first upgrade
starts empty rather than inventing prior events. Initialization syncs the empty
log and anchor before creating the installation marker. Without that marker,
only absent or pristine empty files and a private staging file containing a
prefix of the empty anchor can be resumed. Once marked, a missing log or
anchor prevents startup. Back up the entire stopped
service as a unit. Never delete or rotate individual files.

Under the service lock the journal syncs each append, then syncs and renames
its length/checksum anchor and syncs the directory. Publication holds the
journal mutex from a durable private prepare through namespace change,
parent sync and outcome. On restart only an unanchored suffix is discarded.
An interrupted prepare is resolved against the committed head or checkpoint
before serving, never by rerunning the command. Missing or damaged committed
data fails closed. After `commit_unknown` restart and inspect before retrying.
At the 64 MiB log limit (including admission headroom), status and workspace
requests fail closed; stop remains available. No archival policy yet.
The checksum detects accidental damage, not hostile administration. Trust
requires exclusive control of the private directory and account. Process
interruption tests do not establish power-loss or workload isolation guarantees.

## Trusted Rust interface (#2048)

`Store::events` is the shared `Journal`. Types live in
`crate::workspace::events::jobs`; examples are in `events/tests.rs`. Only the
trusted supervisor supplies verified bindings and observations. No launch,
job admission policy, grant issuance, cancellation mechanism or verifier is
implemented here. Do not deserialize events from callers or tool output.

1. `accept(Start { workspace, run, subject, grant, tool, revision, wall_ms })`
   durably records `accepted` and returns a fresh request ID. Use service IDs
   (32 lowercase hex for workspace, run, input revision; 1–32 ASCII letters,
   digits, `_` or `-` for other labels). `tool` names the approved command,
   not an argument string. For a denied start/cancel use `reject(subject,
   JobOp, resolved_target, resolved_grant, Denial)`; omit unresolved fields.
2. `record(run, JobEvent)` derives scope from the durable binding. Record
   `Running`, then at most one `Output { stream, bytes_seen }` per stream.
   Count while draining; **no raw bytes enter this API**. Metadata reports
   `bytes=min(bytes_seen,4096)`, `truncated`, `redacted=true` and the stream.
   The supervisor must enforce its own output limits and continue draining.
3. `CancelRequested` requires the same subject and a different, independently
   authorized cancel grant. It creates its own request ID, linked by
   `start_request_id`, and records `stopping`, not cancellation proof.
   `Stopping(StopCause)` handles internal stops. Record `Stopped` only after
   confirmed containment; the latched cause determines the terminal result.
4. `Exit(status)` is separate from `Failed` or `Completed { revision }`.
   Only zero exit can be followed by success. Report completion **after**
   publication, with `output_revision`. `Verification { verifier, passed }`
   records a distinct independent assessment of that output, never inferred
   from an exit code. No second terminal result is allowed, even after restart.

The supervisor must enforce authority, containment and recovery, coordinate
cancel grants and publication with its durable job state, and withhold success
on uncertainty. A journal error is not permission to proceed. The job tests
exercise the typed API with observations, not live execution.

```sh
cargo test --offline --locked --manifest-path workbench/Cargo.toml
python3 -B workbench/test_service.py -k events
```
