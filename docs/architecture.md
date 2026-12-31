# System architecture

[Index](../README.md) · [Decision register](decisions/README.md) · [Proposed tests](roadmap.md)

**Status:** agreed boundaries, illustrative wiring. Boxes describe responsibilities, not a fixed process layout, protocol or implemented component.

## First deployment · D21–D23

```text
   Owner browser         CLI            External agent via MCP
          |               |                       |
          +---------------+-----------------------+
                          v
             Workbench management service
           policy | workspaces | runs | events
                          |
               Portable platform contracts
                  /                    \
       Linux adapter now          Native adapter later
       Dedicated VM first         Independent QEMU track
```

The Linux host supplies enforcement primitives until a native backend passes the same checks. Deny operations that require unavailable controls. The live service, source tree, policy and audit data stay outside the agent's writable copy. A selected change can become a review artifact, never an in-place upgrade. The diagram below describes the **native target**, not prerequisites for the Linux release.

## Where authority lives · D01–D06

```text
  Owner console / graph       External agent       Resident agent
            |                       |                    |
            +----- authenticated ---+                    |
                         |                               |
                         v                               v
             Management and typed messaging services
                         |     check caller, object, action
          +--------------+-------------------+
          v              v                   v
    Agent services   Workspace service   Resource broker
    roles, models    objects, history    leases, placement
          |              |                   |
          +--------------+-------------------+
                         v
         Isolated native services / WASM / remote adapter
  ------------------ protection boundary ------------------
    Rust microkernel: memory, scheduling, local IPC,
    isolation, interrupts and protected resource grants
  ---------------------------------------------------------
            x86-64 virtual hardware first; physical later
```

The owner sets policy. Deterministic services check that policy; the kernel protects the underlying resources. The graph, CLI, administrator and agent tools do not bypass those checks. Shared services are the default. A specialist can manage a narrowly granted resource directly, not every resource on the device.

A Worker starts services and waits for authorized requests. Autonomous starts configured agents; Hybrid also accepts authorized remote work. All profiles retain local recovery controls. Agent frameworks and graphical clients are optional.

## Which identity is acting? · D05–D08, D17–D19

```text
                 One persistent agent identity
                     /                   \
          Execution 01                Execution 02
          Agent OS A                  Agent OS B
          private context             private context
          read + write                read only
                     \                   /
                    Authorized shared memory
```

A and B may share a physical host. An agent is not its runtime, model, task, execution or OS instance. Each operation uses an explicit execution and membership context. Joining two teams does not combine their privileges. A new clone or fork has a distinct identity; moving an existing identity requires destination authorization.

Scratch data is disposable. Working memory is private to an execution. Agent memory persists across authorized executions. Collective knowledge belongs to the collective. Reconcile offline observations with attribution; retain conflicting conclusions for review. An expired assignment or grant cannot be renewed by merging a journal.

## A remote build · D06–D10

```text
  OS A: requesting execution                 OS B: resource owner
  discover authorized capacity  ---------->  report eligible resources
  request scope + budget        ---------->  check local policy and quota
  verify data may leave A       <----------  offer scoped lease or refuse
  submit authorized input IDs   ---------->  fetch permitted inputs, execute
  inspect result and evidence   <----------  return result references
  verify acceptance separately               release capacity on expiry
```

Discovery is not a grant. A broker can invoke an existing service, send a bounded workload or reconstruct an execution from a compatible checkpoint. A workload manifest can name a module, authorized input objects, required runtime, permissions and budget. No transparent live migration is assumed.

A lost reply means **outcome unknown**, not failure. Reconcile before retrying operations with external effects. If authorization cannot be refreshed, wait or refuse. Peer communication can continue without a coordinator only within valid local policy and leases. Federation expiry ends its sharing rights, not ownership of unrelated local data.

## Data and recovery · D11–D14

```text
   Paths / file view      Object API       Semantic search
            |                 |            (derived index)
            +-----------------+------------------+
                              v
               Authorized workspace revisions
                   /                      \
       Object IDs and typed links       Immutable content IDs
       origin, run, evidence            deduplicated bytes

   S0 ---- S1 ---- S2 (failed build, retained)
             \
              S3 (new active revision restored from S1)
```

A snapshot must describe one consistent managed tree, including names and metadata. A restore creates a new active state; it does not revive expired rights, rewrite audit history, roll back another branch or unsend data. A live database may need an application checkpoint first. Derived views, graph edges and search results must respect object permissions.

Image recovery is separate: verify an inactive image, trial boot, check service health and state compatibility, then promote or revert. A fallback image is insufficient if a migration destroyed its readable state. Preserve a compatible recovery point and an independently bootable repair path.

## What the owner sees · D14–D20

The graph connects an agent to its execution, workspace revision, requested lease, destination and result. Inventory lists those same objects; the timeline reconstructs events. A useful approval shows the exact input, destination, duration, cost ceiling and consequences of denial. Replay reads captured evidence; repeating an operation is a new authorized action.

The intelligence broker and collective coordinator are userspace clients of these services, not alternate authority paths. A model can propose a module or a plan. Independent checks govern promotion. A blueprint describes desired state; reconciliation cannot grant a permission merely because a package requests it.
