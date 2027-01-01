"""Networkless boot and trace checks for the live management of two applications."""
import argparse
from pathlib import Path
import re
import select
import secrets
import subprocess
import time

from worker import expect

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('image', type=Path)
parser.add_argument('app', type=Path)
parser.add_argument('companion', type=Path)
parser.add_argument('output', type=Path)
parser.add_argument('--service', action='store_true', help='run service fixtures only')
parser.add_argument('--rpc', action='store_true', help='run structured IPC only')
parser.add_argument('--mail', action='store_true', help='run the mailbox fixtures only')
parser.add_argument('--pressure', action='store_true', help='expect five available frames')
args = parser.parse_args()
args.output.mkdir()
image = str(args.image.resolve()).replace(',', ',,')
cmd = ['qemu-system-x86_64', '-machine', 'pc,accel=tcg', '-m', '128M',
       '-smp', '1', '-nodefaults', '-no-user-config', '-no-reboot',
       '-display', 'none', '-monitor', 'none', '-nic', 'none', '-serial', 'stdio',
       '-boot', 'order=d,strict=on', '-drive',
       f'file={image},format=raw,media=cdrom,if=ide,readonly=on']


apps = [args.app, args.companion]
config = b'RAR1' + bytes([41, 3, 8, 0, 72, 3, 8, 0])


def boot(name, exercise, manifest=config, images=apps, expected_ids=None):
    trace = args.output / (name + '.trace')
    path = args.output / (name + '.registry')
    path.write_bytes(manifest)
    argv = cmd + ['-d', 'int', '-D', str(trace), '-fw_cfg', 'name=opt/raos/profile,string=Launch']
    for key, item in zip(('registry', 'app0', 'app1'), [path, *images]):
        argv += ['-fw_cfg', f'name=opt/raos/{key},file=' + str(item.resolve()).replace(',', ',,')]
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as proc:
        try:
            ids = expected_ids if expected_ids is not None else bytes([manifest[4], manifest[8]])
            expect(proc, b'raos: rust64 memory ok\nREG1 ' + ids)

            def request(command, response, until_exit=False):
                proc.stdin.write(command)
                if until_exit:
                    # A pending timer can preempt even a trivial app at entry.
                    # Poll status only, never replay the launch or accept a fault.
                    previous = 0
                    while True:
                        if not select.select([proc.stdout], [], [], 3)[0]:
                            raise SystemExit('missing terminal status')
                        state = proc.stdout.read(1)
                        if state == response[:1]:
                            return expect(proc, response[1:])
                        if state != b'B' or not select.select([proc.stdout], [], [], 3)[0]:
                            raise SystemExit(f'unexpected state: {state}')
                        count = proc.stdout.read(1)
                        if not count or not previous < count[0] < 8:
                            raise SystemExit('non-progressing invocation')
                        previous = count[0]
                        proc.stdin.write(command)
                if response == b'W':
                    # The first query can beat the wait trap. Only retry B,
                    # never a terminal result, and never replay a mutation.
                    for _ in range(3):
                        if not select.select([proc.stdout], [], [], 3)[0]:
                            raise SystemExit('no wait status')
                        status = proc.stdout.read(1)
                        if status == b'W':
                            break
                        if status != b'B' or not command.startswith(b'S'):
                            raise SystemExit(f'expected blocked endpoint, got {status}')
                        expect(proc, b'\0')
                        proc.stdin.write(command)
                    else:
                        raise SystemExit('waiter was not parked')
                else:
                    expect(proc, response)
                if response in (b'B', b'W'):
                    if not select.select([proc.stdout], [], [], 3)[0]:
                        raise SystemExit('progress byte missing')
                    count = proc.stdout.read(1)
                    if not count or not int(response == b'B') <= count[0] < 8:
                        raise SystemExit(f'wrong live tick count: {count}')

            exercise(request)
        finally:
            proc.kill()
    return trace.read_bytes()


