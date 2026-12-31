# Architecture decision register

[Index](../../README.md) · [Architecture](../architecture.md) · [Roadmap](../roadmap.md)

**Accepted** means owner agreement on direction, not implementation or validation. **Proposed** means a candidate to test. **Open** means a choice still needs evidence or owner input. The alternatives below are not the selected default; some remain useful in narrower contexts. Keep these IDs stable. Record a superseding decision and its rationale rather than erasing history.

## Accepted · Foundation

### D01 · Build a portable Rust OS

Build the kernel and userspace in Rust, not a Linux distribution or a mandatory host daemon. Controlling the application interface is part of the experiment. Start headless on x86-64 in QEMU, isolating hardware-specific code for future bare metal. This avoids paying for broad driver support before the kernel works. Other CPUs and low-level exceptions are not selected.

### D02 · Protect mechanisms in an agent-agnostic microkernel

Keep memory isolation, scheduling, interrupts, local IPC and capability enforcement in the kernel. Userspace knows agents and supplies services. Borrow exokernel-style delegation for selected resources. A monolithic kernel enlarges the privileged failure domain; a pure exokernel would push too much common work into applications. Neither a single-purpose unikernel nor a multikernel is the baseline.

### D03 · One image, configurable operation

Support single or multiple agents and resident or external execution. Worker waits by default; Autonomous starts configured residents; Hybrid supports both paths. Separate configuration from image production so an unattended boot never implies permission to start an agent. No required model, desktop or coordinator.

### D04 · Immutable core, dynamic capabilities

Use native Rust for system components, WASM as the preferred portable extension format and delegation for conventional workloads. Keep persistent state separate. This avoids a mutable installation and the need to port every application before useful work is possible. A runtime format is not a permission grant.

## Accepted · Governance and identity

### D05 · Separate policy, enforcement and administration

Owners define policy. Deterministic services enforce it even if no agent runs. Optional supervised administrators may provision, pause, quarantine, terminate or rebalance agents within explicit limits. Support standing and temporary grants, revocation, audit and bounded delegation. Tools receive only required rights. No agent can expand its own authority, disable enforcement or alter protected history. This permits unattended maintenance without unrestricted agent root access.

### D06 · Address objects without conferring rights

Treat manageable resources as typed, capability-protected objects. Persistent documents, ephemeral processes and virtual views have different lifecycles. Support stable IDs, hierarchical aliases and authorized queries over local and remote resources. Check use separately from discovery. Object ownership and grants survive a rename; a path or guessed ID is not authority. Apply the same rule to metadata and links.

### D07 · Separate identity from execution

Preserve identity across model changes, suspension and authorized migration. Support local, portable and federated identity without requiring a central server. Allow concurrent instances of one identity across multiple OS instances, including on one host. Give each execution a distinct ID, working context and grants. Reauthorize access and reissue credentials at the destination. Distinct clone and fork identities preserve lineage without silently duplicating authority.

### D08 · Keep working state local and reconcile explicitly

Separate scratch, private working context, persistent agent memory and collective knowledge. Continue authorized offline work with a local journal. Deduplicate observations, preserve sources and retain conflicts rather than using last-writer-wins everywhere. Exclusive assignments require coordination; authoritative policy updates cannot be replaced by ordinary memory merges. This trades immediate global consistency for bounded offline autonomy.

## Accepted · Communication and resources

### D09 · Unify messaging, not failure semantics

Provide typed, asynchronous, capability-checked messaging over local IPC, host transports and networks. Support requests, events, streams, optional durable delivery and protected local shared memory. Address agents, particular executions, groups, topics and services. Resolve locations in userspace; expose delay, unavailability and unknown outcomes. A delivery receipt is not task verification. Avoid a mandatory central broker.

### D10 · Federate resources by consent

Support peer-to-peer and coordinated operation, overlapping memberships and expiring task federations. Distinguish discovery, authentication, authorization and federation. Share each resource by opt-in; the provider retains final control. A broker places work using privacy, locality, cost, reliability and performance constraints. Prefer moving work over moving an identity. Bound allocations by leases, quotas and reclamation; meter compute, storage, network and inference. A global controller cannot override local policy. Specific scheduling algorithms remain open.

## Accepted · Storage and operations

### D11 · Store objects, expose multiple views

Use versioned, content-addressed storage with distinct logical object, revision and immutable content identities. Expose files and objects; derive optional semantic indexes. Keep typed relationships and provenance in the storage service, not a kernel graph database. This retains history across moves and avoids treating an inference or search index as authoritative. Distinguish removal from a view, archival and authorized purge of unprotected content. Retention and collection must honor protected references.

### D12 · Recover entire managed workspaces

Support automatic consistent checkpoints, copy-on-write branches, diff, restore and controlled promotion without requiring Git. Preserve failed states for diagnosis. Per-file history alone cannot restore a coherent tree. Scope recovery to managed data, not credentials, current authority, audit history or external effects. Retention limits and concurrent writer behavior need explicit tests.

### D13 · Recover without AI

Verify an authorized image in the inactive A/B slot and promote only after trial health and compatibility checks. Revert safely on failure. Provide independent Rust recovery media or an independently bootable recovery environment. Recover at the smallest appropriate level: service, execution, workspace, image or instance. In-place upgrades alone cannot handle an unbootable primary system.

### D14 · Make execution inspectable and replayable

Capture structured metrics, events, traces, protected audit records and independently verifiable evidence. Apply privacy and retention controls. Reconstruct execution from recorded inputs, results and checkpoints without invoking a model or repeating side effects. A fresh execution requires fresh authorization. Logs and agent assertions alone do not prove success.

### D15 · Put the graph outside the mandatory core

