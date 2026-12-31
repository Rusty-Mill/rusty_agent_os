# One controlled Workbench review

Use `tools/flow/controller.py` only from a trusted foreground owner process.
The result of acceptance is a changed **managed workspace**, not an edit to
an installation or checkout. Rejection does not snapshot or branch the parent.

## Owner boundary

Use a disposable, quiescent daemon and a trusted non-root account with no
other writers, mount aliases, shared UID or live grants. Supply a stationary,
owner-approved, secret-free Workbench package matching the imported parent.
The controller compares all paths and bytes; daemon imports normalize modes
to 0700 directories and 0600 files. Use the intersection of the daemon,
[Patchlab](patchlab.md) and [build VM](buildvm.md) package limits. The owner
chooses the literal allowed Rust modules; exclude protected code. A matching
preimage is not proof of provenance. Keep the daemon, empty 0700 session and
0700 VM scratch separate and outside the checkout. Trust the launcher, Python,
Rust binaries, PATH, RUSTUP_HOME and VM assets, never tools from a proposal.

1. Construct `Flow(raosd=..., root=..., owner=..., workspace=..., baseline=...,
   allow=..., patchlab=..., assets=..., scratch=..., session=...)` with paths as
   `Path` objects. Use the raw 64 ASCII hex bytes without LF for `owner`; only
   daemon clients receive the key, on stdin. Scope the proposal to `flow.target`.
2. Only after owner opt-in for a disposable fixture, call `flow.prepare(patch)`
   once with Patchlab v1 bytes. Patchlab produces the isolated candidate and
   display diff. The trusted `tools/buildvm/run.py` takes that exact tree without
   pilot edits. Never build, import or execute a proposed source on the host.
3. Review `flow.preview()` in full. `candidate` is the build VM package SHA-256,
   covering every path and file, not the patch hash. `observed` requires matching
   host digest and file count, successful transport, ordered build and test
   markers, nonzero matching test rows and summary, and guest status zero.
   Serial text is bounded, escaped and **forgeable**. This conservative parser
   can reject unfamiliar Cargo output. It cannot attest that tests ran, prove
   correctness, or approve anything. Render diagnostics and diff as text only.
4. After explicit owner confirmation call `flow.decide(action, run, target,
   candidate)` with the exact preview identifiers and `accept` or `reject`.
   A failed observation permits rejection only. Acceptance checks the review,
   baseline, candidate and live parent again, snapshots and branches the captured
   parent, writes changed files only in that child, verifies the whole child,
   snapshots it and asks the daemon to promote. The daemon checks parent and
   child freshness again. No host build or deployment follows.

The private session retains the proposal, output, `review.json`, an exclusive
`decision.json` binding the complete review by SHA-256, and, when applicable,
`promotion` (child and snapshot IDs) and `outcome`. These are local records,
not signatures or a crash-atomic transaction with the daemon. `stale` stops
before promotion; `unknown` or an interrupted decision may mean promotion
already happened. Never retry, resume, or reuse the session. Inspect daemon
history, evidence and live state manually; checkpoints and children can remain.
Protect session data until the owner disposes of the demo.

## Optional Rusty Attest evidence

For the [owner launcher](flow-mcp.md), supply both `--attest-cli` (trusted
executable) and `--attest-dir` (existing owner-only 0700 directory), or omit
both. Use absolute, symlink-free paths on trusted storage, separate from one
another and from the service root, baseline, VM assets, scratch and session.
Use a dedicated flow ledger, not the daemon's store. Neither the MCP client,
guest nor browser receives the ledger, its paths or receipts. Without the
options the launcher does not import the ledger module.

An embedding owner may inject `Flow(..., ledger=ledger)` instead. Call
`flow.ingest(patch)` when the inbox closes, before asking for BUILD consent.
`prepare` also handles direct ingestion and refuses a different patch. Each
run records a proposal, a combined `build_test` observation (including failed
or incomplete preparation), the owner decision **before** any snapshot, and
the outcome afterward, as far as the flow proceeds. `flow:<run>:<event>` keys
bind fixed labels, IDs, flags and SHA-256 digests, not source, file names,
serial output, credentials or exception text. The decision and outcome bind
the exact candidate and saved review. No receipt authorizes an action or
proves a guest claim. The private session still contains sensitive raw data.

A ledger fault stops preparation or consumes the decision as `unknown`.
A saved `accepted` outcome may coexist with an `unknown` response if recording
failed after promotion. **Never repeat the action.** Inspect the daemon and
private session first. With the workflow stopped, a trusted owner can call
`controller.reconcile_outcome(session, ledger)` with the original review
directory (`--session` plus `/review`) and original ledger. This checks the
saved proposal, decision, review and outcome against `outcome.sha256` and
resubmits only the same final metadata under the same key. It needs no daemon
key, cannot change a workspace and does not resolve an ambiguous promotion.
The checksum detects accidental changes, not a malicious owner. Missing,
changed or conflicting evidence requires manual investigation; do not invent
an outcome or bypass ledger verification.

## Controller check

From a trusted checkout with offline Rust installed, Python 3.11+ and a short,
absolute private `TMPDIR` suitable for a Unix socket, run as a non-root user:

```sh
umask 077
python3 -ISB tests/test_flow_controller.py -v
python3 -ISB tests/test_flow_start.py -v
```

This builds the trusted daemon and Patchlab into private temporary storage,
uses real owner CLI requests, and substitutes a controlled subprocess for the
VM runner. Evidence tests use a recording sink with injected failures. These
checks require neither a model nor VM assets and do not test isolation or
the real Attest binary.
