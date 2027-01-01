# M1 · boot registry and userspace launch service

Use the included Rust probe only. This is a local x86-64 QEMU experiment,
not an installer, signature verifier or sandbox for untrusted applications.
The registry holds two boot-local IDs. Launch either alone or run both
concurrently with timer-driven scheduling on one CPU.

## Run the prebuilt package

On Linux with Python 3 and `qemu-system-x86_64` on PATH, unpack the archive,
open its root as an unprivileged user and run:

```sh
umask 077
out=$(mktemp -d)
sha256sum -c SHA256SUMS
python3 -B tests/registry.py m1-registry.iso app.elf "$out/results"
python3 -B tests/pair.py m1-registry.iso app.elf companion.elf "$out/pair"
python3 -B tests/pair.py pressure.iso app.elf companion.elf "$out/pressure" --pressure
python3 -B tests/live.py m1-registry.iso app.elf companion.elf "$out/live"
python3 -B tests/live.py pressure.iso app.elf companion.elf "$out/live-pressure" --pressure
python3 -B tests/live.py m1-registry.iso mail.elf mail.elf "$out/mail" --mail
python3 -B tests/live.py m1-registry.iso mail.elf mail.elf "$out/rpc" --rpc
python3 -B tests/live.py m1-registry.iso server.elf client.elf "$out/service" --service
```

The harness boots a read-only ISO without a network interface, delivers the
manifest and ELF files via QEMU fw_cfg, and checks serial replies against
CPL3 interrupt traces. The single-launch test changes only the
initialized data word. The two programs thus share code but give different
answers. The paired test uses independently linked primary and companion
programs with different instructions and initialized data. The pressure
image restricts the allocator to five usable frames; a pair needs six.

## Rebuild offline

Use the [K0 toolchain](k0.md) and run from the source root:

```sh
umask 077
out=$(mktemp -d)
sh tools/build-app.sh "$out/app.elf"
sh tools/build-kernel.sh "$out/registry.iso" m1-registry
sh tools/build-app.sh "$out/companion.elf" companion
sh tools/build-app.sh "$out/mail.elf" mail
sh tools/build-app.sh "$out/server.elf" server
sh tools/build-app.sh "$out/client.elf" client
sh tools/build-kernel.sh "$out/pressure.iso" m1-pair-pressure
python3 -B tests/registry.py "$out/registry.iso" "$out/app.elf" "$out/results"
python3 -B tests/pair.py "$out/registry.iso" "$out/app.elf" "$out/companion.elf" "$out/pair"
python3 -B tests/pair.py "$out/pressure.iso" "$out/app.elf" "$out/companion.elf" "$out/pressure" --pressure
python3 -B tests/live.py "$out/registry.iso" "$out/app.elf" "$out/companion.elf" "$out/live"
python3 -B tests/live.py "$out/pressure.iso" "$out/app.elf" "$out/companion.elf" "$out/live-pressure" --pressure
python3 -B tests/live.py "$out/registry.iso" "$out/mail.elf" "$out/mail.elf" "$out/mail" --mail
python3 -B tests/live.py "$out/registry.iso" "$out/mail.elf" "$out/mail.elf" "$out/rpc" --rpc
python3 -B tests/live.py "$out/registry.iso" "$out/server.elf" "$out/client.elf" "$out/service" --service
```

## Trust and manifest

Only the trusted VM launcher supplies `opt/raos/profile=Launch`. The
`opt/raos/registry` file is exactly 12 bytes: ASCII `RAR1`, `RMQ1` or `RQP1` followed by two
four-byte records. Record order binds to `opt/raos/app0` and `opt/raos/app1`,
not to an ID inside an executable. Both [ELF images](m1-loader.md) are
snapshotted in kernel-only memory at 0x10000 and 0x13000. Neither record is
published until both files and both records validate. This is not a durable
or cryptographically authenticated identity. An owner can change bindings at
boot. Never treat the serial transport as an authenticated remote API.

| Byte | Meaning |
| --- | --- |
| 0 | Nonzero ID, unique within this boot |
| 1 | 0 discover only, 1 one start, 3 start and relaunch |
| 2 | 1–8 delivered PIT ticks per invocation, not wall time |
| 3 | `RAR1`: must be zero. `RMQ1` and `RQP1`: 0 none, 1 send, 2 receive, 3 both |

Example: `52 41 52 31 29 03 03 00 48 01 06 00` gives ID 41 repeatable
three-tick runs and ID 72 one six-tick run. No other rights are implied.
Malformed input or absent launch authority yields an empty registry. An
invalid boot profile follows the existing status-only Recovery path.

## Messaging between independent processes

`RMQ1` opts in. The existing `RAR1` format grants no messaging rights.
For example `52 4d 51 31 29 03 08 02 48 03 08 01` lets ID 72 send to ID 41
but not the reverse. Both must be running under nonzero `N` generations.
The mailbox test loads the same freestanding Rust fixture twice, with separate
frames and entry seeds. It also reverses the direction and changes the sender ID.

