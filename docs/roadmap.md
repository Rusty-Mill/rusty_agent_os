# Engineering roadmap

[Index](../README.md) · [Architecture](architecture.md) · [Decisions](decisions/README.md) · [Reuse candidates](ecosystem.md)

**Accepted direction:** deliver a usable Linux Workbench while developing the native kernel independently (D21–D23). The order below is a working plan. Board dates are provisional, not delivery promises.

### Locally verified

| Track | Acceptance evidence | Not established |
| --- | --- | --- |
| [Workbench 0.1/0.2](../README.md#workbench--local-service-2041) | A clean build installed and ran as a non-root service. The owner imported independent copies, restarted, checkpointed, compared, branched and restored. Interruption and stale-promotion checks passed. | This is owner-only management, not a qualified workload host. No agent grants, job isolation, protected request audit or power-loss qualification. |
| [K0 Worker](k0.md#boot-the-rust-supervisor-2047) | Two fresh offline QEMU boots answered from the userspace Worker with zero resident starts. The invalid-profile boot reported an error and answered from Recovery only. | No physical hardware qualification, untrusted tasks or multi-tenant isolation. |

These are local acceptance results, not release or tracker closure. Runnable setup and checks are in the linked guides; the `AGENTS.md` update remains outstanding.

## Workbench · MVP 1

```text
Core + Workspace    0.1 CLI ──> 0.2 History ──┐
Execution             └──> Limits + events ───┴─> 0.3 MCP ──> 0.4 Web ──> 0.5 Self-hosting
Kernel              K0 QEMU proof ──> protected IPC ──> native adapter (later)
```

**First action:** create a managed workspace from an approved sample directory using the CLI. It must be immediately inspectable by ID. Refuse unauthorized imports without leaving a partial workspace. Test this before implementing the behavior.

### Release checks

Each increment must install independently from a clean build and retain earlier behavior. Use a disposable Linux VM as the reference; verify the existing-host path without modifying the development host. Document setup, build and tests in README.md and AGENTS.md with the first runnable code.

| Release | Repeatable acceptance check |
| --- | --- |
| 0.1 · Core and CLI | Start as a non-root user, import a fixture twice, edit one copy, restart and inspect both. Verify stable IDs, unchanged original and sibling, and denial outside the approved root. |
| 0.2 · Workspace history | Snapshot, change multiple files, compare revisions and restore. Interrupt a save. Verify the prior checkpoint is consistent and a restore leaves current policy and audit intact. |
| 0.3 · Execution and MCP | Connect an existing agent, discover its scope, run an allowed tool, deny an ungranted operation and enforce timeout. Correlate the run, output and workspace diff. |
| 0.4 · Browser | Find that run in the graph, inspect its workspace and permissions, follow the timeline and cancel an active run. Reconnect and verify the same outcome via CLI. |
| 0.5 · Integrated MVP | Assign a change to a managed copy of Workbench itself. Review tests and diff in the browser. Exercise both acceptance into a reviewable branch and rejection with restore. Verify the source tree and installed service are unchanged in both cases. |

No release here requires resident inference, Agent Cloud, a custom kernel, distributed scheduling or semantic indexing. A Linux proof does not establish native isolation.

## Independent kernel gate K0: boot a quiet Worker

**User action:** boot the same Rust image twice in fresh, headless x86-64 QEMU instances, with only a serial console and no network, model or provider credentials.

**Expected result:** a minimal userspace supervisor reports its selected Worker profile over serial, answers a local status request and waits. It starts no resident agent. A kernel banner alone is not success.

**Failure case:** an explicitly invalid profile must not silently become Autonomous or Hybrid. Report a distinct configuration error, start no agent and keep recovery available. An absent profile selects Worker; an invalid profile is not an absent one.

### Repeatable acceptance check

1. Write the host-side behavioral test first. Require a fresh guest, captured serial transcript and bounded timeout. Demonstrate failure before adding the image behavior.
2. Boot with no profile, request status, and assert Worker readiness, zero resident executions and a responsive supervisor. Repeat from a fresh disk and compare the semantic results, not timestamps.
3. Boot the same image with an invalid profile. Assert the configuration error, recovery access, no normal readiness and zero resident executions.
4. Fail the harness on a panic, timeout, unexpected agent start or missing response. Retain the image ID, configuration and transcripts. Destroy disposable guests after each case.
5. With the first runnable change, document the toolchain, setup, build and test commands in README.md and AGENTS.md. Verify them from a clean checkout.

The [K0 boot guide](k0.md) records the prototype's boot protocol, serial interface, toolchain and initial memory layout. Those choices are scoped to the trusted QEMU demo; they do not settle the design for hostile tenants.

## Delivery dependencies

Start the trust and platform contracts alongside the independent native boot harness. After the daemon, persistence of run events can proceed alongside the CLI. Once workspace copies exist, snapshot and execution work can proceed in parallel. Browser inspection needs workspaces and events; owner actions also need the scoped execution path. Package the combined service before running the self-hosting demonstration.

## Longer-term technical checks (proposed, not release numbers)

| Gate | Depends on | Evidence required before advancing |
| --- | --- | --- |
| K0 · Boot and supervisor | Boot choices above | Pass the Worker test including the negative case. |
| M1 · Protected execution | K0 | Two isolated tasks exchange an authorized IPC message. Deny an unauthorized operation, revoke a grant and prove a failed service can restart without losing its peer. |
| M2 · Workspace and recovery | M1, storage experiment | Snapshot a tree, edit multiple objects, interrupt a write and recover a coherent version. Restore without changing audit history or granting stale access. Trial a bad image and recover without AI. |
| M3 · Agent operation | M1–M2 | Resident and external clients request the same tool under different scopes. Reject excess authority and budget. Inspect and replay an execution without repeating its effects. |
| M4 · Federation and reuse | M3, transport decisions | Run one identity on two OS instances. Delegate a bounded job, disconnect, enforce expiry, reconnect and reconcile without a duplicate effect. Test provider refusal. |
| M5 · Distribution and learning | M2–M4 | Rebuild from composed blueprints, refuse a conflicting profile, verify a module independently and prevent a collective from exceeding its descendant budget. |

## Parallel investigations

- **Storage:** use the [host-side filesystem experiment](ecosystem.md) to test atomicity before committing to a native adapter.
- **Portability:** test a freestanding crate and one native service boundary before choosing an SDK. Compare IPC overhead with a narrowly delegated buffer, not an unrestricted hardware grant.
- **Management:** test whether an owner can identify a blocked run, inspect the requested data transfer and deny it from the graph, inventory and timeline views.

## Later product targets (proposed)

After Workbench 0.5, evaluate Agent Cloud Linux guest integration (MVP 2), resident autonomy (MVP 3), multi-agent collaboration (MVP 4), the native backend (MVP 5) and federation (MVP 6). Bring native integration forward if it passes the shared contracts early. These are not dated commitments.

Agent Cloud integration requires its own compatibility demonstration. Bare-metal support starts with one selected machine, a recovery path and a disposable test environment. Neither blocks the first QEMU proof. No physical-host settings should change during the initial work.