if args.service:
    service = b'RQP1' + bytes([41, 3, 8, 3, 72, 3, 8, 3])

    def gate(slot, op):
        return rb'v=81 .*i=1 cpl=3 .*SP=001b:000000000002%d... .*\nRAX=%016x' % (slot, op)

    operand = 1 + secrets.randbelow(200)

    def operations(request):
        request(b'N)\0NH' + bytes([operand]), b'H\x01H\x02')
        time.sleep(0.25)
        request(b'SH\x02', bytes([69, operand + 5]))
        request(b'S)\x01', b'E\x04')

    log = boot('operations', operations, service)
    expected = [(0x01000005, operand + 5), (0x02000005, operand * 5),
                (0x03000000, 0x02000000), (0xff000005, 0x01000000)]
    for tag, (payload, result) in enumerate(expected, 1):
        payload |= operand << 8
        for slot, base, word in [(3, 0x4000010000000000, payload), (2, 0x5000020000000000, result)]:
            match = re.search(gate(slot, base | tag << 32 | word), log)
            if not match:
                raise SystemExit(f'missing operation or response {tag}:{slot}')
            log = log[match.end():]
    print('PASS: distinct client/server, add, multiply, divide by zero and unknown method')

    def deadline(request):
        request(b'N)\x01NH\xe0', b'H\x01H\x02')
        time.sleep(0.3)
        request(b'SH\x02', b'E\x09')
        request(b'S)\x01', b'E\x01')

    log = boot('deadline', deadline, service)
    _, parked = re.split(gate(3, 0x1622), log)
    gap, rest = re.split(gate(3, 0x4000010203001202), parked)
    if len(re.findall(rb'v=20 .*cpl=3 .*SP=001b:0000000000022...', gap)) != 2:
        raise SystemExit('expected two server ticks before deadline')
    if re.search(rb'cpl=3 .*SP=001b:0000000000023...', gap):
        raise SystemExit('waiting client ran before expiry')
    if not re.search(gate(2, 0x500002010000000c), rest):
        raise SystemExit('late reply not exercised')
    print('PASS: two-tick deadline, late reply rejected, fresh divide succeeds')

    def recover(request):
        request(b'V)\x02NH\xe1', b'H\x01H\x02')
        time.sleep(0.3)
        request(b'G)\0', b'H\x03')
        request(b'S)\x01', b'D\0')
        request(b'S)\x03', b'E\x01')
        request(b'SH\x02', b'E\x15')

    log = boot('recover', recover, service)
    first = gate(3, 0x4000010101000705)
    if len(re.findall(first, log)) != 1 or len(re.findall(gate(0, 0x1402), log)) != 2:
        raise SystemExit('unexpected replay or restart count')
    _, after = re.split(rb'v=06 .*cpl=3 .*SP=001b:0000000000022...', log)
    if not re.search(gate(3, 0x4000030202000703), after) or re.search(first, after):
        raise SystemExit('did not rebind to fresh generation')
    print('PASS: supervised restart, fresh generation, no request replay')

    def limit(request):
        request(b'V)\x03', b'H\x01')
        time.sleep(0.15)
        request(b'G)\0', b'H\x02')
        request(b'S)\x02', b'F\0')
        request(b'R)\x01', b'D\0')

    log = boot('limit', limit, service)
    if len(re.findall(gate(0, 0x1403), log)) != 2 or len(re.findall(
            rb'v=06 .*cpl=3 .*SP=001b:0000000000022...', log)) != 2:
        raise SystemExit('restart not bounded to one retry')
    print('PASS: second crash stays stopped')

    def one_shot(request):
        request(b'V)\x03', b'D\0')
        request(b'G)\0', b'D\0')
        request(b'N)\x03', b'H\x01')
        time.sleep(0.1)
        request(b'S)\x01', b'F\0')
        request(b'N)\0', b'D\0')

    boot('one-shot', one_shot, service[:5] + b'\x01' + service[6:])
    print('PASS: supervision requires relaunch rights and does not spend denied grants')

    def expiry(request):
        request(b'V)\0', b'H\x01')
        time.sleep(0.25)
        request(b'G)\0', b'H\x01')
        request(b'S)\x01', b'T\0')

    log = boot('budget', expiry, service)
    if len(re.findall(gate(0, 0x1400), log)) != 1:
        raise SystemExit('timeout restarted service')
    print('PASS: no restart after CPU budget expiry')

    for op in (b'C', b'R'):
        def stop(request):
            request(b'V)\0' + op + b')\x01', b'H\x01' + op + b'\0')
            time.sleep(0.15)
            request(b'S)\x01', op + b'\0')
        log = boot('stop-' + op.decode(), stop, service)
        if len(re.findall(gate(0, 0x1400), log)) != 1:
            raise SystemExit('supervision bypassed explicit stop')
        print('PASS: no restart after', op.decode())

    def unread(request):
        request(b'N)\x04NH\xe0', b'H\x01H\x02')
        time.sleep(0.3)
        request(b'SH\x02', b'E\x09')
        request(b'S)\x01', b'E\x01')

    log = boot('unread', unread, service)
    if re.search(gate(2, 0x500002010000000c), log) or not re.search(gate(2, 0x5000020200000009), log):
        raise SystemExit('expired unread operation was processed')
    print('PASS: deadline withdraws unread work without losing next request')
    raise SystemExit(0)


