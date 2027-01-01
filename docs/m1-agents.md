# M1 · persistent agent task queue

`m1-agents` runs a native dispatcher and two deterministic workers. These are
small Rust programs, not language models. The owner submits bounded tasks and
starts one eligible task per `next` command. No network, model API or host task
executor is involved. Use Linux with Python 3 and QEMU x86-64. Use only new
disposable virtual disks; never use real drives, sensitive data or concurrent
writers. The example disk is separate from the Journal package demo.

## Run the unpacked example

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
cp examples/agents.raw "$out/jobs.raw"
queue() { python3 -B tools/agents.py --disk "$out/jobs.raw" "$@"; }
queue agents
queue submit sum 20
queue submit primes 30
queue submit sum 7
queue cancel 3
queue next
queue next
queue show 1
queue show 2
queue show 3
```

Each command boots a fresh guest. Expect results 210 and 10, then a cancelled
record with no result. `sum N` sums 1 through N; `primes N` counts primes up to
and including N. Inputs range from 1 to 63. Task IDs 1–8 are never reused on
the same disk. Completed and cancelled tasks keep their slots so history cannot
be silently evicted. To start another queue, install on a **new** path:

```sh
python3 -B tools/install-runtime.py --agents --allow sum "$out/sum-only.raw"
python3 -B tools/agents.py --disk "$out/sum-only.raw" agents
```

The installation options are `both` (default), `sum`, `primes` or `none`.
Registration is static in the AGT1 catalog. Discovery checks each permitted
live endpoint and its capability reply. Permissions limit which worker the
dispatcher can call, not which images boot. The operator and installed
executables are trusted. This is not publisher authentication or a sandbox
for arbitrary programs. RUN1 package updates do not apply to AGT1.

## Record read compatibility

Use the matching console, `agents.iso` and installed `dispatch.elf` for `show`,
`pause`, `resume` and `priority`. The disk record format is unchanged. AGT1
adds generation-checked `Q` polling: `Y` carries a successful record byte
(dispatcher exit `0x800 | byte`); `E` carries status (`0x700 | code`), including
240 for missing and 244 for workspace failure. The original `A` and `S` replies
are unchanged; legacy `S` cannot distinguish data from errors. The new console
refuses untagged record data rather than guessing. Older ISOs do not support
`Q`; older installed dispatchers do not tag successful reads.

## Task semantics

* FILE (41) owns disk I/O. The dispatcher (83) alone accesses its private
  `jobs` file. Workers SUM1 (96) and PRIM (97) have neither file nor raw disk
  grants. They receive tagged scalar requests; results match the endpoint,
  request tag, task ID and attempt. The host console reads guest exit values,
  not disk records. The worker arithmetic and queue transitions run in guest.
* `next` selects the oldest eligible ID at the highest priority. See
  [workflow scheduling](m1-workflows.md) for `run`, pause and dependencies. Before dispatch it commits `running`
  and increments the attempt count. A second commit publishes the result and
  `done` together. A saved running claim on a fresh boot appears as
  `interrupted`; no result is inferred. Inspect it with `show ID`. Use
  `retry ID` to explicitly requeue, or `cancel ID` to abandon it. At most
  three attempts are allowed. A retry keeps the original ID and priority.
* Cancellation applies to queued or interrupted work, not a concurrent kill.
  An interrupted worker may already have acted. Retry is not exactly-once
  execution. No automatic retries or background processing. Logs are state
  transitions, not timestamps or a general audit journal.
* D25: reuse the [native runtime](m1-runtime.md), live directory, fixed FILE
  window and [workspace](m1-workspace.md) rather than add an in-kernel queue.
  Each 8-byte record stores a worker/input byte, state, attempt count, 16-bit
  result and 24-bit transition log. One 64-byte file write commits all rows.
  Unlike ordinary workspace recovery, an ambiguous or damaged checkpoint pair
  can prevent the agent volume from mounting rather than replay stale queued
  work. Preserve a refused disk for inspection. CRC is not authentication;
  restoring old images can undo history. No real power-loss guarantee.

## Verify or rebuild

```sh
umask 077
out=$(mktemp -d)
python3 -B tests/agents.py . "$out/checks"
# Optional rebuild in the K0 toolchain:
sh tools/build-kernel.sh "$out/agents.iso" m1-agents
for role in workspace dispatch dispatch-cut sum primes; do
  sh tools/build-app.sh "$out/$role.elf" "$role"
done
python3 -B tests/agents.py "$out" "$out/rebuilt"
```

The tests deliberately alter fresh fixture disks. `dispatch-cut.elf` is a
fault-injection dispatcher, never part of a normal install. Tests check the
CPL3 interrupt trace for durable claim, worker request, answer and dispatcher
fault before completion. They restore the normal executable without changing
the tested workspace, then verify recovery on fresh boots.
