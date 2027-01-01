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

BuildVM checks the private scratch filesystem before coding input, again after
`SEND` and `BUILD`, and before staging. It budgets the source limit, both helper
copies, the installed Rust runtime, the overlay and boot archive together,
filesystem rounding, directory entries and **256 MiB** of free headroom. The
required size depends on the local toolchain. A last check before writing the
archive counts only the remaining work. The check uses space available to the
non-root account and checks free inodes where reported. Cooperating BuildVM runs on the same device in the same Linux network
namespace exclude one another through cleanup, including across scratch paths.
A busy preflight refuses immediately. A successful preflight cannot reserve space
through provider dispatch or protect against unrelated writers or quotas. A refusal after a
provider reply cannot undo the request. Do not automatically resend it.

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

## Opt-in 0.8 coding trial (trusted source checkout only)

For a disposable fixture, use the same `tools/flow/start.py` owner invocation
with **one** `--allow src/main.rs` and exactly one trusted executable:

- `--coding-codex /absolute/path/to/codex` for restricted text input;
- `--coding-hermes /absolute/path/to/hermes` for the existing one-shot Hermes
  profile. Check the upstream provider and model in the local preview;
- `--coding-claude /absolute/path/to/claude` for a single text turn with no
  Workbench bridge, unlike 0.7 Claude dispatch.

Do not combine with `--python-mcp`. Coding mode uses the in-process Inbox;
it never starts an MCP client or the 0.7 edit-note classifier. A saved provider
name is not a credential. Use only a stationary trusted CLI, HOME and account.
The model has no Workbench tools. The CLI is trusted host software, not a VM:
it can read its own credentials, add metadata and incur costs. The time limit
is not a spending cap. Do not use private source or secrets.

Enter a single short JSON line at the terminal, not on the command line:

```json
{"instruction":"Saturate at 255","source":"fn next(x: u8) -> u8 { x + 1 }"}
```

The span must match exactly once. Check the local scope and exact CLI input.
Only the matching `SEND codex`, `SEND hermes` or `SEND claude` submits it. The CLI runs once in an empty directory with
restricted text settings, a 75-second deadline and 256 KiB stdout limit.
A timeout or ambiguous response does not mean the provider saw nothing.
Do not replay. Only a single matching JSON response can reach Patchlab.
Inspect the quoted replacement and proposal digest before typing `BUILD`.
Declining stops before VM launch. Build success is not promotion approval;
review separately and reject the disposable trial in the browser.

Offline route tests (recording executable only):
`python3 -B -m unittest discover -s tests -p 'test_coding*.py'`.

### Reopen a completed coding review without a grant

Enable `--attest-cli` and `--attest-dir` **at launch**. Keep the private session
and separate ledger stationary. After the decision, stop the review process.
The owner can check one session even with the daemon stopped and Inbox absent:

```sh
python3 -ISB tools/flow/coding_history.py --session "$SESSION" \
  --attest-cli "$ATTEST_CLI" --attest-dir "$ATTEST_DIR"
```

The reader needs no owner key, provider, grant, VM or live workspace. It checks
the four saved Rusty Attest observations (proposal, build/test, decision and
outcome), both patch copies, the candidate tree, diff and saved review. It
prints JSON metadata only. The provider names the configured route, not proof
of a live model. `evidence: verified` means consistency with the supplied local
ledger, not independent proof of guest correctness or of current workspace
state. The recorded `observed` flag can be false and a recorded `unknown`
outcome remains unknown. An incomplete, changed, legacy or unrecorded session
cannot be verified by this command. Never retry a decision based on a read
failure. The reader neither repairs records nor resumes work.

### Read-only browser snapshot

Use `--html` and repeat `--session` for completed runs in the same ledger.
The report follows argument order. Verification of every run precedes output;
duplicate run IDs or unavailable evidence fail the entire export. Use a new
file outside the session and ledger, in a private owner directory:

```sh
umask 077
report=$(mktemp --suffix=.html "$PRIVATE_DIR/history.XXXXXXXX")
python3 -ISB tools/flow/coding_history.py --html \
  --attest-cli "$ATTEST_CLI" --attest-dir "$ATTEST_DIR" \
  --session "$FIRST" --session "$SECOND" > "$report" && printf '%s\n' "$report"
```