if args.rpc:
    def rpc(request):
        request(b'N)\x14NH\x15', b'H\x01H\x02')
        time.sleep(0.3)
        request(b'S)\x01', b'E\x14')
        request(b'SH\x02', b'E\x15')

    def profile(left=3, right=3):
        return b'RQP1' + bytes([41, 3, 8, left, 72, 3, 8, right])

    log = boot('rpc', rpc, profile())
    print('PASS: discovery, four-byte request and correlated response')

    def blocked(request):
        request(b'N)\x16NH\x17', b'H\x01H\x02')
        time.sleep(0.3)
        request(b'SH\x02', b'E\x17')
        request(b'S)\x01', b'E\x16')

    log = boot('blocking', blocked, profile())
    def gate(page, word):
        return rb'v=81 .*i=1 cpl=3 .*SP=001b:000000000002%d... .*\nRAX=%016x' % (page, word)

    _, parked = re.split(gate(3, 0x1612), log)
    gap, resumed = re.split(gate(2, 0x5000022a12345678), parked)
    if re.search(rb'cpl=3 .*SP=001b:0000000000023...', gap) or not re.search(
            rb'v=20 .*cpl=3 .*SP=001b:0000000000022...', gap):
        raise SystemExit('blocked client ran or sibling made no progress')
    if not re.search(gate(3, 0x717), resumed):
        raise SystemExit('missing resumed exit')
    print('PASS: blocked client relinquishes CPU and resumes on matching reply')

    def pair_case(name, first, second, cfg=profile()):
        def run(request):
            request(bytes([78, 41, first, 78, 72, second]), b'H\x01H\x02')
            time.sleep(0.28)
            request(b'S)\x01', bytes([69, first]))
            request(b'SH\x02', bytes([69, second]))
        return boot(name, run, cfg)

    pair_case('correlation', 24, 25)
    print('PASS: premature, wrong, duplicate and replayed correlations rejected')
    log = pair_case('deadlock', 27, 26)
    before, tail = re.split(gate(3, 0x1612), log)
    if not re.search(gate(2, 0x1612), tail) or not re.search(gate(3, 0x71a), tail):
        raise SystemExit('second waiter did not break the cycle')
    print('PASS: double wait refused; first waiter wakes on peer exit')
    for name, cfg in [('missing-right', profile(3, 1)), ('old-mail', b'RMQ1' + profile()[4:])]:
        pair_case(name, 28, 28, cfg)
        print('PASS:', name)

    def alone(request):
        request(b'N)\x1d', b'H\x01')
        time.sleep(0.1)
        request(b'S)\x01', b'E\x1d')

    boot('alone', alone, profile())
    print('PASS: absent endpoint reported without parking')

    def interrupt(request):
        request(b'N)\x08NH\x1a', b'H\x01H\x02')
        request(b'M)\0R)\x01', b'M\x38R\0')
        time.sleep(0.12)
        request(b'SH\x02', b'E\x1a')

    log = boot('interrupt', interrupt, profile())
    _, parked = re.split(gate(3, 0x1612), log)
    gap, resumed = re.split(gate(0, 0x1000f00), parked)
    if re.search(rb'cpl=3 .*SP=001b:0000000000023...', gap) or not re.search(gate(3, 0x71a), resumed):
        raise SystemExit('revocation did not unblock receive')
    print('PASS: wake on revocation')

    def cancel_waiter(request):
        request(b'N)\x08NH\x1a', b'H\x01H\x02')
        request(b'M)\0CH\x02', b'M\x38C\0')
        time.sleep(0.2)
        request(b'SH\x02', b'C\0')
        request(b'NH\x1d', b'H\x03')
        time.sleep(0.1)
        request(b'SH\x03', b'E\x1d')

    log = boot('cancel-waiter', cancel_waiter, profile())
    _, parked = re.split(gate(3, 0x1612), log, maxsplit=1)
    gap, replacement = re.split(gate(0, 0x151d), parked)
    if not re.search(gate(0, 0x2001211), gap) or re.search(gate(3, 0x71a), gap):
        raise SystemExit('cancelled waiter resumed')
    print('PASS: cancelled waiter cannot resume in replacement process')

    def timeout(request):
        request(b'N)\x08NH\x1a', b'H\x01H\x02')
        request(b'SH\x02', b'W')
        time.sleep(0.25)
        request(b'S)\x01', b'T\0')
        request(b'SH\x02', b'E\x1a')

    log = boot('timeout', timeout, profile())
    _, parked = re.split(gate(3, 0x1612), log)
    if not re.search(gate(3, 0x71a), parked) or not re.search(rb'v=20 .*SP=001b:0000000000022...', parked):
        raise SystemExit('no wait across peer timeout')
    print('PASS: blocked endpoint wakes on sibling timeout')

    log = pair_case('both-directions', 30, 31)
    gates = [(2, 0x1612), (3, 0x4000012adeadbeef), (3, 0x1612),
             (2, 0x5000022a12345678), (2, 0x1612), (3, 0x71f), (2, 0x71e)]
    for page, op in gates:
        hit = re.search(gate(page, op), log)
        if not hit:
            raise SystemExit(f'missing handoff {page}:{op:x}')
        log = log[hit.end():]
    print('PASS: request wakes server; reply wakes client; exit releases server')
    raise SystemExit(0)


