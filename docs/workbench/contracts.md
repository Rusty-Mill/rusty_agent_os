# Workbench platform contracts · draft 1

WB-01 / #2040 · Proposed semantics for D21–D23, not a runtime choice or an isolation claim.

## Who is trusted?

Accepted MVP 1 boundary (D24, model B): one owner, independently restricted agents and untrusted workloads. Trust the host administrator, kernel, management service, protected policy and enforcement adapters. Owner requests still pass admission. Treat agents, imported trees, tools, outputs and child processes as untrusted. Sharing an owner or VM confers no cross-agent rights. Multiple independent owners are out of scope.

Run the non-root service in a dedicated Linux VM by default. Existing hosts must meet the same checks. Deny launch if a required restriction cannot be enforced. No agent may write to the original checkout, running installation, protected policy or audit store.

```text
CLI / MCP / browser → authenticate → portable Rust admission + state transitions
                                           ↓ explicit authorized plan
                      Linux adapter → protected store | managed copy | bounded job
                                           ↓ observed outcome
                      portable events → authorized timeline / evidence views
```

Portable Rust owns opaque IDs, grants, budgets, operation/result types, ordering and typed failures. Ports supply authenticated subjects, trusted time, revision publication, execution control and durable event append/read. Linux binds sessions to principals, resolves pinned roots and tool identities, isolates jobs, measures deadlines, stops descendants and persists state. Paths, descriptors, PIDs, signals, OS errors and transport credentials stay behind adapters. A future native adapter must pass the same vectors and independent enforcement tests.

## Admission

The owner and each enrolled agent have distinct, stable principal IDs. Owner administration of enrollment, grants and policy is outside these operations. Never substitute the owner for an agent, even when the owner started its session. Workloads inherit neither identity nor grants. CLI, MCP and browser are transports, not roles.

Allocate a fresh service `request_id`. First matching error wins, in this order:

1. Require protected audit and reliable authorization state. If unavailable return `enforcement_unavailable`, signal operator health failure and refuse service. Failure to durably record a required decision overrides any pending response, including a denial. Never fall back to a workspace log.
2. Validate a closed object with integer `version` equal to 1, `op` from the table, `target`, `grant` and exactly the additional inputs in that row. IDs are nonempty opaque strings, never paths or bearer authority. `wall_ms` is a positive integer, `after` a nonnegative integer; no coercion or booleans. Missing, extra, malformed or unsupported fields, versions or operations give `invalid_request`.
3. Derive `subject` only from the authenticated session or return `unauthenticated`. Record client kind only for diagnostics.
4. Resolve one protected grant by ID: `subject`, exact `target`, set of `ops`, exclusive `until` (trusted epoch seconds), `revoked`, and for start, exact `tool` and `max_ms`. Require a match, live lease, approved target, current policy and bounds. Otherwise `forbidden`, including unknown or inaccessible IDs. No grant union, implicit delegation or caller-selected enforcement profile. Resolve `head`, both diff endpoints and the checkpoint only in the authorized workspace. Unknown or foreign objects are `forbidden` before comparing revisions. Discovery confers no rights.
5. For snapshot, restore and start, a known noncurrent `head` gives `stale_revision`, then a held workspace writer reservation gives `busy`. Snapshot takes that same exclusive reservation; even a snapshot of the committed head during an active job is busy. Readers see committed history only. For events, `after` below the oldest resumable cursor gives `cursor_expired`; above the latest sequence gives `invalid_request`. Recheck authority and state under reservation before effects and publication.
6. Require every operation control below. Missing, unknown, partial or failed setup gives `enforcement_unavailable` **before** exposing data, publishing a copy or starting the payload. No weaker retry.

`allow` means admitted, not completed. No denied request creates a workspace, changes a revision, starts a workload or returns target data. Reauthorize each read page and stop ongoing access on expiry or revocation. Never restore authority from workspace contents.

## Operations

| op | target · additional inputs | Required controls | Successful result |
| --- | --- | --- | --- |
| import | approved source ID · none | rooted_copy, atomic_publish | fresh workspace ID and first head; inspection needs its own grant |
| inspect | workspace · none | scoped_read | ID, current head, active run ID if visible |
| snapshot | workspace · head | atomic_publish | immutable whole-tree checkpoint ID for that head |
| diff | workspace · from, to (revision IDs) | scoped_read | authorized additions, removals and changes between revisions |
| restore | workspace · head, checkpoint | atomic_publish | new head from that workspace's checkpoint; preserve history |
| start | workspace · head, tool, wall_ms | job_scope, offline, deadline, tree_stop, bounded_output, resource_limits, atomic_publish | fresh run ID bound to subject, grant, workspace and input head; cancel grant ID |
| cancel | run · none | tree_stop | stop requested or existing terminal result; never infer exit from acknowledgment |
| events | workspace · after (nonnegative sequence) | scoped_read | ordered visible records strictly after cursor and next cursor |

