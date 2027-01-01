"""A live issuer reconciles with a re-booted AGT1 destination."""
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import zlib
from federation_guest import boot,link,machine

bundle=Path(sys.argv[1])
out=Path(sys.argv[2])
out.mkdir()
installer=Path(__file__).resolve().parents[1]/'tools/install-runtime.py'


def check(ok,label):
    if not ok:
        raise SystemExit(label)
    print('PASS:',label)


def install(directory,role):
    directory.mkdir()
    for name in ('workspace','sum','primes'):
        shutil.copyfile(bundle/(name+'.elf'),directory/(name+'.elf'))
    shutil.copyfile(bundle/(role+'.elf'),directory/'dispatch.elf')
    disk=directory/'job.raw'
    subprocess.run([sys.executable,'-B',str(installer),'--bundle',str(directory),
                    '--agents','--allow','none',str(disk)],check=True)
    return disk


disk=install(out/'early','receipt-early')
empty=disk.read_bytes()
check(boot(bundle,disk,'X',56,fault=True)=='fault' and disk.read_bytes()!=empty,
      'injected destination failure leaves only a created FILE entry')
partial=disk.read_bytes()
check(boot(bundle,disk,'N',17)==246 and boot(bundle,disk,'X',56)==246 and disk.read_bytes()==partial,
      'an incomplete receipt cannot be filled in by lookup or a second grant')

reconciled=[]
for n in range(1,5):
    directory=out/str(n)
    disk=install(directory,'receipt-cut')
    job=16+n
    answer=0x90+n*(n+1)//2
    with machine(bundle,directory,'issuer') as origin:
        with link() as send:
            frame=send(origin(83,job))
            if frame!=job or boot(bundle,disk,'X',39+frame,fault=True)!='fault':
                raise SystemExit('grant did not reach the intended cut')
        committed=disk.read_bytes()
        if origin(83,job)!=job or origin(83,16+(n%4)+1)!=244:
            raise SystemExit('lost pending binding')
        with link() as send:
            replay=boot(bundle,disk,'N',send(origin(83,job)))
            if replay!=answer or origin(83,send(replay,True))!=answer or origin(83,job)!=answer:
                raise SystemExit('incorrect cross-boot receipt')
            if disk.read_bytes()!=committed:
                raise SystemExit('reconciliation mutated the volume')
            reconciled.append(replay)
check(reconciled==[0x91,0x93,0x96,0x9a],'live issuer reconciles all four operands across destination fault and reconnect')

latest=max((1,3),key=lambda i:struct.unpack_from('<I',committed,i*512+8)[0])
start=512*(5+(committed[latest*512+32]&15))
for offset in (3,4,6,7,63):
    bad=bytearray(committed)
    bad[start+offset]^=1
    for index in (latest,latest+1):
        pos=512*index
        struct.pack_into('<I',bad,pos+36,zlib.crc32(bad[start:start+512]))
        struct.pack_into('<I',bad,pos+508,zlib.crc32(bad[pos:pos+508]))
    disk.write_bytes(bad)
    if boot(bundle,disk,'N',job)!=246 or boot(bundle,disk,'X',59)!=246 or disk.read_bytes()!=bad:
        raise SystemExit('noncanonical receipt accepted')
check(disk.read_bytes()==bad,'valid frame cannot mask changed version, owner, result, budget or padding')