Each inbox holds two one-byte messages in arrival order. Calls are nonblocking
`INT 81h` operations using RAX only. The other slot is the only destination;
its generation must be known to the app. The fixture uses the known launch
order on a fresh boot; there is no general endpoint discovery service.

| Operation | RAX input | RAX output |
| --- | --- | --- |
| Send | `0x1000000 + (target_generation << 8) + byte` | `0x320` queued, `0x321` full without overwrite |
| Receive | `0x1600` | `0x1000000 + (sender_id << 16) + (sender_generation << 8) + byte`, or `0x322` empty |

`0x300` denies an unauthorized operation or stale destination. The kernel
identifies the caller by its interrupt stack, checks both endpoints and
stamps the sender; a handle is not a grant. Queueing is not a delivery
receipt. Since every message involves both slots, retiring either endpoint
clears both inboxes before frame reuse. This includes exit, fault, timeout,
cancel and revoke. There is no persistence, blocking wait or grant transfer.
D25: reuse the scalar trap and bounded registry instead of adding a wire
codec or heap allocation for a single byte. This is a local test ABI only.

## Structured requests and blocking receive

`RQP1` selects a separate register protocol. Both slots must have send and
receive rights (`3`) and use independent `N` starts. Neither `RAR1` nor
`RMQ1` grants this protocol. `examples/rpc.registry` is the test manifest.
Only the other live endpoint is discoverable, not a machine-wide directory.

| INT 81h RAX | Result |
| --- | --- |
| `0x1610` | `0x10000 + (peer_id << 8) + peer_generation` |
| `0x1611` | Pop the oldest record or return `0x322` when empty |
| `0x1612` | Pop immediately or suspend until mail or disconnect |
| Request / reply word | `0x320` queued, `0x321` full, not a delivery receipt |

The word is `kind:4 | reserved:4 | ID:8 | generation:8 | tag:8 | payload:32`,
most significant field first. Kind 4 is a request, 5 a reply. Outgoing ID
and reserved bits must be zero; generation must match the live destination.
The kernel inserts the actual sender ID and generation on delivery. Each
inbox holds two records. Each direction permits one outstanding request;
tags increase from a nonzero byte without wrapping for the endpoint pair.
A reply requires a delivered request and matching tag. A receiver gets the
next record, not a tag-filtered selection. Example for generation 1:
`0x4000012adeadbeef` requests tag 42 with four payload bytes `de ad be ef`.

`0x300` denotes denial, `0x323` a missing or disconnected peer and `0x325`
a refused wait that would put both processes to sleep. Serial status `W`
reports a suspended receive and its unchanged tick count. The scheduler
keeps the syscall frame and mappings but skips the waiter until a message or
disconnect. Retirement clears both inboxes and correlation state. A pending
reply can therefore be lost if its sender exits before delivery. There is
no durable queue. A timed receive is available for pending calls. The serial launcher remains
available to stop a waiter. This uses the existing fixed-size scalar ABI
and queue storage; it does not serialize user pointers or require a codec.

## Native service example

`server.elf` and `client.elf` are separate programs. They share the small
`userspace/service.rs` transport, not memory. The service is an arithmetic
fixture, not a persistent daemon. Both use `RQP1` with bidirectional rights.
The `--service` gate launches the server as ID 41 and the client as ID 72,
then compares both sides of the exchange against a fresh host operand.

The four request bytes, most significant first, are method, zero, A and B.
Methods 1, 2 and 3 mean ADD, MULTIPLY and integer DIVIDE. The response has
an 8-bit status and 24-bit result. Status 0 is success, 1 is unknown method
or invalid reserved byte, 2 is division by zero. The service validates the
sender generation; the client checks the response type, sender and tag.
The server exits with the number of accepted replies on client disconnect.

**Deadline:** `INT 81h` with RAX `0x1621` through `0x1628` is a timed
receive for a pending call. The last nibble budgets 1–8 delivered peer
timer ticks while parked, not wall time. As with ordinary receive, the next
record wins, so the service example uses a dedicated request/reply direction.
`0x326` means expiry. Unread work is withdrawn; a request already delivered
may have run, but its late reply is rejected. Expiry does not undo side
effects. The test submits a distinct operation afterwards, never a retry.

**Supervision:** `V` takes the same ID and seed as `N` but requires relaunch
rights. The userspace launcher tries one fresh start with the same seed on
fault, subject to normal admission and a fresh generation. A second fault,
CPU timeout, cancellation, revocation or normal exit stops the service.
`G` with argument zero returns `H` and the most recently admitted nonzero
handle for the ID, or denial. Check `S` for liveness. Clients must rediscover
the new generation; the launcher never resends requests. Server seeds 1–4
are explicit test modes: late response, fault on tag 1, repeated startup
fault and delayed dequeue. Use zero for the normal service. Client seeds
`e0` and `e1` exercise deadline and disconnect recovery respectively.

