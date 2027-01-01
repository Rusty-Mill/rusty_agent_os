"""Networkless boot and trace checks for the native application registry."""
import argparse
from pathlib import Path
import re
import secrets
import subprocess

from worker import expect, probe

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('image', type=Path)
parser.add_argument('app', type=Path)
parser.add_argument('output', type=Path)
args = parser.parse_args()
args.output.mkdir()
image = str(args.image.resolve()).replace(',', ',,')
cmd = ['qemu-system-x86_64', '-machine', 'pc,accel=tcg', '-m', '128M',
       '-smp', '1', '-nodefaults', '-no-user-config', '-no-reboot',
       '-display', 'none', '-monitor', 'none', '-nic', 'none', '-serial', 'stdio',
       '-boot', 'order=d,strict=on', '-drive',
       f'file={image},format=raw,media=cdrom,if=ide,readonly=on']


raw = args.app.read_bytes()
if raw[8192:8200] != (0x5a).to_bytes(8, 'little'):
    raise SystemExit('unexpected app probe data layout')
second = raw[:8192] + bytes([0x37]) + raw[8193:]
manifest = b'RAR1' + bytes([41, 3, 3, 0, 72, 1, 6, 0])


def boot(name, requests, config=manifest, apps=(raw, second), profile='Launch', ids=(41, 72)):
    trace = args.output / (name + '.trace')
    argv = cmd + ['-d', 'int', '-D', str(trace)]
    for key, content in zip(('registry', 'app0', 'app1'), (config, *apps)):
        if content is not None:
            path = args.output / f'{name}.{key}'
            path.write_bytes(content)
            argv += ['-fw_cfg', f'name=opt/raos/{key},file=' + str(path.resolve()).replace(',', ',,')]
    if profile:
        argv += ['-fw_cfg', f'name=opt/raos/profile,string={profile}']
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as proc:
        try:
            expect(proc, b'raos: rust64 memory ok\nREG1 ')
            expect(proc, bytes(ids))
            for op, ident, seed, status, result in requests:
                proc.stdin.write(bytes([ord(op), ident, seed]))
                expect(proc, bytes([ord(status), result]))
        finally:
            proc.kill()
    log = trace.read_bytes()
    exits = [int(value, 16) for value in re.findall(
        rb'v=81 .*i=1 cpl=3 .*SP=001b:0000000000022... .*\nRAX=([0-9a-f]+)', log)]
    expected = [0x700 | value for op, _, _, state, value in requests if op == 'L' and state == 'E']
    if not expected and not any(state in ('F', 'T') for _, _, _, state, _ in requests):
        if re.search(rb'cpl=3 .*SP=001b:000000000002[23]...', log):
            raise SystemExit(f'{name}: unexpected job dispatch')
    if exits != expected:
        raise SystemExit(f'{name}: unexpected job IPC {exits}')
    # Bound each attempt by the peer launch trap and its accounting call.
    windows = re.split(rb'v=81 .*i=1 cpl=3 .*SP=001b:0000000000020... .*\nRAX=', log)[1:]
    if [int(window[:16], 16) for window in windows[:2]] != [0xe00, 0xe01]:
        raise SystemExit(f'{name}: discovery missing')
    windows = iter(windows[2:])
    for op, ident, seed, state, value in requests:
        if ident not in ids or not ident or op not in 'LRM' or (op == 'R' and seed):
            continue
        slot = ids.index(ident)
        window = next(windows)
        if op == 'M':
            if int(window[:16], 16) != 0xe00 + slot:
                raise SystemExit('wrong manifest query')
            continue
        action = 0xf00 + slot if op == 'R' else 0x1000 + 256 * slot + seed
        if int(window[:16], 16) != action:
            raise SystemExit(f'{name}: wrong slot or operation')
        if op == 'R':
            continue
        if int(next(windows)[:16], 16) != 0xc00:
            raise SystemExit(f'{name}: accounting missing')
        job = rb'cpl=3 .*SP=001b:0000000000022...'
        if state == 'E' and not re.search(rb'v=81 .*i=1 ' + job + rb'.*\nRAX=%016x' % (0x700 | value), window):
            raise SystemExit(f'{name}: wrong per-launch exit')
        if state == 'D' and re.search(job, window):
            raise SystemExit(f'{name}: denied launch ran')
        if state == 'T' and len(re.findall(rb'v=20 .*i=0 ' + job, window)) != config[6 + slot * 4]:
            raise SystemExit(f'{name}: wrong budget')
        if state == 'F' and not re.search(rb'v=0e e=0007 i=0 ' + job + rb' .*CR2=000000000000d000', window):
            raise SystemExit(f'{name}: missing protection fault')
    if next(windows, None) is not None:
        raise SystemExit(f'{name}: unexpected peer call')
    print('PASS:', name)