- `rooted_copy`: resolve only owner-registered sources. Pin traversal beneath the root, reject links, special files and ambiguous or changing inputs. Copy directories and regular files into private staging without shared writable aliases. Clean up failed imports. Repeated imports are independent and stable across restart.
- `atomic_publish`: expose one coherent tree including empty directories, renames and deletions, or keep the previous state on interruption. Bind publication to a recoverable audit record. `scoped_read` confines metadata, history, outputs and cursors to authorized objects; never follow a reference into another scope.
- `job_scope`: run only the registered tool with fixed arguments and clean environment, minimal read-only tool inputs and private writable copy of the input revision. Forbid signaling, tracing or inspecting any process outside the job, including the service, supervisor and same-owner peers. No ambient handles, credentials, sibling copies, original source, live installation, policy or audit access. `offline` excludes external and host-local endpoints. `bounded_output` caps retained bytes per stream by protected policy and marks truncation; continue draining safely.
- `resource_limits`: before launch install and verify finite protected caps on aggregate job CPU, memory, PID count and writable storage (bytes and file count including scratch and private staging). Charge all descendants; reserve host headroom across concurrent jobs and reject insufficient capacity. Output limits and elapsed time alone are insufficient.
- `deadline` uses monotonic elapsed time and respects earlier lease expiry. `tree_stop` covers all descendants. On timeout, cancellation, revocation or loss of control, stop the tree and withhold publication. If termination is uncertain, quarantine the copy and report `unknown` until reconciled. A missing client cancel capability must not disable internal safety stops.

## Runs and evidence

Persist `accepted` before dispatch. In that same transaction, issue and audit a fresh cancel-only grant for this subject and exact run, expiring with the start grant and invalidated by its revocation. Record issuer (service), recipient, run, source grant, new grant ID and expiry in protected audit. Return the ID with the run; require it and live authority for cancel, including repeat calls. The start grant itself cannot cancel. Internal containment never needs client authority.

From `accepted` enter `running` at dispatch, or `failed` on later setup failure without launch. From either live state, latch the first serialized stop cause, enter `stopping`, forbid publication and attempt an internal tree stop. Recheck controls, revocation and expiry before honoring cancellation or committing success. For simultaneous observations use table order. Only after confirming the whole tree is gone may a stop settle:

| Cause | Terminal state |
| --- | --- |
| control lost or resource breach requiring termination | `failed` |
| start grant revoked | `revoked` |
| start lease expires | `expired` |
| monotonic wall budget exhausted | `timed_out` |
| admitted client cancellation | `cancelled` |

Loss of `tree_stop` independently triggers the internal stop attempt and quarantine in `unknown`, whether or not anyone requests cancellation. Deny a concurrent otherwise valid cancel with `enforcement_unavailable`; this must not suppress recovery. Even if already stopping, retain the latched cause but never assume containment.

Record process exit separately from publication. Normal completion from `running` requires confirmed tree exit: nonzero or abnormal exit gives `failed` without publication. Only zero exit with fresh authority, intact controls and current input head may atomically publish a managed head, diff and durable evidence, never an in-place upgrade. Confirmed commit gives `succeeded`; confirmed publication failure gives `failed` with old head unchanged. Serialize competing outcomes and record exactly one terminal result.

From any nonterminal state, uncertain containment, missing exit evidence for normal completion or indeterminate commit means `unknown` (nonterminal). Quarantine the copy, retain the reservation and block further publication. On restart reconcile open runs against supervisor and durable commit evidence; never replay a command. Remain unknown while safety or commit is unresolved. Once contained, resolve a latched stop by its cause, a proven commit as succeeded, or an unrecoverable exit with proven nonpublication as failed; preserve missing status as such. Release reservations only after durable terminal resolution.

Protected events carry `request_id`, `subject` (absent if unauthenticated), `op`, `target`, `grant`, `kind`, `result` and trusted `time_ms` since epoch. Use verified IDs only; omit unresolved references. Workspace-visible records add `workspace`, strictly increasing durable `seq` per workspace, and `run` for run events. Every denial, including post-resolution denials, stays in protected audit only: no visible record or sequence increment. Project allowed operations only to the authorized workspace timeline. For successful import use the newly committed workspace, not the source; before creation there is no visible scope. For admitted cancel derive workspace from the protected run binding, not caller input. Neither operation grants timeline access. Example visible sequence for one start:

| seq | kind | result | Extra evidence |
| --- | --- | --- | --- |
| 1 | decision | allow | input head, tool and budget |
| 2 | lifecycle | running | run ID shared with decision |
| 3 | output | captured | scoped stream reference, byte count, truncation flag |
| 4 | lifecycle | succeeded | exit status, output head and diff reference |

Use `decision` with the denial code on rejection. A cancel has its own request ID and refers to the same run. Deduplicate reconnects by `(workspace, seq)`; reject expired cursors as `cursor_expired` rather than silently skipping history. Keep raw output, secrets and host diagnostics out of events. Evidence of exit is not proof of task correctness.

## Reuse assessment

