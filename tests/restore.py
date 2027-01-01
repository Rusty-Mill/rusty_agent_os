"""Fresh-boot CLI acceptance; only ever use a new disposable virtual disk."""
from pathlib import Path
import argparse
import subprocess
import sys
import secrets
import json
import struct
import zlib
from types import SimpleNamespace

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


source = a.output/'input'


def write(handle, data, user=83):
    for pos in range(0, len(data), 512):
        source.write_bytes(data[pos:pos+512])
        call('write', handle, pos, source, user=user)


target = a.output/'returned'


def read(handle, pos=0, **kwargs):
    target.unlink(missing_ok=True)
    call('read', handle, pos, target, **kwargs)
    if 'error' not in kwargs:
        return target.read_bytes()


call('mkdir','docs')
call('mkdir','docs/empty')
old = call('create','docs/a')['handle']
saved = secrets.token_bytes(900)
write(old, saved)
call('snapshot',1)
call('remove','docs/a')
call('remove','docs/empty')
call('remove','docs')
peer = call('create','docs',user=96)['handle']
write(peer,b'peer',user=96)
current = call('create','current')['handle']
write(current,b'live')
call('snapshot',2)
before = disk.read_bytes()
call('restore',1,user=96,error='missing')
check(disk.read_bytes()==before, 'another owner cannot restore a foreign revision')
sys.path.insert(0,str(root/'tools'))
from file_guest import launch
packet = bytearray(1088)
struct.pack_into('<II',packet,40,13,1)
try:
    launch(SimpleNamespace(id=83,bundle=a.bundle,disk=disk,cut=False),packet,'workspace',b'WSP1',grant=False)
except SystemExit as error:
    if str(error) != 'FILE permission denied':
        raise
else:
    raise SystemExit('restore reached FILE without permission')
check(disk.read_bytes()==before, 'withdrawn FILE permission prevents restoration despite saved ownership')
for index in (33*512,35*512):
    bad = bytearray(before)
    bad[index] ^= 1
    disk.write_bytes(bad)
    call('restore',1,error='io')
    if disk.read_bytes()!=bad:
        raise SystemExit('invalid snapshot caused writes')
check(read(current)==b'live', 'manifest or payload damage causes no restore writes')
disk.write_bytes(before)
call('restore',1)
restored = call('open','docs/a')['handle']
check(call('list') == ['docs'] and call('list','docs/empty') == [] and
      read(restored)+read(restored,512)==saved, 'restore nested tree despite peer occupying its former slots')
read(old,error='stale')
read(current,error='stale')
read(restored,user=96,error='denied')
check(restored>current and read(peer,user=96)==b'peer' and
      disk.read_bytes()[32*512:]==before[32*512:], 'fresh handles, current owner isolation and immutable history')

log = call('audit')
check(len(log)==1 and log[0]['slot']==1 and call('audit',user=96)==[],
      'commit publishes a private restore record with the new tree')
call('create','later')
call('restore',2,cut=True,error='interrupted')
check(call('audit')==log and read(restored)+read(restored,512)==saved and 'later' in call('list'),
      'interrupted directory publication leaves original data and audit together')
call('restore',2)
next_log = call('audit')
check(next_log[:1]==log and len(next_log)==2 and next_log[1]['slot']==2 and
      next_log[1]['sequence']>log[0]['sequence'] and call('list')==['current'] and
      read(call('open','current')['handle'])==b'live', 'restore retains audit through ordinary commits and retry')

# Forge a structurally valid but contradictory prior audit entry in both
# sectors of the latest checkpoint. Independent of guest validation code.
consistent = disk.read_bytes()
conflict = bytearray(consistent)
start = 1 if next_log[-1]['sequence'] % 2 else 3
for lba in (start,start+1):
    offset = lba*512
    struct.pack_into('<I',conflict,offset+77*4,(83<<8)|3)
    struct.pack_into('<I',conflict,offset+508,zlib.crc32(conflict[offset:offset+508]))
disk.write_bytes(conflict)
call('audit',error='mount refused')
check(disk.read_bytes()==conflict, 'checksum-valid conflicting audit prefixes fail closed')
disk.write_bytes(consistent)

# Reject row exhaustion before touching high water, payloads or audit.
for name in ('p','q','r'):
    call('create',name,user=96)
full = disk.read_bytes()
call('restore',1,error='full')
check(disk.read_bytes()==full, 'insufficient directory slots leave peer and owner untouched')
for name in ('p','q','r'):
    call('remove',name,user=96)
call('snapshot',1,user=96)
call('restore',1,user=96)
check(call('audit')==next_log and len(call('audit',user=96))==1 and
      read(call('open','docs',user=96)['handle'],user=96)==b'peer',
      'peer restore preserves caller history and exposes only peer audit')

# A data-heavy restore requires disjoint scratch sectors, even if the
# destination alone would fit. No overwriting blocks of the live revision.
large = call('create','large')['handle']
more = call('create','more')['handle']
write(large,secrets.token_bytes(3072))
write(more,secrets.token_bytes(512))
call('snapshot',3)
full = disk.read_bytes()
call('restore',3,error='full')
check(disk.read_bytes()==full, 'insufficient copy-on-write space fails before any disk mutation')
call('remove','more')
call('restore',3)
check(call('usage')['blocks']==8 and call('audit')[-1]['slot']==3,
      'all eight saved blocks restored with exactly eight free sectors')

# On a separate volume, restore the empty root and exercise the log limit.
disk = a.output/'empty.raw'
subprocess.run([sys.executable,str(root/'tools/make-store.py'),str(disk),'--snapshots'],check=True)
call('snapshot',1)
call('create','discard')
call('restore',1)
check(call('list')==[], 'empty revision removes later files')
for _ in range(7):
    call('restore',1)
limit = disk.read_bytes()
call('restore',1,error='full')
check(len(call('audit'))==8 and disk.read_bytes()==limit,
      'bounded owner audit refuses a ninth restore without truncating evidence')
call('snapshot',1,user=96)
call('restore',1,user=96)
check(len(call('audit',user=96))==1 and len(call('audit'))==8,
      'one owner cannot consume another owner’s restore log capacity')
