"""Fresh-boot CLI acceptance; only ever use a new disposable virtual disk."""
from pathlib import Path
import argparse
import subprocess
import sys
import secrets
import json

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('bundle', type=Path)
p.add_argument('output', type=Path)
a = p.parse_args()
root = Path(__file__).resolve().parents[1]
a.output.mkdir()
disk = a.output/'files.raw'
subprocess.run([sys.executable, str(root/'tools/make-store.py'), str(disk), '--snapshots'],check=True)


def call(*cmd, user=83, error=None, cut=False):
    argv = [sys.executable, "-B", str(root/'tools/workspace.py'), '--bundle', str(a.bundle),
            '--disk', str(disk), '--id', str(user)]
    if cut:
        argv.append('--cut')
    result = subprocess.run(argv+list(map(str,cmd)),capture_output=True,timeout=12)
    if error:
        if result.returncode == 0 or result.stderr.decode().strip().splitlines()[-1] != error:
            raise SystemExit(f'{cmd}: expected {error}: {result}')
    elif result.returncode:
        raise SystemExit(f'{cmd}: {result.stderr.decode()}')
    else:
        return json.loads(result.stdout)


def check(value,label):
    if not value:
        raise SystemExit(label)
    print('PASS:',label)


check(call('usage')['entries'] == 0, 'new WSP2 volume mounts with a private empty root')

call('mkdir', 'tree')
call('mkdir', 'tree/empty')
left = call('create', 'tree/a')['handle']
right = call('create', 'b')['handle']
other = call('create', 'hidden', user=96)['handle']
source = a.output/'input'


def write(handle, data, user=83):
    for pos in range(0, len(data), 512):
        source.write_bytes(data[pos:pos+512])
        call('write', handle, pos, source, user=user)


first, second = secrets.token_bytes(603), secrets.token_bytes(43)
write(other, b'private', user=96)
write(left, first)
write(right, second)
before = disk.read_bytes()
call('snapshot', 1)
saved = disk.read_bytes()
check(saved[:32*512] == before[:32*512] and saved[42*512:] == before[42*512:] and
      saved[32*512:33*512] == saved[33*512:34*512] != bytes(512) and
      saved[34*512:37*512] == first.ljust(1024,b'\0') + second.ljust(512,b'\0') and
      saved[32*512+12+4*48:32*512+12+5*48] == bytes(48), 'capture only owner data and paired metadata outside live blocks')
call('snapshot', 1, error='exists')
check(disk.read_bytes() == saved, 'occupied revision cannot be overwritten')

expected = {'tree': None, 'tree/empty': None, 'tree/a': first.hex(), 'b': second.hex()}
call('inspect', 1, user=96, error='missing')
check(call('inspect', 1) == expected and disk.read_bytes() == saved,
      'inspect nested tree, empty directory and exact bytes with owner isolation')
call('snapshot', 1, user=96)
check(call('inspect', 1, user=96) == {'hidden': b'private'.hex()},
      'same slot number resolves to an independent owner revision')
call('remove', 'tree/a')
call('remove', 'tree/empty')
new = call('create', 'tree/new')['handle']
replacement = secrets.token_bytes(700)
write(new, replacement)
write(right, b'Z' * 44)
call('snapshot', 2)
check(call('inspect', 1) == expected and call('inspect', 2) == {
    'tree': None, 'tree/new': replacement.hex(), 'b': (b'Z'*44).hex()},
    'both revisions survive deletion, edits and live sector reuse')

check(call('compare', 1, 2) == {'added': ['tree/new'], 'removed': ['tree/a', 'tree/empty'],
                                'changed': ['b']}, 'diff includes additions, removals and changed bytes')
write(right, b'Q'*44)
call('snapshot', 3)
check(call('compare', 2, 3) == {'added': [], 'removed': [], 'changed': ['b']},
      'same-size content change is not hidden by identical paths')

intact = disk.read_bytes()
for offset in (33*512+4, 36*512+12):
    damaged = bytearray(intact)
    damaged[offset] ^= 1
    disk.write_bytes(damaged)
    call('inspect', 1, error='io')
    call('snapshot', 1, error='exists')
    if disk.read_bytes() != damaged or call('open', 'b')['handle'] != right:
        raise SystemExit('damage changed disk or live file')
check(disk.read_bytes() == damaged, 'damaged manifest and payload refused without repair')
disk.write_bytes(intact)
call('snapshot', 2, user=96, cut=True, error='interrupted')
torn = disk.read_bytes()
call('inspect', 2, user=96, error='io')
call('snapshot', 2, user=96, error='exists')
check(torn[:72*512] == intact[:72*512] and torn[72*512:73*512] != bytes(512) and
      torn[73*512:74*512] == bytes(512) and torn[75*512:] == intact[75*512:] and
      call('inspect', 1, user=96) == {'hidden': b'private'.hex()} and disk.read_bytes() == torn,
      'cut before second manifest preserves earlier history and quarantines incomplete slot')

# Last owner and last revision at the eight-sector per-owner limit.
large = call('create', 'large', user=97)['handle']
more = call('create', 'more', user=97)['handle']
a1, a2 = secrets.token_bytes(3072), secrets.token_bytes(1024)
write(large, a1, user=97)
write(more, a2, user=97)
call('snapshot', 3, user=97)
check(call('inspect', 3, user=97) == {'large': a1.hex(), 'more': a2.hex()},
      'last bank and slot retain all eight owner blocks')
from history_session import session
peer_data = (first[:512], a1[:512])
check(session(a.bundle, disk, (12,1,7), large, peer_data),
      'unmapped history read leaves peer snapshot and live reads working in one boot')
check(session(a.bundle, disk, (11,2,0), large, peer_data),
      'incomplete history leaves peer snapshot and live reads working in one boot')
disk = a.output/'legacy.raw'
subprocess.run([sys.executable, str(root/'tools/make-store.py'), str(disk), '--workspace'],check=True)
legacy = disk.read_bytes()
call('snapshot', 1, error='io')
check(disk.read_bytes() == legacy, 'legacy volume refuses snapshot writes without conversion')
