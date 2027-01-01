"""Fresh AGT1 boots on a dedicated, disposable one-job receipt volume."""
from pathlib import Path
import shutil
import secrets
import struct
import subprocess
import sys
import time
import zlib

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'tools'))
from runtime import command,hold_volume,exchange

bundle=Path(sys.argv[1])
out=Path(sys.argv[2])
out.mkdir()
disk=out/'receipt.raw'
subprocess.run([sys.executable,'-B',str(root/'tools/install-runtime.py'),'--bundle',str(bundle),
                '--agents','--allow','none',str(disk)],check=True)


def check(ok,label):
    if not ok:
        raise SystemExit(label)
    print('PASS:',label)


def boot(op,value,damaged=False,fault=False):
    cmd=command(bundle/'agents.iso',disk)+['-fw_cfg','name=opt/raos/profile,string=Launch']
    with hold_volume(disk),subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as p:
        try:
            banner=b'raos: rust64 memory ok\n'
            if damaged:
                banner+=b'K0 ERROR invalid-installation\nK0 READY Recovery\n'
            else:
                banner+=b'AGT1 '+bytes([41,83,96,97])
            if exchange(p,len(banner))!=banner:
                raise SystemExit('unexpected admission')
            if damaged:
                return
            p.stdin.write(b'N)\0'+bytes([ord(op),83,value]))
            if exchange(p,4)!=b'H\1H\2':
                raise SystemExit('launch refused')
            for _ in range(100):
                time.sleep(.01)
                p.stdin.write(b'SS\2')
                status,result=exchange(p,2)
                if fault and status==70:
                    return 'fault'
                if status==69:
                    return result
                if status not in b'BW':
                    raise SystemExit('executor fault')
            raise SystemExit('unknown outcome')
        finally:
            p.kill()


n=2+secrets.randbelow(3)
frame=16+n
answer=0x90+n*(n+1)//2
empty=disk.read_bytes()
check(boot('N',frame)==241 and disk.read_bytes()==empty,'a peer cannot provision missing authority')
check(boot('X',55+n)==answer,'one explicit owner grant publishes a receipt before acknowledgement')
settled=disk.read_bytes()
check(settled!=empty and boot('N',frame)==answer and disk.read_bytes()==settled,
      'reboot reconciles an unacknowledged job without another disk change')
check(boot('X',55+n)==answer and boot('X',56)==244 and boot('N',17)==244 and disk.read_bytes()==settled,
      'repeated grant and conflicting operand cannot overwrite a settled identity')
check(boot('N',0x21)==240 and boot('X',60)==240 and disk.read_bytes()==settled,
      'new IDs and excess grant codes refused after reboot')
latest=max((1,3),key=lambda i:struct.unpack_from('<I',settled,i*512+8)[0])
block=5+(settled[latest*512+32]&15)
for payload in (bytes(64),bytes([1])*64):
    damaged=bytearray(settled)
    damaged[block*512:block*512+64]=payload
    for index in (latest,latest+1):
        pos=512*index
        struct.pack_into('<I',damaged,pos+36,zlib.crc32(damaged[block*512:(block+1)*512]))
        struct.pack_into('<I',damaged,pos+508,zlib.crc32(damaged[pos:pos+508]))
    disk.write_bytes(damaged)
    if boot('X',56)!=246 or disk.read_bytes()!=damaged:
        raise SystemExit('invalid receipt treated as blank')
check(disk.read_bytes()==damaged,'checksum-valid malformed records never authorize replacement')
for sector in (latest,latest+1,block):
    bad=bytearray(settled)
    bad[sector*512]^=1
    disk.write_bytes(bad)
    boot('N',frame,damaged=True)
    if disk.read_bytes()!=bad:
        raise SystemExit('damaged volume modified')
check(disk.read_bytes()==bad,'damaged checkpoint or receipt cannot roll back into writable admission')
# Install the test-only post-publication fault build on another new volume.
disk=out/'fault.raw'
fixture=out/'cut'
fixture.mkdir()
for role in ('workspace','sum','primes'):
    shutil.copyfile(bundle/(role+'.elf'),fixture/(role+'.elf'))
shutil.copyfile(bundle/'receipt-cut.elf',fixture/'dispatch.elf')
subprocess.run([sys.executable,'-B',str(root/'tools/install-runtime.py'),'--bundle',str(fixture),
                '--agents','--allow','none',str(disk)],check=True)
check(boot('X',55+n,fault=True)=='fault','executor stops after publication before returning its result')
committed=disk.read_bytes()
check(boot('N',frame)==answer and boot('X',55+n)==answer and disk.read_bytes()==committed,
      'after guest fault both reconciliation and repeated authorization read the original receipt')
