"""Networkless boot and trace checks for the opt-in ELF image."""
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


def boot(name, app, profile='Launch', allowed=False, key=0x5a):
    trace = args.output / (name + '.trace')
    argv = cmd + ['-d', 'int', '-D', str(trace)]
    if app:
        path = str(app.resolve()).replace(',', ',,')
        argv += ['-fw_cfg', f'name=opt/raos/app,file={path}']
    if profile:
        argv += ['-fw_cfg', f'name=opt/raos/profile,string={profile}']
    seeds = secrets.SystemRandom().sample(range(1, 250), 2)
    if allowed:
        seeds[1:1] = [250, 251, 252, 253, 254]
    with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0) as proc:
        try:
            expect(proc, b'raos: rust64 memory ok\nELF READY\n')
            for seed in seeds:
                proc.stdin.write(bytes([seed]))
                if not allowed:
                    expect(proc, b'DENIED\n')
                    break
                if seed == 254:
                    expect(proc, bytes([0xfd]))
                elif seed in (250, 251, 252):
                    expect(proc, b'FAULT\n')
                elif seed == 253:
                    expect(proc, b'TIMEOUT\n')
                else:
                    expect(proc, bytes([seed ^ key]))
            expect(proc, b'REVOKED\n')
        finally:
            proc.kill()
    log = trace.read_bytes()
    exits = re.findall(rb'v=81 .*i=1 cpl=3 IP=0023:000000000000d... .*SP=001b:0000000000022... .*\nRAX=([0-9a-f]+)', log)
    expected = [0x700 | (seeds[0] ^ key), 0xd00, 0xb00, 0x7fd, 0x700 | (seeds[-1] ^ key)] if allowed else []
    peer = [int(value, 16) for value in re.findall(
        rb'v=81 .*i=1 cpl=3 .*SP=001b:0000000000020... .*\nRAX=([0-9a-f]+)', log)]
    requested = seeds if allowed else seeds[:1]
    if peer != [op for seed in requested for op in (0xd00 | seed, 0xc00)] + [0x500, 0xd00, 0xc00]:
        raise SystemExit(f'{name}: missing launch, accounting or revoke check')
    if allowed:
        faults = re.findall(rb'v=0e e=(....) i=0 cpl=3 .*SP=001b:0000000000022... .*CR2=([0-9a-f]+)', log)
        if [(int(e, 16), int(addr, 16)) for e, addr in faults] != [(7, 0xd000), (0x15, 0x35000)]:
            raise SystemExit(f'{name}: wrong segment faults: {faults}')
        ticks = re.findall(rb'v=20 .*i=0 cpl=3 .*SP=001b:0000000000022...', log)
        if len(ticks) < 8:
            raise SystemExit('missing timer evidence')
    if [int(value, 16) for value in exits] != expected:
        raise SystemExit(f'{name}: unexpected app calls: {exits}')
    if not allowed and re.search(rb'cpl=3 .*SP=001b:000000000002[23]...', log):
        raise SystemExit(f'{name}: dispatched a rejected image')
    print('PASS:', name)


boot('fresh-data', args.app, allowed=True)
boot('missing', None)
boot('no-grant', args.app, None)
boot('worker', args.app, 'Worker')
probe(cmd + ['-fw_cfg', 'name=opt/raos/app,file=' + str(args.app.resolve()).replace(',', ',,')],
      'INVALID', args.output / 'recovery.trace')
print('PASS: recovery')
raw = args.app.read_bytes()
# Change the initialized word in the data segment without rebuilding the ISO.
if raw[8192:8200] != (0x5a).to_bytes(8, 'little'):
    raise SystemExit('unexpected probe data layout')
alternate = args.output / 'alternate.elf'
alternate.write_bytes(raw[:8192] + bytes([0x37]) + raw[8193:])
boot('alternate-data', alternate, allowed=True, key=0x37)
for name, offset, value in [
    ('bad-magic', 0, b'!'), ('wrong-arch', 18, b'!'), ('entry-in-data', 24, (0x35000).to_bytes(8, 'little')),
    ('extra-header', 56, b'\x03'), ('writable-code', 68, b'\x07'),
    ('dynamic', 120, b'\x02'), ('exec-data', 124, b'\x07'),
    ('alias', 128, (4096).to_bytes(8, 'little')), ('overflow', 128, b'\xff' * 8),
    ('overlap', 136, (0xd000).to_bytes(8, 'little')), ('bad-size', 160, bytes(8)),
    ('oversize-memory', 160, (4097).to_bytes(8, 'little')),
]:
    path = args.output / (name + '.elf')
    path.write_bytes(raw[:offset] + value + raw[offset + len(value):])
    boot(name, path)
for name, data in [('short', raw[:32]), ('cut-data', raw[:8193]), ('large', raw + bytes(12289))]:
    path = args.output / (name + '.elf')
    path.write_bytes(data)
    boot(name, path)
