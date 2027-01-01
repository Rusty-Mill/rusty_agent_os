# Native M1 · four-process service directory

This opt-in experiment runs four isolated application instances on one
QEMU CPU. Two copies of the provider ELF and two copies of the consumer ELF
have separate code, data, stacks and page tables. The supervisor is separate.
The owner supplies all images and grants at boot. Use only the included test
programs; this is not an authenticated installer or a hostile-code sandbox.

The same live image also runs `LOGS` and `CONF` as separate applications.
The [system service example](#system-services) uses two client processes.

## Run the prebuilt package

Unpack on Linux with Python 3 and `qemu-system-x86_64` on PATH. Run from
the package root as an unprivileged user:

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
python3 -B tests/directory.py directory.iso logger.elf settings.elf "$out/system" --system agent.elf
python3 -B tests/directory.py directory.iso provider.elf consumer.elf "$out/normal"
python3 -B tests/directory.py limited.iso provider.elf consumer.elf "$out/limited" --pressure
python3 -B tests/directory.py directory.iso provider.elf consumer.elf "$out/live" --live
python3 -B tests/directory.py limited.iso provider.elf consumer.elf "$out/live-pressure" --live --pressure
```

The probes boot a read-only CD with no network and retain QEMU interrupt
traces and directory files. Two requests must be outstanding before either
provider replies. Tests also direct both consumers to the same provider,
move the bindings, replace a batch and deny a guessed handle. The normal
case has two distinct services, not four distinct executable binaries.

## Rebuild offline

With the [K0 tools](k0.md), including Rust's freestanding target:

```sh
umask 077
out=$(mktemp -d)
sh tools/build-app.sh "$out/provider.elf" provider
sh tools/build-app.sh "$out/consumer.elf" consumer
sh tools/build-kernel.sh "$out/directory.iso" m1-directory
sh tools/build-kernel.sh "$out/limited.iso" m1-directory-pressure
python3 -B tests/directory.py "$out/directory.iso" "$out/provider.elf" "$out/consumer.elf" "$out/normal"
python3 -B tests/directory.py "$out/limited.iso" "$out/provider.elf" "$out/consumer.elf" "$out/limited" --pressure
```

## Boot contract

Use `opt/raos/profile=Launch`, four `opt/raos/app0` through `app3` files
and a 36-byte `opt/raos/directory` file. ASCII `DIR1` precedes four 8-byte
records bound to the four file positions. Each record is a unique nonzero
ID, tick budget (1–8), allowed-provider mask, zero reserved byte and four
name bytes. An all-zero name means consumer. Provider names are unique
uppercase ASCII letters/digits. Providers cannot hold outbound grants. Bit
i permits lookup and invocation of the provider in position i. A boot must
include both roles. Example `examples/four.directory`:

| Position | ID | Role | Allowed destinations |
| --- | --- | --- | --- |
| 0 | 41 | PLUS (add 7) | none |
| 1 | 72 | TIM3 (multiply by 3) | none |
| 2 | 83 | consumer | PLUS |
| 3 | 96 | consumer | TIM3 |

A failed manifest or image check publishes nothing. The peer announces
`DIR1 ` and four binary IDs or four zero bytes. Four seed bytes admit a
batch. An admission failure returns `DENIED` plus LF, releases all frames
and runs no job. A completed batch returns four status/value pairs in slot
order: E plus exit byte, F or T plus zero for fault or timeout. Provider
seed 1 adds seven, 2 triples, 3 serves two additions, 4 faults after receipt.
Consumers select the first visible name in PLUS/TIM3 order, or the last
when the high seed bit is set. Values 250–252 are negative-test probes.

## Register protocol and limits

INT 81h uses RAX: high nibble 6 lookup, 7 request, 8 poll, 9 reply. Bits
59–48 must be zero; bits 47–32 carry destination ID and batch epoch for
request/reply, zero otherwise. Low 32 bits carry the big-endian name,
payload, or zero for polling. Lookup returns `0x10000 | handle`. Delivery
stamps the sender handle from the current kernel stack. Success is `0x320`,
denial `0x300`, empty `0x322`, lost service `0x323`. Each consumer has one
outstanding call. A reply is accepted only from its assigned provider after
receipt. A completed reply stays available to the original consumer even if
the provider exits. Unanswered calls close on provider loss. Polling uses
slot order, not arrival order. No durable delivery or fairness is promised.

`DIR1` remains batch-only. Use `LIV1` below for independent processes on
these same ISOs. The [two-slot registry](m1-registry.md) is a separate wire
protocol. Discard all handles at reboot.

## Live mode: LIV1

Change only the directory magic to `LIV1` (see `examples/live.directory`).
A validated table authorizes the trusted serial peer to start each binding
repeatedly until revoked. No applications are started automatically. The
peer sends `LIV1 ` followed by four one-byte IDs. Commands consist of one
ASCII letter, a binary ID and one argument byte. Replies are two bytes.

| Command | Argument | Effect |
| --- | --- | --- |
| N | seed | Independent start; H plus generation |
| V | seed | Provider only; like N with one automatic retry on fault |
| G | zero | H plus last admitted generation, not proof of liveness |
| S | generation | B running or W parked plus charged ticks, E plus result, or F/T/C/R plus zero |
| A | zero | Current state and generation (I and zero before first start) |
| F / T / J | zero | Command letter plus fault / CPU timeout / successful automatic restart count |
| K | generation | Cancel only at a blocked receive, returning C and zero or denial |
| C | generation | Cancel a live task, allow later replacement |
| R | generation | Stop if running and revoke this binding until reboot |

C and R echo the command and zero. Refusals return D and zero. Generations
1–255 are unique per boot; an allocation failure spends none. Only the peer
restarts a provider. A second fault, timeout, cancellation, revocation or
ordinary exit cannot trigger another attempt. A fresh generation receives
no prior calls. This cannot undo side effects of a delivered operation.

Example: hex `4e 29 0a` starts PLUS with seed 10. `4e 53 0c` then starts
consumer 83 with operand 12. In a fresh boot their handles are 1 and 2.
After completion, `53 53 02` returns `45 13` (exit result 19). Provider
seeds 10/11 serve addition/tripling until stopped or out of CPU ticks. Test
seeds 12–15 exercise fault on operand 12, late response, startup crash and
delayed dequeue. Consumer seed 240 tests expiry followed by a fresh call.

Live requests and replies carry a nonzero tag in bits 55–48. Tags increase
per consumer generation; the kernel checks the delivered request, replying
provider, caller generation and tag. Bits 59–56 stay zero. Opcode B with
zero operands identifies live mode (`0x330`). Opcode A with argument zero
parks a provider until a request arrives. It cannot park with an unanswered
delivery. For consumers, A with argument 1–8 waits on an outstanding call.
Only timer interrupts charged to the target provider while waiting count;
this is not wall time. Expiry (`0x326`) withdraws pending work or invalidates
a late reply. A queued reply wins. Other providers cannot drain the deadline.

Sleeping processes retain mappings but consume no execution ticks. When
all sleep, the peer waits for input. This is a bounded demonstration: four
static bindings, one outstanding call per consumer, no durable queue, no
unbounded service lifetime, no automatic consumer replay.

D25: reuse K0 boot and Recovery, checked ELF snapshots, the M1 frame pool,
round-robin context switching and scalar trap transport. The application
operations remain in userspace. No external codec or dependency is needed.
Snapshots occupy 0x10000–0x1bfff. Root addresses are 0x2c000, 0x30000,
0x70000 and 0x74000. Kernel stack tops are 0x50000, 0x40000, 0x88000 and
0x90000. Each app uses three frames. The pressure image limits the pool to
11 usable frames so the last stack allocation fails before first dispatch.

## System services

The trusted serial peer can query health without sending traffic to the
application. `A` reports scheduler state, not application responsiveness.
`F`, `T` and `J` accumulate per binding across generations, saturate at 255
and reset at reboot. `J` excludes failed admissions and manual starts. `K`
checks up to 32 times for a parked receive, advancing the scheduler between
checks. It never cancels a replacement. It does not roll back a delivered call.

From source, in the K0 build environment:

```sh
umask 077
out=$(mktemp -d)
sh tools/build-kernel.sh "$out/directory.iso" m1-directory
for role in logger settings agent; do
    sh tools/build-app.sh "$out/$role.elf" "$role"
done
python3 -B tests/directory.py "$out/directory.iso" "$out/logger.elf" "$out/settings.elf" "$out/system" --system "$out/agent.elf"
```

`examples/system.directory` binds 41 to logger, 72 to settings and 83/96
to separate instances of the same client ELF. Both clients may contact both
services. The owner starts each provider with a seed equal to the privileged
client ID for that provider (zero grants no privileged access). The selector
is an ID, not a secret: the service compares it to the kernel-stamped sender,
not the payload. The privilege follows that boot binding across client
restarts. Directory masks remain mandatory for every connection.

* **LOGS** keeps four records, dropping the oldest on overflow. Append
  `01 00 hi lo` returns the count. Each record is ID, generation, hi, lo.
  Only the selected reader may count (`02 00 00 00`) or fetch oldest-first
  (`03 00 00 index`). Errors 0x101/102/103 mean invalid, denied, missing.
  The kernel attributes the sender, not the truth of the event. This is
  application reporting, not a complete audit trail.
* **CONF** has four optional 16-bit values. Requests are operation, key
  (0–3), high byte, low byte. Get (1) and delete (3) require zero data.
  Set (2) and delete require the selected writer. Status in the high byte
  is 0 success, 1 invalid, 2 denied, 3 missing. A read returns the value in
  the low half. Any client granted access to CONF may read all keys.
* **Agent example:** with both providers started using seed 83, launch 83
  with seed 42 to write key 1 and report event 0x012a. Launch 96 with seed
  201 to read 42 and report 0x022a. Relaunch 83 with seed 202 to retrieve
  both records and exit with the count. The probe checks individual replies
  in the CPU trace. Seeds 203–205 are negative/boundary tests.

In `LIV1`, both stores live only in their respective provider's private memory.
The separate [STO1 storage image](m1-storage.md) supports recovery across reboots. Volatile stores survive client replacement, not provider replacement. A configuration write
and a log append are separate calls, not a transaction. These ELFs use the
existing LIV1 gate and sender stamp; no application policy runs in the kernel.