Add `--fixtures` for runs made with recording stand-ins. This label is supplied
by the operator. Open the resulting file locally. Expand rows to inspect IDs
and hashes, not raw code or guest output. No script, server or new credentials
are needed. Keep the file private: it contains workspace and run identifiers.
A copied snapshot cannot recheck its own integrity. Regenerate from the original
sessions and ledger to reverify the evidence.

### Accepted revisions and owner rollback

New accepted reviews record the pre-promotion snapshot (`checkpoint`) and
confirmed managed revision (`promoted_head`) in the outcome. The same fields
appear in verified JSON and the expanded browser row. They are historical
references, not authority. Old records may lack both. Never infer either from
another run or treat the target revision as the snapshot ID.

For a separate owner-approved rollback, keep the workspace quiescent with no
writers or live grants. Verify the run, workspace and action, then compare the
current head with `promoted_head` **and** the live file tree with the recorded
candidate digest. Head equality alone cannot rule out uncommitted edits. Stop
on any difference or unknown outcome. Use the existing owner-only daemon
`restore` with that workspace, the exact promoted head and prior checkpoint;
never substitute a newer head or retry an uncertain result. Verify the returned
new head and compare the restored paths and bytes with the trusted baseline.
The original review remains accepted. Restore is a separate workspace event,
not a rewrite of that decision or a change to the running installation.

### Interrupted coding acceptance: inspect, never replay

With Attest enabled, a coding acceptance records `promotion_intent` after the
child snapshot and before invoking `promote`. Failure to record it stops the
promotion. This is an intent, not a receipt. A crash may leave a staged child
or checkpoint without a published parent change.

Stop other writers. With the original trusted daemon serving the private root,
use the same private owner-key **stdin pipe** as `start.py` (never an argument).
The following command reads that pipe and accepts only trusted absolute paths:

```sh
python3 -ISB tools/flow/check_promotion.py --session "$SESSION" \
  --raosd "$RAOSD" --root "$ROOT" --attest-cli "$ATTEST_CLI" --attest-dir "$ATTEST_DIR"
```

The command checks the saved decision, proposal, review, staged child and
Attest records. It queries only `events` and `inspect`. A unique matching
committed promotion reports `committed` (exit 0). `current` additionally
checks whether the promoted revision and candidate bytes are still present.
False does not reverse the historical commit. No match, no intent, invalid
records or unavailable service means `unknown` (exit 1), **not** permission
to retry. This is an owner observation, not a new decision. It never writes
an outcome, restores a grant or changes the historical review. For a missing
terminal record the completed-review exporter still fails closed.

### Include interrupted decisions in the history browser

Use `--html --reconcile` only from a trusted owner process with the original
private daemon available. Keep other writers stopped. Supply the owner key on
private stdin, not through a browser, command argument or environment variable.
Use the same private output precautions as for the completed report above.

```sh
python3 -ISB tools/flow/coding_history.py --html --reconcile \
  --raosd "$RAOSD" --root "$ROOT" --attest-cli "$ATTEST_CLI" \
  --attest-dir "$ATTEST_DIR" --session "$FIRST" --session "$SECOND"
```

A single export can include completed and interrupted runs from the same daemon
and ledger. Completed rows retain their recorded decisions. In reconciliation
mode an accepted row with a promoted revision also checks the current head and
file digest. **Changed** includes later restores, not just subsequent edits.
Rejected and older rows without a promoted revision have no currency claim.
The Completed and Interrupted filters separate the two sources of evidence;
Changed overlaps both. Filters operate on the local snapshot, not the daemon.

An interrupted acceptance with
verified intent gets a separate observation, never a reconstructed outcome:

- **Committed / Current**: one matching publication, same head and files.
- **Committed / Changed**: one matching publication, later head or different files.
- **Unresolved**: the event scan could not establish a unique commit. Never replay.

Missing or inconsistent evidence, an unreadable event log or a failed owner
query prevents export. A missing saved outcome cannot hide one already in the
ledger. Only export needs the daemon for reconciliation. Opening the resulting
HTML is offline; it carries no key, executable action or refresh capability.
