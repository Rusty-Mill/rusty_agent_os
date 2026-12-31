# Owner-authorized Workbench usage edit

For an agent-authored explanation instead, see [the separate comment grant](comment.md).
The usage grant never accepts text.

Use a disposable, approved copy of the Workbench package (the directory containing `Cargo.toml`), not a live checkout or installation. Check the intended source and workspace before granting. The service checks the edit, not repository provenance. Install the matching trusted daemon and `raos-edit` as in [execution](execution.md).

1. As owner, issue `raosd grant-usage PRIVATE_DIR ID TTL_SECONDS` (1–3600 seconds). Supply the owner key on stdin and deliver the returned bearer key privately, never in arguments, logs or the workspace. Only one live grant per workspace is allowed. `grant` remains note-only; revoke and issue a new key to change tools.
2. Using the grant on stdin, `raosd scope PRIVATE_DIR` returns `scope ID HEAD edit-usage`. Request `raosd run PRIVATE_DIR ID HEAD WALL_MS` (1–5000 ms). There is no tool, path, command, text or patch argument. The existing eight-start limit, cancellation, expiry, revocation and restart rules apply. See [runs](runs.md).
3. Poll `status-run`, then read `result` with the run ID. Expect only `M src/main.rs`. The parent stays unchanged. As owner, use `preview` and independently verify the child against the trusted input before `accept` or `reject` with the exact run, target head and output checkpoint. A rejection does not change the parent. An acceptance updates the managed parent only; use its displaced checkpoint for owner restore. No build, test, deployment or execution of workspace code is authorized.

The encoded input tree is limited to 1 MiB. `src/main.rs` must be a regular 0600 UTF-8 file with exactly one `usage: raosd serve|status|stop|list PRIVATE_DIR` and no `Rusty Agent OS Workbench` marker. Missing, ambiguous or already edited inputs fail before acceptance and checkpointing, even if a root `note` exists. The match is literal, not a Rust parser.

The supervised worker receives a single fixed dispatch byte after readiness and writes only the following replacement to a sealed, write-only projection (one literal backslash and `n` in source, producing a newline in the ordinary Rust string):

```text
Rusty Agent OS Workbench\nusage: raosd serve|status|stop|list PRIVATE_DIR
```

The source stays in the supervisor. It verifies the worker bytes before splicing them into the checkpoint copy. The 4096-byte worker limit and note limit are unchanged. Before publication, result, preview and run acceptance the service checks both the complete checkpoint diff and exact postimage against the journaled tool. The private audit records grant policy and authenticated denials; the accepted run records `tool=edit-usage`.

Run `python3 -B workbench/test_service.py -k usage` as a non-root user for grant isolation, preflight denials, cancellation, child-only publication, replay, corruption and owner review checks.
