"""Exercise one M1 ISO in networkless QEMU; retain the interrupt trace."""
import argparse
from pathlib import Path
import re
import secrets
import subprocess

from worker import expect, probe

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('image', type=Path)
parser.add_argument('output', type=Path)
parser.add_argument('--pressure', action='store_true', help='expect the one-frame fixture')
args = parser.parse_args()
args.output.mkdir()
trace = args.output / 'ipc.trace'
image = str(args.image.resolve()).replace(',', ',,')
cmd = ['qemu-system-x86_64', '-machine', 'pc,accel=tcg', '-m', '128M',
       # Keep host scheduling pauses out of the register-progress assertion.
       '-icount', 'shift=5,sleep=off', '-smp', '1', '-nodefaults', '-no-user-config', '-no-reboot',
       '-display', 'none', '-monitor', 'none', '-nic', 'none', '-serial', 'stdio',
       '-boot', 'order=d,strict=on', '-drive',
       f'file={image},format=raw,media=cdrom,if=ide,readonly=on']
probe(cmd, 'INVALID', args.output / 'recovery.trace')
cmd += ['-d', 'int', '-D', str(trace)]
challenge, second = secrets.SystemRandom().sample(range(1, 251), 2)
with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as proc:
    try:
        expect(proc, b'raos: rust64 memory ok\n')
        expect(proc, b'M1 READY\n')
        proc.stdin.write(bytes([challenge]))
        if args.pressure:
            expect(proc, b'ROLLBACK ' + bytes([challenge]))
        else:
            expect(proc, bytes([challenge ^ 0xa5]))
            expect(proc, b'DENIED\n')
            expect(proc, b'FAULT\n')
            expect(proc, b'CONTAINED\n')
            expect(proc, b'PREEMPTED\n')
            proc.stdin.write(bytes([second]))
            expect(proc, b'RESTART ' + bytes([second ^ 0xa5, challenge]))
            expect(proc, b'ROTATED ' + bytes([second ^ 0x12, second ^ 0x34]))
            expect(proc, b'SURVIVED ' + bytes([0x12, 0xff ^ 0x34]))
            expect(proc, b'REVERSED ' + bytes([0xfe ^ 0x34, 0xfd ^ 0x12]))
            expect(proc, b'IMAGES ' + bytes([challenge ^ 0x34, second ^ 0x12, second ^ 0x34]))
            expect(proc, b'PROTECTED\n')
            expect(proc, b'FRAMES FREE\n')
            expect(proc, b'REVOKED\n')
    finally:
        proc.kill()

log = trace.read_bytes()
calls = [(int(sp, 16) >> 12, int(op, 16)) for sp, op in re.findall(
    rb'v=81 .*i=1 cpl=3 IP=0023:000000000000d... .*SP=001b:([0-9a-f]+).*\nRAX=([0-9a-f]+)',
    log)]


if args.pressure:
    expected = [0x600 | challenge, 0xc00, 0x800 | challenge, 0x900 | challenge,
                0xc00, 0x500, 0xc00]
    if calls != [(0x20, op) for op in expected] or re.search(rb'cpl=3 .*SP=001b:000000000002[23]...', log):
        raise SystemExit(f'unexpected dispatch under frame pressure: {calls}')
    print('PASS: one-frame pair rollback, retained pending task and release on cancellation')
    raise SystemExit(0)

# Each interrupt record includes the hardware page-table root before entry.
roots = {}
for record in re.split(rb'(?m)^\s*\d+: v=', log):
    stack = re.match(rb'\w+ .*cpl=3 IP=0023:000000000000d... .*SP=001b:000000000002([0-3])...', record)
    if stack:
        cr3 = re.search(rb'CR3=([0-9a-f]+)', record)
        if not cr3:
            raise SystemExit('missing hardware address space')
        roots.setdefault(int(stack[1]), set()).add(int(cr3[1], 16))
if set(roots) != set(range(4)) or any(len(group) != 1 for group in roots.values()) or \
        len(set.union(*roots.values())) != 4:
    raise SystemExit(f'expected distinct stable peer, service and job roots: {roots}')


