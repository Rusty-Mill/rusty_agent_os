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
subprocess.run([sys.executable, str(root/'tools/make-store.py'), str(disk), '--files'],check=True)


def call(*cmd, user=83, error=None, cut=False):
    argv = [sys.executable, "-B", str(root/'tools/file-client.py'), '--bundle', str(a.bundle),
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


def readback(name, data, user=83):
    dest = a.output/'readback'
    if dest.exists():
        dest.unlink()
    info = call('read', name, dest, user=user)
    if dest.read_bytes()!=data or info['bytes']!=len(data):
        raise SystemExit('file content mismatch')


source = a.output/'source'
name = 'agent-notes.txt'
data = secrets.token_bytes(1024)
source.write_bytes(data)
call('create',name,source)
readback(name,data)
print('PASS: two-sector binary file survives a fresh boot')

def check(condition, label):
    if not condition:
        raise SystemExit(label)
    print('PASS:',label)


initial = disk.read_bytes()
check(initial[7*512:9*512]==data and not any(initial[9*512:]),'two distinct data sectors, no writes beyond bank')
check(call('list')==[dict(name=name,bytes=1024,owner=83,reader=0)],'owner directory listing')
check(call('list',user=96)==[], 'private name hidden from another directory view')
call('read', name, a.output/'denied',user=96,error='denied')
call('create',name,source,error='exists')
call('update','absent',source,error='missing')
check(disk.read_bytes()==initial,'failed commands leave disk unchanged')
call('share',name,96)
shared = disk.read_bytes()
readback(name,data,96)
check(call('list',user=96)[0]['owner']==83,'read-only share after reboot')
for action, args in [('delete',[]),('rename',['other']),('copy',['other']),('share',['97']),('update',[source])]:
    call(action,name,*args,user=96,error='denied')
check(disk.read_bytes()==shared,'read grant cannot mutate, copy or regrant')
copy='backup.bin'
call('copy',name,copy)
readback(copy,data)
check(len(call('list',user=96))==1,'copy has independent private permissions')
call('create','extra',source,error='quota')
call('rename',copy,name,error='exists')
new='agent-instruction.md'
call('rename',name,new)
call('read',name,a.output/'old',error='missing')
readback(new,data,96)
check(len(call('list'))==2,'rename preserves read grant and does not consume quota')
small=secrets.token_bytes(513)
source.write_bytes(small)
call('update',new,source)
readback(new,small,96)
readback(copy,data)
check(disk.read_bytes()[5*512:7*512]==small.ljust(1024,b'\0'),'short update clears slack and preserves independent copy')
call('revoke',new)
call('read',new,a.output/'revoked',user=96,error='denied')
check(call('list',user=96)==[],'revoked reader loses both lookup and read')
call('delete',copy)
source.write_bytes(b'')
call('create','empty',source)
readback('empty',b'')
check(len(call('list'))==2,'delete restores quota for zero-length file')
call('create','a',source,user=96)
call('create','b',source,user=96)
call('create','c',source,user=97,error='full')
check(len(call('list',user=96))==2,'global capacity and independent quotas')

# A halt after the first sector must not publish a partial update.
disk.write_bytes(initial)
source.write_bytes(secrets.token_bytes(1024))
call('update',name,source,cut=True,error='interrupted')
torn=disk.read_bytes()
check(torn[:5*512]==initial[:5*512] and torn[5*512:6*512]==source.read_bytes()[:512]
      and torn[6*512:]==initial[6*512:],'only the first inactive content sector changed before halt')
readback(name,data)
call('update',name,source)
readback(name,source.read_bytes())
latest=disk.read_bytes()
for sector in (1,2,5,6):
    broken=bytearray(latest)
    broken[sector*512+31]^=1
    disk.write_bytes(broken)
    readback(name,data)
    check(disk.read_bytes()==broken, f'rollback after damage to sector {sector} without writing on read')

disk.write_bytes(shared)
call('revoke',name)
broken=bytearray(disk.read_bytes())
broken[3*512]^=1
disk.write_bytes(broken)
call('read',name,a.output/'stale',user=96,error='denied')
readback(name,data)
check(call('list',user=96)==[],'fallback does not resurrect revoked grants')
broken[512]^=1
disk.write_bytes(broken)
call('list',error='mount refused')
check(disk.read_bytes()==broken,'no mount or format when both checkpoints invalid')

# Internally consistent metadata checksums must not bypass filename rules.
import struct
import zlib
broken=bytearray(latest)
for sector in (1,2):
    pos=sector*512
    broken[pos+12:pos+32]=b'../wrong'.ljust(20,b'\0')
    struct.pack_into('<I',broken,pos+508,zlib.crc32(broken[pos:pos+508]))
disk.write_bytes(broken)
readback(name,data)
check(call('list')[0]['name']==name,'invalid on-disk path rolls back despite matching checksums')

# Empty files, one sector and boundary lengths use the same path.
disk.write_bytes(initial)
for size in (0,1,511,512,513,1023,1024):
    x=secrets.token_bytes(size)
    source.write_bytes(x)
    call('update',name,source)
    readback(name,x)
check(call('list')[0]['bytes']==1024,'binary round-trips on both sides of sector boundaries')
source.write_bytes(bytes(1025))
before=disk.read_bytes()
call('update',name,source,error='file-client.py: error: file too large')
check(disk.read_bytes()==before,'oversize source refused before launch')
