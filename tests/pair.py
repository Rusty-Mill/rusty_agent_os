"""Networkless boot and trace checks for the native application registry."""
import argparse
from pathlib import Path
import re
import secrets
import subprocess

from worker import expect

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('image', type=Path)
parser.add_argument('app', type=Path)
parser.add_argument('companion', type=Path)
parser.add_argument('output', type=Path)
parser.add_argument('--pressure', action='store_true', help='expect five available frames')
args = parser.parse_args()
args.output.mkdir()
image = str(args.image.resolve()).replace(',', ',,')
cmd = ['qemu-system-x86_64', '-machine', 'pc,accel=tcg', '-m', '128M',
       # Charge guest instructions, not host scheduling delays during the prologue.
       '-icount', 'shift=5,sleep=off', '-smp', '1', '-nodefaults', '-no-user-config', '-no-reboot',
       '-display', 'none', '-monitor', 'none', '-nic', 'none', '-serial', 'stdio',
       '-boot', 'order=d,strict=on', '-drive',
       f'file={image},format=raw,media=cdrom,if=ide,readonly=on']


apps = [args.app, args.companion]
config = b'RAR1' + bytes([41, 3, 7, 0, 72, 1, 6, 0])


def boot(name, requests, manifest=config, images=apps):
    trace = args.output / (name + '.trace')
    path = args.output / (name + '.registry')
    path.write_bytes(manifest)
    argv = cmd + ['-d', 'int', '-D', str(trace), '-fw_cfg', 'name=opt/raos/profile,string=Launch']
    for key, item in zip(('registry', 'app0', 'app1'), [path, *images]):
        argv += ['-fw_cfg', f'name=opt/raos/{key},file=' + str(item.resolve()).replace(',', ',,')]
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as proc:
        try:
            expect(proc, b'raos: rust64 memory ok\nREG1 ' + bytes([manifest[4], manifest[8]]))
            for command, reply in requests:
                proc.stdin.write(command)
                expect(proc, reply)
        finally:
            proc.kill()
    log = trace.read_bytes()
    windows = re.split(rb'v=81 .*i=1 cpl=3 .*SP=001b:0000000000020... .*\nRAX=', log)[1:]
    calls = iter(windows)
    if [int(next(calls)[:16], 16) for _ in range(2)] != [0xe00, 0xe01]:
        raise SystemExit('no discovery')
    pairs = []
    for command, reply in requests:
        op, first, second = command
        if op == ord('S'):
            continue
        window = next(calls)
        if op == ord('P'):
            action = 0x20000 | first | (second << 8)
            pairs.append(window)
        else:
            slot = [manifest[4], manifest[8]].index(first)
            action = {ord('M'): 0xe00 + slot, ord('R'): 0xf00 + slot,
                      ord('L'): 0x1000 + (slot << 8) + second}[op]
        if int(window[:16], 16) != action:
            raise SystemExit(f'{name}: incorrect peer trap')
        if op in b'PL' and int(next(calls)[:16], 16) != 0xc00:
            raise SystemExit('missing reclamation check')
        if op in b'PL':
            exits = re.findall(rb'v=81 .*i=1 cpl=3 .*SP=001b:000000000002([23])... .*\nRAX=([0-9a-f]+)', window)
            actual = sorted((int(page) - 2, int(code, 16)) for page, code in exits)
            wanted = [(i // 2, 0x700 | reply[i + 1]) for i in range(0, len(reply), 2)
                      if reply[i] == ord('E')]
            if actual != wanted:
                raise SystemExit(f'{name}: wrong per-slot exits: {actual} vs {wanted}')
        if reply.startswith(b'D') and re.search(rb'cpl=3 .*SP=001b:000000000002[23]...', window):
            raise SystemExit('denied command ran')
    if next(calls, None) is not None:
        raise SystemExit('unexpected peer call')
    return pairs[0]


def progress(window):
    samples = []
    for record in re.split(rb'(?m)^\s*\d+: v=', window):
        match = re.match(rb'20 .*i=0 cpl=3 IP=0023:000000000000d... .*SP=001b:000000000002([23])... .*\nRAX=([0-9a-f]+)', record)
        if match:
            cr3 = re.search(rb'CR3=([0-9a-f]+)', record)
            samples.append((int(match[1]), int(match[2], 16), int(cr3[1], 16)))
    if [page for page, _, _ in samples[:8]] != [2, 3] * 4:
        raise SystemExit(f'no alternating execution: {samples}')
    until_exit = window.split(b'v=81 ', 1)[0]
    if len(re.findall(rb'v=20 .*i=0 cpl=3 .*SP=001b:000000000002[23]...', until_exit)) < 8:
        raise SystemExit('one job exited before both made progress')
    for slot, root in [(2, 0x2c000), (3, 0x30000)]:
        counts = [value for page, value, table in samples if page == slot and table == root]
        if len(counts) < 4 or not 0 < counts[1] < counts[2] < counts[3]:
            raise SystemExit(f'lost context: {samples}')


pair = b'P\xff\xff'
first = bytes([69, 255 ^ 0x5a])
second = bytes([69, (255 + 0x37) & 255])
if args.pressure:
    boot('rollback', [(pair, b'D\0D\0'), (b'S)\0', b'I\0'), (b'SH\0', b'I\0'),
                      (b'M)\0', b'M\x17'), (b'MH\0', b'M\x16'),
                      (b'L)\xff', first), (b'LH\xff', second), (pair, b'D\0D\0')],
         config[:5] + b'\x01' + config[6:])
    print('PASS: five-frame rollback preserves both one-shot grants')
    raise SystemExit(0)

boot('zero', [(b'P\x5a\xc9', b'E\0E\0'), (b'S)\0', b'E\0'), (b'SH\0', b'E\0'),
              (b'L)\xff', first)])
print('PASS: both zero exits, reclamation and subsequent launch')
progress(boot('both', [(pair, first + second), (b'S)\0', first), (b'SH\0', second)]))
print('PASS: overlapping lifetimes and distinct address spaces')
progress(boot('swapped', [(pair, second + first)], images=apps[::-1]))
print('PASS: reversed executable bindings')
denied = b'D\0D\0'
a, b = secrets.SystemRandom().sample(range(1, 240), 2)
left = bytes([69, a ^ 0x5a])
right = bytes([69, (b + 0x37) & 255])
boot('repeat', [(bytes([80, a, b]), left + right), (pair, first + second),
                (b'S)\0', first), (b'SH\0', second)], config[:9] + b'\x03' + config[10:])
print('PASS: separate arguments, fresh relaunch and per-ID history')
boot('spent', [(pair, first + second), (pair, denied), (b'S)\0', first), (b'SH\0', second),
               (b'MH\0', b'M\x06'), (bytes([76, 41, a]), left), (bytes([76, 72, b]), b'D\0')])
print('PASS: one-shot consumption, refusal preserves history')
boot('revoked', [(b'R)\0', b'R\0'), (pair, denied), (b'MH\0', b'M\x16'),
                 (bytes([76, 72, b]), right), (b'S)\0', b'R\0')])
print('PASS: selective revocation does not spend sibling grant')
boot('discover', [(pair, denied), (b'M)\0', b'M\x37'), (bytes([76, 41, a]), left)],
     config[:9] + b'\0' + config[10:])
print('PASS: discovery alone cannot authorize a batch')
for slot in range(2):
    for seed, status in [(250, b'F\0'), (253, b'T\0')]:
        inputs, outputs = [255, 255], [first, second]
        inputs[slot], outputs[slot] = seed, status
        window = boot(f'failure-{slot}-{seed}', [(b'P' + bytes(inputs), b''.join(outputs)),
                      (b'S)\0', outputs[0]), (b'SH\0', outputs[1]), (pair, denied),
                      (bytes([76, 41, a]), left)])
        task = rb'cpl=3 .*SP=001b:000000000002%d...' % (slot + 2)
        if seed == 250 and not re.search(rb'v=0e e=0007 i=0 ' + task + rb' .*CR2=000000000000d000', window):
            raise SystemExit('missing write fault')
        if seed == 253 and len(re.findall(rb'v=20 .*i=0 ' + task, window)) != config[slot * 4 + 6]:
            raise SystemExit('wrong per-app budget')
        print(f'PASS: slot {slot} {status[:1].decode()} isolated, sibling finished')
window = boot('stack', [(b'P\xff\xf9', first + b'F\0')])
if not re.search(rb'v=0e e=0005 i=0 cpl=3 .*SP=001b:0000000000023... .*CR2=0000000000022000', window):
    raise SystemExit('missing sibling read fault')
print('PASS: sibling stack read blocked')