def exchange(value):
    return [(0x20, 0x100 | value), (0x21, 0x100), (0x21, 0x200 | (value ^ 0xa5))]


expected = exchange(challenge) + [(0x20, 0x400 | challenge), (0x20, 0x100)]
expected += [(0x20, 0x1fe), (0x20, 0x1fd), (0x20, 0x1fc)]
expected += [(0x20, 0x1ff)] * 2
expected += exchange(second)
expected += [(0x20, 0x600 | second), (0x22, 0x700 | (second ^ 0x12)),
             (0x23, 0x700 | (second ^ 0x34))]
expected += [(0x20, 0x600), (0x22, 0x712), (0x20, 0x6ff), (0x23, 0x7cb)]
expected += [(0x20, 0x6fe), (0x22, 0x100), (0x23, 0x7ca), (0x20, 0x6fd), (0x22, 0x7ef)]
expected += [(0x20, 0xa00), (0x20, 0xb00), (0x20, 0x900 | challenge), (0x20, 0x600 | challenge),
             (0x20, 0x800 | second),
             (0x20, 0x800), (0x20, 0xa00), (0x22, 0x700 | (challenge ^ 0x34)),
             (0x23, 0x700 | (second ^ 0x12)), (0x20, 0x900 | second), (0x20, 0xa00),
             (0x22, 0x700 | (second ^ 0x34)), (0x20, 0xa00), (0x20, 0x8fc),
             (0x20, 0x9fc), (0x20, 0xa00), (0x20, 0x8fb), (0x20, 0x9fb),
             (0x20, 0xa00), (0x20, 0x800 | challenge)]
expected += [(0x20, 0x500), (0x20, 0x100 | challenge), (0x20, 0x600 | second),
             (0x20, 0xa00), (0x20, 0x800 | second)]
# Five original pairs, the reversed pair, one single, RX and heap protection pairs.
# Every job must request four pages and retry once at quota.
allocations = [page for page, op in calls if op == 0xb00 and page in (0x22, 0x23)]
if sorted(allocations) != [0x22] * 45 + [0x23] * 40:
    raise SystemExit(f'unexpected job allocation calls: {allocations}')
calls = [(page, op) for page, op in calls if not (op == 0xb00 and page in (0x22, 0x23))]
accounting = [page for page, op in calls if op == 0xc00]
if accounting != [0x20] * 10:
    raise SystemExit(f'unexpected frame accounting checks: {accounting}')
calls = [(page, op) for page, op in calls if op != 0xc00]
if calls != expected:
    raise SystemExit(f'unexpected CPL3 IPC: {calls}')
reused = re.findall(rb'v=81 .*i=1 cpl=3 .*SP=001b:000000000002[23]... .*\n'
                    rb'RAX=00000000000007.. .* RDX=([0-9a-f]+)\n.*\nR8 =([0-9a-f]+)', log)
if not reused or any(before != after for after, before in reused):
    raise SystemExit(f'first-fit heap did not reclaim the dropped vector: {reused}')
# At each successful exit the job leaves the Vec, String and Box addresses
# in trace-only registers. The kernel never receives a pointer argument.
heap_exits = re.findall(
    rb'v=81 .*i=1 cpl=3 .*SP=001b:000000000002[23]... .*\n'
    rb'RAX=00000000000007.. .* RDX=([0-9a-f]+)\nRSI=([0-9a-f]+) RDI=([0-9a-f]+)', log)
if len(reused) != len(heap_exits) or len(heap_exits) != sum(0x700 <= op <= 0x7ff for _, op in expected):
    raise SystemExit('missing heap exit evidence')
for registers in heap_exits:
    vec, text, boxed = [int(value, 16) for value in registers]
    regions = sorted([(vec, vec + 6000), (text, text + 4), (boxed, boxed + 8)])
    if (regions[0][0] < 0x25000 or regions[-1][1] > 0x28000 or boxed % 8 or
            any(left[1] > right[0] for left, right in zip(regions, regions[1:]))):
        raise SystemExit(f'invalid heap regions: {regions}')