if args.mail:
    def exchange(request):
        request(b'N)\x01', b'H\x01')
        request(b'NH\x02', b'H\x02')
        time.sleep(0.3)
        request(b'S)\x01', b'E\x01')
        request(b'SH\x02', b'E\x02')

    def manifest(left, right):
        return b'RMQ1' + bytes([41, 3, 8, left, 72, 3, 8, right])

    log = boot('exchange', exchange, manifest(2, 1))
    def verified(log, sender):
        events = re.findall(rb'v=81 .*i=1 cpl=3 .*SP=001b:000000000002([23])... .*\nRAX=([0-9a-f]+)', log)
        calls = [(int(page), int(op, 16)) for page, op in events if int(op, 16) > 0x7ff]
        expected = [(sender, 0x1000141 + i) for i in range(3)] + [(5 - sender, 0x1600)] * 3
        if calls != expected:
            raise SystemExit(f'wrong sender, order or receive count: {calls}')

    verified(log, 3)
    print('PASS: ordered inbox, sender ID and generation, full and empty')

    def reverse(request):
        request(b'NH\x0c', b'H\x01')
        request(b'N]\x02', b'H\x02')
        time.sleep(0.3)
        request(b'SH\x01', b'E\x0c')
        request(b'S]\x02', b'E\x02')

    verified(boot('reverse', reverse, b'RMQ1' + bytes([93, 3, 8, 1, 72, 3, 8, 2])), 2)
    print('PASS: reverse delivery with a different sender ID')

    def cleanup(request):
        request(b'N)\x03', b'H\x01')
        request(b'NH\x04', b'H\x02')
        time.sleep(0.25)
        request(b'SH\x02', b'E\x04')
        request(b'S)\x01', b'E\x03')

    boot('exit', cleanup, manifest(2, 1))
    print('PASS: sender exit discards pending bytes')

    def denied(request):
        request(b'N)\x08', b'H\x01')
        request(b'NH\x06', b'H\x02')
        time.sleep(0.25)
        request(b'SH\x02', b'E\x06')
        request(b'S)\x01', b'T\0')

    for name, cfg in [('no-send', manifest(2, 2)), ('no-receive', manifest(1, 1)),
                      ('legacy', config)]:
        boot(name, denied, cfg)
        print('PASS:', name)

    def no_read(request):
        request(b'N)\x07', b'H\x01')
        time.sleep(0.1)
        request(b'S)\x01', b'E\x07')

    boot('send-only', no_read, manifest(1, 2))
    print('PASS: send-only endpoint cannot read')

    def stale_target(request):
        request(b'N)\x08', b'H\x01')
        request(b'C)\x01', b'C\0')
        request(b'N)\x08', b'H\x02')
        request(b'NH\x0a', b'H\x03')
        time.sleep(0.25)
        request(b'SH\x03', b'E\x0a')

    boot('stale-target', stale_target, manifest(2, 1))
    print('PASS: stale and zero destination generations refused')

    def fault(request):
        request(b'N)\x03', b'H\x01')
        request(b'NH\x09', b'H\x02')
        time.sleep(0.25)
        request(b'SH\x02', b'F\0')
        request(b'S)\x01', b'E\x03')

    boot('fault', fault, manifest(2, 1))
    print('PASS: sender fault flushes queued message')

    def replace_receiver(request):
        request(b'N)\x08', b'H\x01')
        request(b'NH\x05', b'H\x02')
        request(b'MH\0', b'M\x38')
        request(b'C)\x01', b'C\0')
        request(b'N)\x0b', b'H\x03')
        time.sleep(0.25)
        request(b'S)\x03', b'E\x0b')
        request(b'SH\x02', b'T\0')

    log = boot('receiver', replace_receiver, manifest(2, 1))
    def ordered(log, words):
        for word in words:
            _, sep, log = log.partition(b'\nRAX=%016x' % word)
            if not sep:
                raise SystemExit(f'missing ordered event {word:x}')
    ordered(log, [0x1000141, 0x1001210, 0x140b, 0x1600, 0x70b])
    print('PASS: replacement receiver does not inherit old inbox')

    def revoke_sender(request):
        request(b'N)\x03', b'H\x01')
        # Queue control bytes together so host scheduling cannot delay revoke.
        request(b'NH\x05MH\0RH\x02', b'H\x02M\x38R\0')
        time.sleep(0.2)
        request(b'S)\x01', b'E\x03')
        request(b'NH\x02', b'D\0')

    ordered(boot('revoke', revoke_sender, manifest(2, 1)), [0x1000141, 0x2000f01, 0x1600, 0x703])
    print('PASS: revoking sender purges undelivered mail')

    def timed(request):
        request(b'N)\x03', b'H\x01')
        request(b'NH\x05', b'H\x02')
        time.sleep(0.25)
        request(b'SH\x02', b'T\0')
        request(b'S)\x01', b'E\x03')

    ordered(boot('timeout', timed, manifest(2, 1)[:10] + b'\x02\x01'),
            [0x1000141, 0x1600, 0x703])
    print('PASS: sender timeout discards queued mail')

    def invalid(request):
        request(b'N)\x01', b'D\0')
        request(b'NH\x02', b'D\0')

    boot('invalid-rights', invalid, manifest(2, 4), expected_ids=b'\0\0')
    print('PASS: unknown mail bits reject entire registry')
    raise SystemExit(0)


