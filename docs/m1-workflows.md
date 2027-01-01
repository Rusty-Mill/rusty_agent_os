# M1 · supervised native workflow scheduling

One `run N` starts one dispatcher, which selects and executes up to N steps in
the same guest. The host does not choose the next task or perform arithmetic.
Use Linux, Python 3 and QEMU x86-64. Use a new disposable copy, never a real
drive or a shared image. Use the matching programs and tools in this bundle.

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
cp examples/agents.raw "$out/flow.raw"
q() { python3 -B tools/agents.py --disk "$out/flow.raw" "$@"; }
q submit sum 20
q submit primes 30
q submit sum 7
q after 3 2
q priority 2 high
q priority 3 high
q pause 2
q run 4
q resume 2
q run 2
q show 1
q show 2
q show 3
```

The first batch completes only task 1 (210). Task 2 is paused and 3 depends on
it. The second batch completes 2 (10) and 3 (28) in order, without another
owner command between steps. Each console invocation boots a fresh VM.

## Rules

* `run 1` through `run 4` bound scheduling decisions, not elapsed time.
  Success, failed attempts and unavailable workers consume decisions. A batch
  ends early when no eligible tasks remain. Inspect `show ID` for state;
  zero completions need not mean an empty queue. `next` is the single-step
  interface. No daemon or automatic restart runs in the background.
* `priority ID high` precedes `normal` among ready tasks. Lowest ID breaks
  ties. `after CHILD PARENT` adds one fixed prerequisite before the first
  attempt. Only earlier IDs are allowed, so cycles are impossible. A child
  waits for successful completion, not simply termination. This gates order;
  outputs do not replace inputs for `after`. Use [pipe](m1-pipelines.md) for data flow. Cancel a blocked child if its parent was
  cancelled. `pause ID` and `resume ID` affect queued work between batches,
  not an executing worker. `cancel ID` also accepts interrupted tasks.
* The dispatcher commits each claim before execution and each completion
  before selecting another task. On worker failure after claim, it keeps the
  task interrupted, skips that worker for this batch and continues independent
  work. On storage uncertainty, stop and inspect before retrying. No automatic
  replay. Explicit `retry ID` retains dependencies and the three-attempt cap.
* D25: reuse the [agent queue](m1-agents.md), FILE commits, kernel budget and
  generation-stamped calls. No new privileged operations. Eight lifetime rows;
  state bits 3–5 hold parent, 6 priority and 7 pause. Attempt bits 2–5 store
  the completion ordinal. Only deterministic Rust workers, not model agents.
  Original console versions do not decode these extended fields.

## Tests and optional rebuild

```sh
umask 077
out=$(mktemp -d)
python3 -B tests/workflows.py . "$out/tests"
# With the K0 toolchain:
sh tools/build-kernel.sh "$out/agents.iso" m1-agents
for role in workspace dispatch dispatch-cut sum primes sum-fault; do
  sh tools/build-app.sh "$out/$role.elf" "$role"
done
python3 -B tests/workflows.py "$out" "$out/rebuilt"
```

`sum-fault.elf` is a test fixture only. Tests install it on an isolated copy,
check the worker exception and subsequent independent request in a CPU trace,
then restore healthy binaries while retaining the actual workspace.
