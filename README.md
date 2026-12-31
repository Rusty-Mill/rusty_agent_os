# rusty_agent_os

## K0 · native boot harness (#2045)

Use Linux, Python 3.11+ (stdlib only) and an executable temporary directory.
There is no build step for this host tool. From the repository root:

```sh
python3 -B -m unittest discover -s tests -v
python3 tools/k0.py --help
```

Tests launch **process fixtures**, not a VM. `test_banner_is_not_worker` checks
that an otherwise clean banner-only process turns the Worker gate red (exit 1,
`missing readiness`). `test_worker_red_gate_no_status` rejects readiness without
a reply. Passing tests do not establish K0. No kernel or ISO build is included.

For a real run, use a disposable Linux VM with `qemu-system-x86_64`, TCG and
SeaBIOS provisioned, no secrets and a trusted, immutable boot ISO at
`build/k0.iso`. Use an unprivileged account and a new output path each time:

```sh
python3 tools/k0.py build/k0.iso k0-run --timeout 15
```

Exit 0 requires all three exchanges. Exit 1 means a failed behavioral check;
inspect the transcript before attributing silence to the guest. Exit 2 covers
invalid inputs, missing prerequisites, host I/O or nonzero emulator exit.
Preflight failure is **not** a failed boot. After each case the harness atomically
replaces `k0-run/results.json`. Its `cases` array records the ISO SHA-256, argv,
requested profile, timeout, request if sent, status if acknowledged and verdict.
`incomplete` stays true until all three cases finish, regardless of verdicts.
The final report also goes to stdout. A run interrupted before the first case
finishes may have no report. Raw guest output is in `<case>.serial`; QEMU
diagnostics go to `<case>.stderr` separately.
Treat logs as untrusted data. Keep them outside version control.

### Proposed image contract

* Headless x86-64 PC, one emulated CPU, 128 MiB RAM, legacy BIOS, read-only
  IDE CD (El Torito, no emulation). The image owns its loader: collect the BIOS
  E820 map, establish long mode, stack and page tables, then enter freestanding
  Rust (`x86_64-unknown-none`). Reserve the low MiB, firmware holes, loaded
  segments, boot data, stack and tables; allocate only from remaining usable
  ranges. Do not assume contiguous RAM. No writable disk, network, shared
  directory, monitor, model or provider access. COM1 is the only console.
* Each case gets a fresh process and RAM. `worker-1` and `worker-2` omit the
  profile entirely (`null` in JSON). Both must match the same exact Worker
  status, ignoring diagnostics, timing and request IDs. `invalid` adds the
  QEMU fw_cfg file `opt/raos/profile` with ASCII value `INVALID`. Missing means
  Worker; malformed means configuration error and recovery, never fallback.
* COM1 (0x3f8), 115200 8N1, ASCII lines, LF or CRLF, no echo. Reserve `K0 ` for
  protocol records. A userspace supervisor must emit the indicated startup
  lines, wait for a host request and echo its fresh 16-hex-digit ID in the reply.
  The direction labels below are not sent.

```text
worker guest   K0 READY Worker
host           K0 STATUS <id>
worker guest   K0 STATUS <id> Worker executions=0

invalid guest  K0 ERROR invalid-profile
invalid guest  K0 READY Recovery
host           K0 STATUS <id>
invalid guest  K0 STATUS <id> Recovery executions=0
```

`executions` counts resident starts since reset, not just current agents. Emit
`K0 AGENT START` on every start and `K0 PANIC` on panic. The harness rejects
both (including any case-insensitive `panic` substring), out-of-order or unknown
protocol lines, early exit, serial output over 64 KiB and missing replies. The
per-process deadline (default 15 seconds, maximum 300) includes 100 ms of
observation after status. Before passing, the harness drains queued serial,
rejects partial protocol records and checks the process is still live. After a
fatal marker it captures up to 100 ms more diagnostics without changing the
verdict. Both drains respect the same deadline and 64 KiB transcript cap.
A broken request pipe does not stop serial collection. At EOF the harness waits
up to the remaining deadline for an exit status to distinguish emulator errors.

The host kills and reaps each emulator, including on SIGTERM cancellation.
SIGKILL cannot be handled: killing only the harness that way can leave QEMU
running. The gate checks only the observed interval and relies on honest guest
reporting; it cannot establish privilege separation, long-term inactivity or
isolation against hostile code.
