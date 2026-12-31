# Export a Workbench timeline to Rusty Attest

If a crash interrupts an append before the receipt index is saved, the ledger
will refuse further exports. Follow the [ledger recovery guidance](attest.md)
before retrying. Never repeat a workspace operation to repair evidence.

Run this separately from the agent and review UI, as the non-root operator
of a running daemon. Use trusted local binaries and a private ledger outside
the workspaces and approved sources. Supply both Attest paths. Feed the
64-hex owner key (optional final LF, then EOF) on a private stdin pipe;
never put it in an argument, environment variable or log.

```sh
python3 -B tools/flow/attest_events.py \
  --raosd "$RAOSD" --root "$PRIVATE_DIR" --workspace "$WORKSPACE" \
  --attest-cli "$ATTEST_CLI" --attest-dir "$ATTEST_DIR" <&3
```

Here descriptor 3 is the already-open read end of that pipe. The workspace
is its 32-digit lowercase hexadecimal ID. Success prints the number of rows
presented, **including replays**, not the number of new receipts.

## What gets recorded

The exporter calls only the authenticated [events CLI](events.md), starting
at zero and continuing even after a short page until an empty page repeats
the cursor. Each record uses `raos:events:v1:WORKSPACE:SEQ`; ordering comes
from the per-workspace sequence, not the clock. The projection includes IDs,
numeric sequence and time, operation, kind and result, plus typed references
and observations appropriate to the event:

- Publications: create, branch, snapshot, restore and promote. Restore keeps
  the input, checkpoint, backup and new revision. Owner acceptance is a
  committed `promote` with `review_run`, not every promotion. Rejection is
  `review` / `reject` / `rejected` with the run, input and checkpoint.
- Run decisions, lifecycle (including cancel requests), output metadata,
  exit and verification. Truncated output is a capped byte count and flags,
  never bytes of output. Exit or publication does not imply verification.

No source names, files, comments, credentials, grant IDs, command arguments,
raw rows or child diagnostics are exported. Keep the ledger private: IDs,
relationships and timing still reveal activity. Sync each workspace
separately; a branch has its own timeline. Private audit records, including
authorization denials, are not in this view.

## Failure and trust

An authentication, CLI, parsing or ledger failure exits nonzero. Each page
must be complete, within daemon bounds, correctly scoped and contiguous,
with matching cursor and consistent publication inputs. Earlier writes may
remain. Retry the **export**, never the owner action. Exact replay relies
on Ledger idempotence; conflicting facts under the same key must fail.

This is not an atomic snapshot or a gate on daemon actions. Events after
the empty page wait for the next sync. Trust the daemon, operator account,
exporter and ledger. This projection cannot detect omitted private fields,
a missing tail on a later sync, or a dishonest daemon, and does not audit
the full job state machine or establish that candidate code is safe.

## Local check

With Python 3, Cargo and rustc (Rust 2024), as a non-root user, run
`python3 -B tests/test_attest_events.py`. It builds the daemon offline and
uses private Unix sockets and a recording sink, not a live Attest ledger.