a, b = secrets.SystemRandom().sample(range(1, 250), 2)
boot('inspect', [('M', 41, 0, 'M', 0x33), ('M', 72, 0, 'M', 0x16),
                 ('L', 72, a, 'E', a ^ 0x37), ('M', 72, 0, 'M', 6),
                 ('R', 41, 0, 'R', 0), ('M', 41, 0, 'M', 3), ('M', 0, 0, 'D', 0)])
boot('select', [('S', 41, 0, 'I', 0), ('L', 72, a, 'E', a ^ 0x37),
                ('L', 41, b, 'E', b ^ 0x5a), ('S', 72, 0, 'E', a ^ 0x37)])
boot('rights', [('L', 72, a, 'E', a ^ 0x37), ('L', 72, b, 'D', 0),
                ('S', 72, 0, 'E', a ^ 0x37), ('L', 41, b, 'E', b ^ 0x5a),
                ('R', 41, 0, 'R', 0), ('L', 41, a, 'D', 0), ('S', 41, 0, 'R', 0)])
boot('separate-revoke', [('R', 72, 0, 'R', 0), ('R', 72, 0, 'D', 0),
                         ('L', 72, a, 'D', 0), ('L', 41, b, 'E', b ^ 0x5a),
                         ('L', 41, a, 'E', a ^ 0x5a)])
boot('discovery-only', [('S', 41, 0, 'I', 0), ('L', 41, a, 'D', 0),
                        ('L', 99, b, 'D', 0), ('L', 0, b, 'D', 0)],
     manifest[:5] + bytes([0]) + manifest[6:])
boot('budgets', [('L', 41, 253, 'T', 0), ('S', 41, 0, 'T', 0),
                 ('L', 72, 253, 'T', 0), ('L', 72, b, 'D', 0),
                 ('L', 41, a, 'E', a ^ 0x5a)])
boot('fault-restart', [('L', 72, 250, 'F', 0), ('L', 72, a, 'D', 0),
                       ('S', 72, 0, 'F', 0), ('L', 41, 250, 'F', 0),
                       ('L', 41, b, 'E', b ^ 0x5a)])
denied = [('L', 41, a, 'D', 0), ('L', 72, b, 'D', 0), ('S', 0, 0, 'D', 0)]
for name, index, value in [('format', 3, 50), ('zero-id', 4, 0), ('duplicate', 8, 41),
                           ('unknown-right', 9, 5), ('restart-only', 5, 2),
                           ('zero-budget', 6, 0), ('excess-budget', 10, 9), ('reserved', 11, 1)]:
    changed = bytearray(manifest)
    changed[index] = value
    boot(name, denied, changed, ids=(0, 0))
for name, config in [('absent', None), ('truncated', manifest[:-1]), ('trailing', manifest + b'!')]:
    boot(name, denied, config, ids=(0, 0))
boot('missing-app', denied, apps=(raw, None), ids=(0, 0))
boot('bad-app', denied, apps=(raw, second[:1500]), ids=(0, 0))
boot('no-profile', denied, profile=None, ids=(0, 0))
boot('worker', denied, profile='Worker', ids=(0, 0))
boot('reordered', [('L', 72, b, 'E', b ^ 0x5a), ('L', 41, a, 'E', a ^ 0x37)],
     manifest[:4] + manifest[8:] + manifest[4:8], ids=(72, 41))
boot('invalid-command', [('X', 41, 0, 'D', 0), ('R', 41, 1, 'D', 0),
                          ('S', 41, 0, 'I', 0), ('L', 41, a, 'E', a ^ 0x5a)])
probe(cmd, 'INVALID', args.output / 'recovery.trace')
print('PASS: recovery')