## Local serial protocol

The ring-3 peer sends `REG1 ` and two binary ID bytes (both zero if empty).
Single-ID requests are three bytes: ASCII operation, binary ID, binary argument.
The response is two bytes: ASCII state and a binary value. No line endings.

| Op | Argument | Response |
| --- | --- | --- |
| M | 0 | M, remaining rights in upper nibble and budget in lower |
| V | seed | Supervised independent start, at most one fault restart |
| G | 0 | H and latest nonzero handle, not proof of liveness |
| N | seed | H and a new nonzero generation on independent admission |
| S | generation | Last lifecycle state and value, initially I and zero |
| L | seed | E and exit byte, F and zero on fault, T and zero on timeout |
| C | generation | C and zero after cancelling a live instance; no refund |
| R | generation | R and zero after stopping this ID and dropping its launch rights |

`P` is a three-byte request with two seed bytes in discovery order instead
of an ID and argument. It returns four bytes: two status/value pairs in
that order, not exit order. Both slots must have launch rights. The kernel
prepares separate code, data and stack mappings for both before dispatch.
If either slot is denied or preparation fails, neither runs, both return D
and zero, and no grants or prior results change. A successful admission
consumes each one-shot grant before the first instruction. Faults and
timeouts after admission affect only the failing slot. `P` and `L` wait for completion.

### Independent starts and replacement

`N` starts the registered image in its own slot. The slot must be free;
the sibling can keep running. Successful admission returns `H` and a byte.
Use the **ID and that generation byte** for `S`, `C` and `R`, including after
exit. A failed start preserves both identities, prior results, tick budgets
and grants. Replacing a stopped instance invalidates its old handle. Neither
slot can host a second simultaneous instance of the same app.

For example, after a fresh boot with the live test manifest, `4e 48 fd`
starts ID 72 and returns `48 01`. Send `4e 29 02` while it runs to start ID 41
and receive `48 02`. `43 48 02` is denied: generation 2 belongs to ID 41.
`53 29 02` reads ID 41's state, returning `45 58` once it has exited.

There are 255 successful independent starts per boot across both IDs; `N`
then fails closed rather than reusing a byte. These are stale-request guards,
not secrets. Discard handles on reboot. `A`, `P` and `L` retain generation
zero for compatibility. Successful legacy starts invalidate the affected
nonzero handles. Zero cannot control an `N` process, but two successive
legacy launches cannot distinguish delayed zero-generation commands.

### Live control

`A` takes the same two seeds as `P`, but returns `B 00 B 00` on admission
before the first slice. Here `B` is ASCII and `00` is a zero byte. `S` on a
live ID returns B and its current tick count. The peer also accepts `M`, `C`
and `R` between slices. `C` stops that instance only. `R` additionally removes
future starts, even when a running instance already consumed its one-shot
right. Neither action affects the sibling. Stopping a finished instance with
`C` is denied. An overlapping `A`, `L` or `P` is denied until both slots stop.

Example in hex, with IDs 41 and 72 and the live test manifest:

| Request | Meaning | Expected reply |
| --- | --- | --- |
| `41 fd ff` | Admit a spinner and a finite app | `42 00 42 00` |
| `43 29 00` | Cancel the spinner before its eighth tick | `43 00` |
| `53 48 00` | Read the sibling after it exits | `45 36` |

The trusted peer polls COM1 without blocking while any slot is runnable.
It yields after at most one command or whenever a byte is missing. IRQ0,
fault or exit returns a tagged event to the peer, which checks frame counts
and updates per-ID state. This is time slicing, not parallel execution or a
real-time guarantee. Commands take effect when decoded, not when written on
the host. A registry ID identifies the app, not a particular invocation.

The paired test uses instruction-based QEMU timing to avoid charging host
scheduling delays against the counter loop. Live control tests retain the
normal QEMU clock for host serial interaction. The paired fixture uses seed 255 to retain distinct data at the same virtual
address while alternating through four timer ticks each. The trace must show
both CR3 roots and rising counters before either exits. Its manifest allows
seven and six ticks respectively. Tests also swap the executables, check a
forbidden sibling stack read, and exercise each slot's fault and timeout.

D and zero means denial and does not overwrite the last state. Live control requires `A`. A one-shot right is consumed before entering
userspace, even if the invocation subsequently faults or times out. Separate
starts use fresh data, stack and instruction frames; there is no resume of a
failed instance. Reboot discards all state and rereads owner configuration.

The peer handles protocol and history. The kernel checks slot rights and
budgets, never trusts an application-supplied identity, and denies the legacy
single-image path in this variant. D25: reuse the loader, scheduler, existing
fw_cfg reader, and frame reclamation rather than adding host dependencies.
There is no filesystem, agent provider, or Workbench promotion path here.
