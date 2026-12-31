# Ecosystem and reuse

[Index](../README.md) · [Decision register](decisions/README.md) · [Roadmap](roadmap.md)

**Proposed integrations, not dependencies.** Rust code is not necessarily freestanding. Before adopting a crate, check its target, transitive dependencies, allocator, threads, OS calls, licensing and failure behavior. Classify it as reusable, requiring a port, host-only or a design reference. No portability test has been performed here.

## Workbench MCP migration

[D25](decisions/README.md#d25--evaluate-the-rusty-ecosystem-before-building-a-replacement) sets the reuse rule. Evaluate `rusty_mcp_server` and `rusty_mcp_proto` from `rusty_mill` revision `26a742a7268dc87f8b8abb0f7a96df31846cca10` for the Linux stdio adapter, not the kernel. Keep HTTP and federation out of this path. The reference is `workbench/mcp/adapter.py`; a patch-submission inbox is a separate interface and grants no execution rights.

An isolated Linux probe with reduced manifests negotiated `2025-11-25`, listed and invoked one read-only tool and denied an unknown tool. It did not exercise daemon grants or establish reproducible packaging. Before replacing the adapter:

1. Build a clean offline package from pinned dependencies and prove it starts without the development checkout.
2. Preserve the current 65,536-byte frame limit, duplicate-key rejection including escaped names, strict fields and serialized dispatch. Upstream defaults are not equivalent: see `rusty_mcp_server/src/stdio.rs` and `rusty_json/src/parser.rs`.
3. Compare discovery, allowed and denied calls for every grant, status, results, cancellation, expiry, revocation and restart against the same daemon using a real SDK. Confirm equivalent evidence and no owner fallback.
4. Exercise the packaged adapter with an external agent. Independently review the change and demonstrate rollback without changing grants or reissuing a run.

## Workbench workstreams

| Stream | Candidate to evaluate | Decision test |
| --- | --- | --- |
| Core | `portable-runtime` | Keep Linux-specific handles out of public contracts. |
| Workspace | `rusty_fuse`, `rusty_vmd_sqlite` | Demonstrate whole-tree rollback independently of any mount. |
| Execution | `rusty_sandbox`, `rusty_agent_gateway` | Reject unsupported restrictions and enforce identical MCP and CLI scope. |
| Experience | Rusty Attest and the graph prototype | Link a displayed outcome to a run and independent evidence without relying on either integration. |
| Kernel | `rusty_wire`, `rusty_std` | Demonstrate a freestanding build before adopting either. |

## Agent Cloud and Agent OS

```text
  Optional host management: Agent Cloud
  Provision VM | enforce host limits | observe from outside
  ========================================================
  Proposed guest: Rusty Agent OS       Standalone machine
  Local policy | service lifecycle    Same OS contracts
  Workspaces   | tool execution       No host controller required
```

Agent Cloud is a product in its own right, not just a hypervisor adapter. Its host remains responsible for host admission, guest isolation, external witnesses and infrastructure recovery. Agent OS manages the resources actually granted to its instance. Guest evidence must not masquerade as an independent host observation.

At `agent_cloud` revision `e379b76`, see `docs/decisions.md` ADR-025 and ADR-029, `docs/launch-contract.md`, `crates/ac-gateway/src/jobs.rs` and `crates/ac-fleet/src/lib.rs`. The existing shell and desktop images are reference environments. **A custom Rust kernel is not a drop-in replacement for a Linux guest image.** Prove boot, transport and lifecycle compatibility separately. QEMU is the initial target, not a claim of Agent Cloud support.

## Rusty Mill candidates

Source paths below refer to `rusty_mill` revision `ec2a60d`. These are inspection starting points, not pinned dependencies.

| Candidate | Reuse hypothesis | First check |
| --- | --- | --- |
| `crates/foundation/rusty_wire` | Bounds-checked message encoding | Build without default `std` support; exercise malformed messages and allocation limits. |
| `crates/foundation/rusty_std` | Common Rust userspace APIs | Identify Linux/Windows assumptions and port one operation to a mock native backend. `no_std` alone does not remove host dependencies. |
| `crates/platform/portable-runtime` | Process, filesystem and terminal contracts | Separate `std` types from semantics; compare supported operations and typed failures. |
| `crates/libs/storage/rusty_fuse` | File view over an object store | Run conformance checks on a host backend, then assess a native IPC adapter. Do not put Linux FUSE in the kernel. |
| `crates/libs/storage/rusty_vmd_sqlite` | Document history patterns | Contrast document revisions with an atomic multi-object workspace restore. |
| `crates/libs/rusty_adk` and `crates/apps/rusty_agent_gateway` | Resident event ordering and external tool routing | Start with host-side examples; verify both paths enforce the same object grants. |
| `crates/libs/rusty_sandbox` | Fail-closed policy semantics | Preserve denial on unsupported restrictions; do not assume Linux enforcement primitives exist. |

### A storage experiment before the kernel boots

```text
  Linux test tools                   Future native clients
         |                                      |
  rusty_fuse_linux                      native IPC adapter
         +------------------+-------------------+
                            |
                 Filesystem / Writable
                            |
                versioned workspace backend
```

`rusty_fuse_vmd` demonstrates a virtual document tree. `rusty_fuse_union` demonstrates a merged view, not an atomic transaction across stores. Test conflicting names, empty directories, stale handles and rename behavior before selecting a workspace representation. The Linux adapter is a test path, not a runtime requirement.

## Optional peers

| Responsibility | Candidate | Boundary |
| --- | --- | --- |
| Workflow and scheduling | Mill Board, Let Em Loose | Define and coordinate work; neither bypasses local admission. |
| Knowledge | Remind-Me, `rusty_multimodal_db_engine` | Authorized knowledge and derived search, not the sole source of workspace truth. |
| Evidence | Rusty Attest | Preserve origin and distinguish reported results from independent observations. |
| Inference | `rusty_provider`, `rusty_llama` | Optional providers behind broker policy; boot without either. |
| Connectivity and replication | `rusty_tailscale`, `rusty_crdt` | Evaluate private connectivity and mergeable observations separately from exclusive leases and policy. |

The initial worker must remain usable without these integrations. Treat t3os as a source of workstation use cases, not a requirement to reproduce passwordless administration or depend on Linux.