if args.pressure:
    def rollback(request):
        request(b'A\xff\xff', b'D\0D\0')
        request(b'S)\0', b'I\0')
        request(b'SH\0', b'I\0')
        request(b'L)\x01', b'E[')
        request(b'LH\x02', b'E9')

    boot('rollback', rollback, b'RAR1' + bytes([41, 1, 8, 0, 72, 1, 8, 0]))
    print('PASS: failed background admission preserves both one-shot rights')
    def shortage(request):
        request(b'N)\xfd', b'H\x01')
        request(b'NH\x02', b'D\0')
        request(b'MH\0', b'M\x18')
        time.sleep(0.2)
        request(b'S)\x01', b'T\0')
        request(b'NH\x02', b'H\x02')
        time.sleep(0.1)
        request(b'SH\x02', b'E9')
        request(b'NH\x03', b'D\0')

    log = boot('shortage', shortage, b'RAR1' + bytes([41, 3, 8, 0, 72, 1, 8, 0]))
    if len(re.findall(rb'v=20 .*cpl=3 .*SP=001b:0000000000022...', log)) != 8:
        raise SystemExit('rollback perturbed sibling')
    print('PASS: failed replacement preserves grant, generation and running sibling')
    raise SystemExit(0)


def stopped(log, slot, action):
    gate = rb'v=81 .*i=1 cpl=3 .*SP=001b:0000000000020... .*\nRAX=%016x' % action
    before, after = re.split(gate, log, maxsplit=1)
    after = re.split(rb'v=81 .*\nRAX=0000000000001[01]..', after, maxsplit=1)[0]
    task = rb'cpl=3 .*SP=001b:000000000002%d...' % (2 + slot)
    if not re.search(rb'v=20 .*' + task, before) or re.search(task, after):
        raise SystemExit('slot not running before stop or resumed after stop')
    if not re.search(rb'v=81 .*SP=001b:000000000002%d... .*\nRAX=00000000000007..' % (3 - slot), after):
        raise SystemExit('missing sibling exit after stop')