Use graph-first administration with inventory and timeline views onto the same authorized objects. Support human intervention, approvals, takeover and scoped emergency stop. Keep a minimal local console for disconnected recovery. Graphical clients and programmatic adapters use the same services so headless operation remains possible. The prototype is a design reference, not a running OS.

## Accepted · Extension and collaboration

### D16 · Allow extension, not autonomous changes to trust

Resolve requested functionality from installed, registry, offline or remote sources. Verify signed, versioned modules and dependencies; isolate, lease, release and roll back activation. Agents may acquire approved modules within budget and develop, test and propose new ones. Independent verification and authorization govern trusted promotion. A signature establishes origin, not entitlement. Core changes follow the OS update path.

### D17 · Broker intelligence as an optional resource

Support capability-based and explicit model requests across embedded, local, host, federated and external providers. Deterministic eligibility checks enforce privacy, compatibility and cumulative budget before optimizing cost or latency. Refuse or wait rather than silently crossing a privacy boundary. Support routing, escalation, parallel candidates, critique and synthesis under one agent budget. Consensus cannot substitute for verification. Core operation must survive loss of inference.

### D18 · Make collectives and agent creation explicit

Give persistent and temporary collectives addressable identities, membership, channels, workspaces, budgets and governed memory. Allow nesting, overlap and authorized autonomous formation and dissolution without pooling privileges. Keep orchestration strategies outside the kernel. Instantiate, compose, clone or fork under approved constraints; record lineage and enforce descendant-wide budgets and depth limits. Default to objective-bound lifetime. Parent-bound is optional; independence needs separate authorization. This avoids both orphaned authority and mandatory permanent supervisors.

### D19 · Evaluate improvements in context

Version behavior and skills. Isolate experiments, test regressions, retain evidence and support rollback. Share verified improvements across authorized environments, leaving adoption local. Assess proficiency against task difficulty, configuration, recency and verified outcomes. Allow supervised learning. Require formal, revocable certification for designated high-consequence work and revalidate when relevant configurations change. Neither reputation nor certification grants permissions.

### D20 · Package and reconcile declarative environments

Use an open, versioned artifact specification with typed manifests, content-addressed dependencies, provenance and thin, complete or hybrid distribution. Compose templates from independently versioned components rather than deep inheritance. Blueprints instantiate new identities, capsules transfer existing identities, checkpoints reconstruct execution lineage. Cover agents, collectives, modules, knowledge and environments. No automatic credential or grant transfer.

Compose base and specialized environment profiles. Detect conflicts before activation. Deploy fresh, reconcile drift or restore authorized persistent state. Deterministic reconciliation applies only permitted corrections and records exceptions; explicit administrative operations remain possible. This separates reproducibility from blindly copying a live installation.

## Accepted · Product delivery

### D21 · Deliver Workbench and the native kernel in parallel

Ship the agent environment on Linux while developing the native Rust kernel independently. Integrate with Agent Cloud incrementally. Waiting for the kernel would postpone feedback from real agent work; building only for Linux would abandon D01. Keep portable contracts separate from host adapters. Exercise the same behavior on both backends when the native one is ready. A dedicated Linux VM is the reference deployment, not a required hypervisor or a claim that Agent Cloud supports our kernel. Support existing Linux hosts as well.

### D22 · One headless service, three clients

MVP 1 is Rusty Agent OS Workbench. Use a browser as the primary human interface, MCP for existing agents and a CLI for administration and automation. Share authorization, object identities and events across all three rather than building separate execution paths. A desktop application, a resident model and a distributed controller are not prerequisites. Release usable increments from 0.1 through 0.5.

### D23 · Use Workbench to develop its successor

The first real workload is a change to this project in a managed copy. Keep the original checkout, installed service and release authority outside the development agent's write scope. Build and test separately; only an approved release may replace the running installation. This tests recovery on real work without making the supervisor dependent on an experimental build.

### D24 · Workbench MVP 1 trusts one owner, not the workloads

Model B: trust the host administrator, host kernel and Workbench enforcement services. Restrict each agent independently. Treat imported code, tools, outputs and child processes as untrusted. A common owner does not grant access to another agent's resources. Refuse execution when required controls cannot be enforced. The original checkout, policy, audit records and running installation remain outside agent write access.

Model A (trusted workloads) cannot protect the supervisor while agents develop its successor. Model C (multiple mutually isolated owners) requires separate tenancy guarantees and is deferred. This decision defines the required boundary; it does not certify a Linux runtime.

### D25 · Evaluate the Rusty ecosystem before building a replacement

For a new capability, check [existing Rusty components](../ecosystem.md) first. Record the candidate and revision, the contract it would replace, and the smallest test that proves it works on the intended target. Prefer reuse when the component meets that contract. If it falls short, record the gap and choose a narrow adapter, an upstream change or a local implementation. A Linux build does not qualify a component for the native kernel.

This avoids maintaining duplicate protocol and runtime code without making every ecosystem component a mandatory dependency. Neither a shared name nor a successful build justifies weakening isolation, offline builds, rollback or owner control. Workbench retains authority over grants, execution and promotion.

Start with Rusty MCP for Workbench stdio. Keep the existing adapter active while the Rust implementation is opt-in. Switch only after the [migration checks](../ecosystem.md#workbench-mcp-migration) pass. Protocol compatibility alone is not approval to deploy.

## Proposed and open

- **Proposed:** the [reuse candidates](../ecosystem.md), wiring diagrams and [milestone order](../roadmap.md). No dependency is approved merely by appearing here.
- **Open:** boot protocol, memory layout, driver placement, IPC ABI, revocation mechanics and the precise threat model for mutually untrusted tenants.
- **Open:** on-disk format, snapshot consistency protocol, package schema, offline lease semantics, transport protocols and signing infrastructure.