Source review only, Rusty-Mill/rusty_mill `ec2a60d`. No dependency selected or tested.

| Candidate and evidence | Borrow | Boundary still needed |
| --- | --- | --- |
| `crates/platform/portable-runtime/crates/contract/src/lib.rs:7–27,121–171`; `compat/src/lib.rs:202–220` under the same crates directory | `FsRoot`, typed `Unsupported`, process request/result split | `PathBuf`, environment inheritance and direct `Command` spawn are host concerns. A process request is not a scoped grant, checkpoint, cancellation or audit contract. |
| `crates/libs/rusty_sandbox/src/spec.rs:131–160,229–270`, `error.rs:17–24` | Fail-closed `Executor`, explicit roots, limits, termination and captured output | Translate IDs to protected roots inside Linux; validate actual containment, not just absolute paths. Add lease checks, durable run correlation, truncation metadata and revision publication. |
| Same sandbox `src/helper.rs:27–50,223–233,362–382,889–897`, `src/executor.rs:39–50,823` | Enforcement status check, socket modes, protected helper state and startup timeout test | Signal isolation is best effort (helper lines 369–374); reject missing signal confinement for `job_scope`. `NoInternet` alone does not express `offline`. Verify endpoint and inherited-handle isolation, tree termination, crash recovery and unavailable controls on each target host. |

Additional gaps in the reviewed interfaces (not claims about the entire repository):

| Workbench need | Still to supply and qualify |
| --- | --- |
| Grant store | Protected persistent principal and target bindings, issuance, expiry, revocation and transactionally audited run-specific cancellation. Neither a root nor an executor request is a grant. |
| Managed-copy publication | Rooted independent import, writer reservations, immutable whole-tree history and crash-atomic head, checkpoint, restore and diff publication. Sandbox write access is not a revision protocol. |
| Durable event log | Protected append coupled to state changes, per-workspace sequence allocation, filtered replay, retention and restart reconciliation. Captured process output alone supplies none of these ordering guarantees. |

## Minimum host qualification (future release gate)

Run on each proposed host profile with disposable fixtures, two independent agent jobs and descendants. Record profile, observed effects, limits, exit and audit evidence. Any failed or inconclusive probe disqualifies that profile. These are required tests, not results.

- Verify private writes work but source, sibling, installation, policy and audit sentinels remain inaccessible to jobs. Check link and changing-source rejection, no shared writable aliases and no inherited handles or secrets.
- Verify descendants cannot signal, trace or inspect outside processes including a service sentinel and peer job. Confirm external and local endpoints are unreachable.
- Exercise each resource cap across descendants, output truncation with continued draining, and concurrent load; verify service headroom. Omit each required control independently and confirm no payload marker, data disclosure or publication.
- Exercise cancel, timeout, expiry and revocation with surviving descendants. Verify whole-tree removal, quarantine on lost supervision and no publication. Interrupt import and head commit, restart, and check coherent history, protected audit, cursor replay and no duplicate execution.

## Open decisions and risks

- Specify identity binding for each client, grant issuance after import, revocation latency and response to clock rollback. Stale sessions can outlive authority.
- Choose enforcement mechanisms, budget values, supported tool inputs and recovery supervision. Exhaustion or orphaned children can affect the service even with filesystem isolation.
- Choose storage, crash reconciliation, audit retention and output privacy policy. Torn publication, leaked evidence and stale cursors require fault tests before release.

## Admission vectors

[admission.json](../../fixtures/workbench/admission.json) is test data, not a wire format. Reset for each case. Top-level `version` identifies the fixture format; each `request` carries its own version. `session` indexes authenticated `callers`; an unknown session has no subject. Owner parity cases vary transport only. Agent cases use separate MCP sessions. Replay the same identities across clients and backends.

`now` (epoch seconds), `workspaces`, `runs`, `grants` and `controls` are trusted setup. `sample` is approved. `run1` is terminal by default; non-null `active` instead places that run in `running` with its workspace reserved and budget remaining. Otherwise there is no contention. `cursor_floor` is the smallest resumable `after`. Assume healthy audit and complete controls unless overridden. Case `controls` replaces availability; `setup` overrides named control status; `audit:false` disables protected append. `inputs` and `requires` mirror the table. Compare admission to `expect`; require no payload, target disclosure, visible denial or publication on rejection.

For `lifecycle`, inject `trigger` into the active run. Non-null `cancel` names a concurrent cancel **case ID**. For stop loss assume no containment proof; `cancel:null` means no client request. For lease expiry use a start lease with less remaining time than the wall budget at dispatch. For other stops confirm tree removal. Exit triggers assume an empty tree; `exit_missing` lacks exit status, and commit failure is confirmed nonpublication. Compare subsequent states in order, internal stop attempt, quarantine, reservation and publication flags. These are expected outcomes, not execution traces.

Run `python3 -B fixtures/workbench/test_vectors.py` from the repository root for static fixture consistency checks only. Neither the checks nor the vectors demonstrate live enforcement.