def observe(request):
    request(b'A\xfd\xff', b'B\0B\0')
    request(b'S)\0', b'B')

    time.sleep(0.30)
    request(b'S)\0', b'T\0')
    request(b'SH\0', b'E6')


log = boot('observe', observe)
if len(re.findall(rb'v=20 .*i=0 cpl=3 .*SP=001b:0000000000022...', log)) != 8:
    raise SystemExit('wrong async timeout budget')
print('PASS: live status, autonomous progress, timeout and independent exit')


def cancel(request):
    request(b'A\xfd\xff', b'B\0B\0')
    request(b'C)\0', b'C\0')
    request(b'S)\0', b'C\0')
    request(b'C)\0', b'D\0')
    time.sleep(0.25)
    request(b'SH\0', b'E6')
    request(b'L)\x01', b'E[')


log = boot('cancel', cancel)
stopped(log, 0, 0x1210)
print('PASS: cancel, sibling exit, independent relaunch')


def revoke(request):
    request(b'A\xff\xfd', b'B\0B\0')
    request(b'S)\0', b'B')
    request(b'RH\0', b'R\0')
    request(b'MH\0', b'M\x08')
    time.sleep(0.25)
    request(b'S)\0', b'E\xa5')
    request(b'SH\0', b'R\0')
    request(b'LH\x01', b'D\0')
    request(b'A\xff\xff', b'D\0D\0')


log = boot('revoke', revoke)
stopped(log, 1, 0xf01)
print('PASS: revoke running app and deny future launches')


def busy(request):
    request(b'A\xfd\xfd', b'B\0B\0')
    request(b'P\x01\x02', b'D\0D\0')
    request(b'L)\x01', b'D\0')
    request(b'A\x01\x02', b'D\0D\0')
    time.sleep(0.30)
    request(b'S)\0', b'T\0')
    request(b'SH\0', b'T\0')
    request(b'P\x01\x02', b'E[E9')


log = boot('busy', busy)
print('PASS: reject overlapping batches without resetting budgets')


def both(request):
    request(b'A\xfd\xfd', b'B\0B\0')
    request(b'C)\0', b'C\0')
    request(b'CH\0', b'C\0')
    request(b'P\x01\x02', b'E[E9')


boot('both', both)
print('PASS: release both on cancel and start again')


def once(request):
    request(b'A\xfd\xfd', b'B\0B\0')
    request(b'RH\0', b'R\0')
    request(b'C)\0', b'C\0')
    request(b'L)\x01', b'D\0')
    request(b'LH\x01', b'D\0')
    request(b'SH\0', b'R\0')