faults = re.findall(rb'v=0e e=0005 i=0 cpl=3 .*SP=001b:0000000000021... .*CR2=0000000000020000',
                    log)
if len(faults) != 1:
    raise SystemExit('missing or repeated service protection fault')
serial_calls = re.findall(rb'v=80 .*i=1 cpl=3 .*SP=001b:0000000000021... .*\nRAX=([0-9a-f]+)',
                          log)
if serial_calls != [b'0000000000000021']:
    raise SystemExit(f'unexpected service serial attempts: {serial_calls}')
exceptions = re.findall(rb'v=(06|0d) .*i=0 cpl=3 .*SP=001b:0000000000021...', log)
if exceptions != [b'06', b'0d']:
    raise SystemExit(f'unexpected service exceptions: {exceptions}')
# Bound each loop by successive peer calls. A pending IRQ can arrive before
# the loop sets its marker, but the final tick must interrupt the loop itself.
windows = re.split(rb'v=81 .*i=1 cpl=3 .*SP=001b:0000000000020... .*\nRAX=', log)
spins = [window for window in windows if window.startswith(b'00000000000001ff')]
if len(spins) != 2:
    raise SystemExit('expected two independent spin requests')
for spin in spins:
    ticks = re.findall(rb'v=20 .*i=0 cpl=3 IP=0023:000000000000d... .*'
                       rb'SP=001b:0000000000021... .*\nRAX=([0-9a-f]+)', spin)
    if len(ticks) != 3 or ticks[-1] != b'0000000000511ced':
        raise SystemExit(f'wrong service timer budget or interrupted context: {ticks}')
batches = [window for window in windows if window.startswith(b'00000000000006')]
if len(batches) != 7:
    raise SystemExit('unexpected scheduler calls')
if not re.search(rb'v=0e e=0005 i=0 cpl=3 .*SP=001b:0000000000023... .*CR2=0000000000022000', batches[1]):
    raise SystemExit('missing sibling stack fault')
if len(re.findall(rb'v=20 .*i=0 cpl=3 .*SP=001b:0000000000022...', batches[2])) != 8:
    raise SystemExit('wrong runaway job budget')
if len(re.findall(rb'v=20 .*i=0 cpl=3 .*SP=001b:0000000000023...', batches[4])) != 8:
    raise SystemExit('wrong second job budget')
if any(re.search(rb'cpl=3 .*SP=001b:000000000002[23]...', window) for window in batches[5:]):
    raise SystemExit('job ran despite pending tasks or revocation')
protection = re.findall(rb'v=0e e=([0-9a-f]{4}) i=0 cpl=3 .*SP=001b:000000000002([23])... .*CR2=([0-9a-f]+)', log)
if sorted((int(error, 16), int(slot), int(addr, 16)) for error, slot, addr in protection) != [
        (5, 2, 0xf000), (5, 2, 0x200000), (5, 3, 0x22000), (7, 3, 0xd000), (0x15, 3, 0x25100)]:
    raise SystemExit(f'unexpected user protection faults: {protection}')
samples = [(int(page), int(counter, 16)) for page, counter in re.findall(
    rb'v=20 .*i=0 cpl=3 IP=0023:000000000000d... .*SP=001b:000000000002([23])... .*\nRAX=([0-9a-f]+)', batches[0])]
if [page for page, _ in samples[:8]] != [2, 3] * 4:
    raise SystemExit(f'wrong IRQ0 rotation: {samples}')
for job in (2, 3):
    # The first tick can already be pending on entry.
    counts = [value for page, value in samples if page == job][1:4]
    if not 0 < counts[0] < counts[1] < counts[2]:
        raise SystemExit(f'job {job} lost register progress: {counts}')
print('PASS: IPC, scheduling, RX/NX, frame quotas, reclamation, revocation; heap exits:',
      len(heap_exits), 'CR3:', roots)
