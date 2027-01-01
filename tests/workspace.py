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


call('mkdir','work')
call('mkdir','work/logs')
name='work/logs/build.txt'
h=call('create',name)['handle']
check(call('open',name)['handle']==h and call('list','work/logs')==['build.txt'], 'nested path and persistent file handle')

call('remove','work',error='not empty')
call('create',name,error='exists')
call('open',name,user=96,error='missing')
check(call('list',user=96)==[] and call('list')==['work'],'private root and nonempty directory refusal')
src=a.output/'input'
dst=a.output/'output'

def write(handle,offset,data,**kwargs):
    src.write_bytes(data)
    return call('write',handle,offset,src,**kwargs)


def read(handle,offset,**kwargs):
    dst.unlink(missing_ok=True)
    call('read',handle,offset,dst,**kwargs)
    return dst.read_bytes() if dst.exists() else None


data=secrets.token_bytes(2600)
for off in range(0,len(data),512):
    write(h,off,data[off:off+512])
check(b''.join(read(h,i) for i in range(0,len(data),512))==data,'six dynamically allocated sectors across reboots')
check(call('usage')==dict(entries=3,bytes=2600,blocks=6,free_blocks=10),'logical size and allocated sector accounting')
write(h,1020,b'abcd')
data=data[:1020]+b'abcd'+data[1024:]
check(read(h,1000)==data[1000:1024] and read(h,1024)==data[1024:1536], 'partial overwrite preserves both sides of sector boundary')
check(read(h,len(data))==b'', 'end of file')
before=disk.read_bytes()
read(h,0,user=96,error='denied')
write(h,0,b'x',user=96,error='denied')
write(h,len(data)+1,b'x',error='invalid')
write(h,511,b'xx',error='invalid')
check(disk.read_bytes()==before,'foreign handle, hole and cross-block write leave disk unchanged')

import struct
import zlib


def directory(image):
    pairs=[]
    for sector in (1,3):
        start=sector*512
        d=image[start:start+512]
        c=image[start+512:start+1024]
        if d[:4]!=b'DAT1' or c[:4]!=b'END1' or d[4:508]!=c[4:508]:
            continue
        if all(zlib.crc32(buf[:508])==struct.unpack_from('<I',buf,508)[0] for buf in (d,c)):
            pairs.append((struct.unpack_from('<I',d,8)[0],start,d))
    return max(pairs)


seq,start,block=directory(before)
row=struct.unpack_from('<12I',block,12+2*48)
refs=[(row[5]>>(4*j))&15 for j in range(6)]
chunks=[before[(5+b)*512:(6+b)*512] for b in refs]
check(len(set(refs))==6 and b''.join(chunks)==data.ljust(3072,b'\0') and
      all(zlib.crc32(c)==row[i+6] for i,c in enumerate(chunks)), 'independent owner data, map and CRC decoding')
write(h,0,b'cut',cut=True,error='interrupted')
torn=disk.read_bytes()
changed=[i for i in range(32) if torn[i*512:(i+1)*512]!=before[i*512:(i+1)*512]]
check(len(changed)==1 and 5<=changed[0]<=20 and changed[0]-5 not in refs and read(h,0)==data[:512], 'cut modifies one free sector and leaves current map readable')
write(h,0,b'new')
check(read(h,0)==b'new'+data[3:512] and call('usage')['blocks']==6,'retry reclaims uncommitted sector')
call('remove',name)
check(call('usage')['blocks']==0,'deletion reclaims every content block')
h2=call('create',name)['handle']
read(h,0,error='stale')
write(h,0,b'x',error='stale')
check(h2!=h and read(h2,0)==b'', 'slot reuse rejects prior handle')
# Lose the latest create checkpoint; no later create can recycle its number.
image=bytearray(disk.read_bytes())
_,start,_=directory(image)
image[start+512]^=1
disk.write_bytes(image)
call('open',name,error='missing')
h3=call('create',name)['handle']
check(h3>h2,'generation survives directory rollback without handle alias')
read(h2,0,error='stale')

call('remove',name)
call('remove','work/logs')
call('remove','work')
check(call('usage')['entries']==0,'bottom-up directory removal releases slots')
base=disk.read_bytes()
x=call('create','notes')['handle']
y=call('create','tail')['handle']
for j in range(6):
    write(x,512*j,bytes([j])*512)
write(y,0,b'a'*512)
write(y,512,b'b'*512)
full_owner=disk.read_bytes()
write(y,1024,b'c',error='quota')
check(disk.read_bytes()==full_owner and call('usage')['blocks']==8,'owner quota at eight blocks without partial allocation')
z=call('create','notes',user=96)['handle']
last=call('create','more',user=96)['handle']
for j in range(6):
    write(z,512*j,bytes([j+10])*512,user=96)
write(last,0,b'c'*512,user=96)
write(last,512,b'd',user=96,error='full')
write(last,100,b'!',user=96)
check(call('usage',user=96)['free_blocks']==1 and read(last,100,user=96)[0]==33,'reserved spare permits overwrite at logical capacity')
check(read(x,0)==bytes(512) and read(z,0,user=96)==bytes([10])*512,'same name in two private roots has independent content')
call('remove','notes')
write(last,512,b'new',user=96)
check(read(last,512,user=96)==b'new','released blocks can be reused by another owner')
# Make both directory pairs internally consistent but map two logical blocks
# onto the same physical sector, with matching content checksums.
corrupt=bytearray(full_owner)
for lba in range(1,5):
    pos=512*lba
    mapping=struct.unpack_from('<I',corrupt,pos+32)[0]
    struct.pack_into('<I',corrupt,pos+32,(mapping&~240)|((mapping&15)<<4))
    corrupt[pos+40:pos+44]=corrupt[pos+36:pos+40]
    struct.pack_into('<I',corrupt,pos+508,zlib.crc32(corrupt[pos:pos+508]))
disk.write_bytes(corrupt)
call('list',error='mount refused')
check(disk.read_bytes()==corrupt,'checksum-valid overlapping allocation refused')
bad=bytearray(base)
bad[21*512+4]^=1
disk.write_bytes(bad)
call('list',error='mount refused')
check(disk.read_bytes()==bad,'damaged generation counter refuses mount')
# Successful creation followed by a cut on its first allocation.
disk.write_bytes(base)
fresh=call('create','fresh')['handle']
write(fresh,0,b'uncommitted',cut=True,error='interrupted')
check(read(fresh,0)==b'' and call('usage')['blocks']==0,'first allocation cut leaves an empty file and no leaked blocks')

# A well-formed mapping may still exceed one owner's budget. Extend the
# second file in both copies with distinct free sectors and matching CRCs.
excess=bytearray(full_owner)
for lba in range(1,5):
    pos=lba*512
    r=pos+12+48
    struct.pack_into('<I',excess,r+16,(1536<<16)|83)
    struct.pack_into('<I',excess,r+20,0x876)
    for i in range(3):
        at=(11+i)*512
        struct.pack_into('<I',excess,r+24+i*4,zlib.crc32(excess[at:at+512]))
    struct.pack_into('<I',excess,pos+508,zlib.crc32(excess[pos:pos+508]))
disk.write_bytes(excess)
call('usage',error='mount refused')
check(disk.read_bytes()==excess,'reject internally consistent over-quota volume')