boot('once', once, b'RAR1' + bytes([41, 1, 8, 0, 72, 1, 8, 0]))
print('PASS: stopping a one-shot never restores rights')


def partial(request):
    request(b'A\xfa\xff', b'B\0B\0')
    request(b'S', b'')
    time.sleep(0.25)
    request(b'H\0', b'E6')
    request(b'S)\0', b'F\0')


log = boot('partial', partial)
if not re.search(rb'v=0e e=0007 i=0 cpl=3 .*SP=001b:0000000000022... .*CR2=000000000000d000', log):
    raise SystemExit('missing protection fault')
print('PASS: incomplete command does not stall sibling after fault')


def replace(request):
    request(b'AH\xfd', b'B\0B\0')
    request(b'MH\0', b'M\x38')
    request(b'N)\x01', b'H\x01')
    time.sleep(0.25)
    request(b'S)\x01', b'E[')
    request(b'SH\0', b'T\0')


trace = boot('replace', replace)
left, right = re.split(rb'v=81 .*SP=001b:0000000000020... .*\nRAX=0000000000001401', trace)
spinner = rb'v=20 .*cpl=3 .*SP=001b:0000000000023...'
if not re.search(spinner, left) or not re.search(spinner, right) or len(re.findall(spinner, trace)) != 8:
    raise SystemExit('sibling budget or progress lost across replacement')
print('PASS: replace finished app without resetting running sibling')


def stale(request):
    request(b'NH\xfd', b'H\x01')
    request(b'CH\x01', b'C\0')
    request(b'NH\xfd', b'H\x02')
    request(b'CH\x01', b'D\0')
    request(b'RH\x01', b'D\0')
    request(b'SH\x01', b'D\0')
    time.sleep(0.2)
    request(b'SH\x02', b'T\0')
    request(b'MH\0', b'M\x38')
    request(b'RH\x02', b'R\0')
    request(b'NH\x01', b'D\0')


trace = boot('stale', stale)
starts = re.split(rb'v=81 .*SP=001b:0000000000020... .*\nRAX=00000000000015fd', trace)
if len(starts) != 3 or len(re.findall(spinner, starts[2])) != 8:
    raise SystemExit('replacement did not receive its full budget')
print('PASS: stale status, cancel and revoke denied on reused slot')


def independent(request):
    request(b'NH\xfd', b'H\x01')
    request(b'N)\x02', b'H\x02')
    request(b'CH\x02', b'D\0')
    request(b'RH\0', b'D\0')
    time.sleep(0.2)
    request(b'SH\x01', b'T\0')
    request(b'S)\x02', b'EX')
    request(b'L)\x01', b'E[')
    request(b'S)\x02', b'D\0')
    request(b'S)\0', b'E[')


trace = boot('independent', independent)
start, end = re.split(rb'v=81 .*SP=001b:0000000000020... .*\nRAX=0000000000001402', trace)
exit_gate = rb'v=81 .*SP=001b:0000000000022... .*\nRAX=0000000000000758'
if not re.search(spinner, start) or not re.search(spinner, re.split(exit_gate, end)[1]):
    raise SystemExit('independent starts did not overlap')
print('PASS: independent starts, wrong-ID and zero-handle refusal, legacy transition')


def exhausted(request):
    for generation in range(1, 256):
        request(b'N)\x01', bytes([ord('H'), generation]))
        request(bytes([ord('S'), 41, generation]), b'E[', until_exit=True)
    request(b'NH\x01', b'D\0')
    request(b'N)\x01', b'D\0')
    request(b'S)\xff', b'E[')
    request(b'S)\x01', b'D\0')


boot('exhausted', exhausted)
print('PASS: no generation wrap or alias after 255 starts')


def occupied(request):
    request(b'N)\xfd', b'H\x01')
    request(b'N)\x03', b'D\0')
    request(b'C)\0', b'D\0')
    time.sleep(0.2)
    request(b'S)\x01', b'T\0')
    request(b'N)\x03', b'H\x02')
    time.sleep(0.1)
    request(b'S)\x02', b'EY')


boot('occupied', occupied)
print('PASS: occupied slot cannot be overwritten or cancelled by zero handle')
