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
subprocess.run([sys.executable, str(root/'tools/make-store.py'), str(disk), '--workspace'],check=True)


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


import struct
import zlib


left = call('create', 'left')['handle']
right = call('create', 'right')['handle']
original = disk.read_bytes()
# Preserve parity, checksums, payloads and the commit marker, but introduce
# a sequence gap that cannot arise from alternating checkpoint writes.
gap = bytearray(original)
for pos in (512, 1024):
    seq = struct.unpack_from('<I', gap, pos + 8)[0]
    struct.pack_into('<I', gap, pos + 8, seq + 4)
    struct.pack_into('<I', gap, pos + 508, zlib.crc32(gap[pos:pos+508]))
disk.write_bytes(gap)
call('usage', error='mount refused')
check(disk.read_bytes() == gap, 'refuse nonadjacent valid checkpoints without repair')
disk.write_bytes(original)

source = a.output/'source'
target = a.output/'target'


def contents(handle):
    target.unlink(missing_ok=True)
    call('read', handle, 0, target)
    return target.read_bytes()


one, two = secrets.token_bytes(512), secrets.token_bytes(37)
for handle, value in ((left, one), (right, two)):
    source.write_bytes(value)
    call('write', handle, 0, source)
foreign = call('create', 'left', user=96)['handle']
before = disk.read_bytes()
call('exchange', left, foreign, error='denied')
call('exchange', left, right, user=96, error='denied')
call('exchange', left, 0xffffffff, error='stale')
call('exchange', left, left, error='invalid')
check(before == disk.read_bytes(), 'foreign, stale and duplicate handles cannot change either file')
call('exchange', left, right, cut=True, error='interrupted')
torn = disk.read_bytes()
changed = [i for i in range(32) if before[512*i:512*i+512] != torn[512*i:512*i+512]]
check(changed in ([1], [3]) and contents(left) == one and contents(right) == two,
      'cut after directory data retains both original files')
call('exchange', left, right)
after = disk.read_bytes()
commit = 512 * (changed[0] + 1)
check(torn[:commit] == after[:commit] and torn[commit+512:] == after[commit+512:] and
      torn != after, 'retry changes only the commit sector')
check(contents(left) == two and contents(right) == one and
      call('open', 'left')['handle'] == left and call('open', 'right')['handle'] == right,
      'publish both contents together without moving handles')
