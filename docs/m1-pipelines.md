# M1 · native result pipelines

Run this example from the unpacked bundle using Linux, QEMU x86-64 and Python 3.
Use the matching ISO, console and disk. Never attach a real drive, sensitive
files or a disk being used elsewhere. Work on a fresh disposable copy only.

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
cp examples/agents.raw "$out/pipe.raw"
q() { python3 -B tools/agents.py --disk "$out/pipe.raw" "$@"; }
q submit sum 10
q pipe primes 1 --when odd
q pipe sum 2
q pipe primes 1 --when even
q run 1
q run 3
q show 1
q show 2
q show 3
q show 4
```

The first run saves 55. The second run starts a fresh VM. Task 2 counts the
16 primes through 55; task 3 sums through 16 and saves 136. Task 4 requires
an even value, so its state is `skipped` and it has no result. There is no
host calculation or copying of operands between stages.

## Controls and limits

* `pipe WORKER SOURCE [--when always|even|odd]` appends a new task with one
  earlier source. The default is `always`. `after` remains an ordering rule
  for literal inputs. See [workflow scheduling](m1-workflows.md) for priorities,
  pause/resume, retry and budgets, and [agents](m1-agents.md) for storage.
* A source must complete successfully. Its full unsigned 16-bit result is
  checked before conversion. Zero and values above 63 are valid possible
  outputs but invalid inputs: the consuming task becomes `rejected`. A false
  predicate becomes `skipped`. Neither outcome calls a worker. Both consume a
  decision but neither counts toward `completed` or `interrupted`; inspect
  `show` to distinguish them. Descendants wait for success; cancel blocked
  descendants explicitly if their source cannot complete.
* A claim stores the resolved operand before dispatch. If a reply is missing
  or invalid the claim remains interrupted. Review before explicit retry. The
  dispatcher verifies route, token, exact SUM formula and a plausible PRIME
  count range, not a mathematical proof of the prime count. Workers and disk
  are trusted. No exactly-once guarantee, external services or language models.
* D25: reuse FILE persistence, private queue, existing scheduler and scalar
  RPC. Only the AGT1 supervisor can launch the dispatcher with the extended
  `X,83,arg` control: source in bits 0–2, worker in bit 3, predicate in 4–5.
  The launch carries bit 8 in RDI; normal byte seeds are unchanged. The disk
  row marks piped input in spec bit 7 and stores the predicate in attempt bits
  6–7. Each disk still supports eight lifetime tasks; each run makes at most
  four scheduling decisions. Do not mix different versions of these tools.

## Verification

```sh
umask 077
out=$(mktemp -d)
python3 -B tests/pipelines.py . "$out/verified"
# Optional rebuild with the K0 toolchain:
sh tools/build-kernel.sh "$out/agents.iso" m1-agents
for role in workspace dispatch sum primes sum-bad; do
  sh tools/build-app.sh "$out/$role.elf" "$role"
done
python3 -B tests/pipelines.py "$out" "$out/rebuilt"
```

`sum-bad.elf` is a negative fixture only. The test temporarily substitutes it
on a new test disk to send an impossible answer with valid routing, then
restores the healthy program without rolling back queue state.
