"""Independent boots on fresh AGT1 disks; never attach an existing disk."""
from pathlib import Path
import argparse
import json
import subprocess
import sys

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('bundle',type=Path)
p.add_argument('output',type=Path)
a=p.parse_args()
a.output.mkdir()
tools=Path(__file__).resolve().parents[1]/'tools'

def check(ok,label):
    if not ok:
        raise SystemExit('failed: '+label)
    print('PASS:',label)


def install(name,*flags):
    path=a.output/(name+'.raw')
    subprocess.run([sys.executable,'-B',str(tools/'install-runtime.py'),'--bundle',str(a.bundle),
                    '--agents',*flags,str(path)],check=True)
    return path


def cli(*args,error=None):
    result=subprocess.run([sys.executable,'-B',str(tools/'agents.py'),'--iso',str(a.bundle/'agents.iso'),
                           '--disk',str(disk),*map(str,args)],capture_output=True,text=True,timeout=15)
    if error:
        if not result.returncode or error not in result.stderr or result.stdout or 'Traceback' in result.stderr:
            raise SystemExit(f'expected {error}: {result}')
        return
    if result.returncode:
        raise SystemExit(result.stderr)
    return json.loads(result.stdout)


import time
import re
import struct
import zlib
sys.path.insert(0,str(tools))
from runtime import command
from file_guest import exchange


disk=install('replay')
cli('submit','sum',10)
cli('pipe','primes',1,'--when','odd')
cli('submit','sum',6)
cli('cancel',3)
cli('submit','sum',8)
cli('run',2)
before=disk.read_bytes()
check(cli('replay',1)==dict(mode='recorded',execution=cli('show',1)) and disk.read_bytes()==before,
      'replay returns the verified literal execution without advancing the queue')
check(cli('replay',2)==dict(mode='recorded',execution=cli('show',2)) and disk.read_bytes()==before,
      'replay validates the conditional source and recorded prime result across boots')
cli('replay',3,error='invalid transition')
cli('replay',4,error='invalid transition')
cli('replay',8,error='missing task')
check(disk.read_bytes()==before,'cancelled, pending and absent records refuse replay without changes')

def receipt(label,task,expected):
    trace=a.output/(label+'.trace')
    cmd=command(a.bundle/'agents.iso',disk)+['-fw_cfg','name=opt/raos/profile,string=Launch','-d','int','-D',str(trace)]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
        try:
            banner=b'raos: rust64 memory ok\nAGT1 '+bytes([41,83,96,97])
            if exchange(proc,len(banner))!=banner:
                raise SystemExit('boot failed')
            proc.stdin.write(b'N)\0XS'+bytes([47+task]))
            if exchange(proc,4)!=b'H\1H\2':
                raise SystemExit('admission failed')
            for _ in range(80):
                time.sleep(.01)
                proc.stdin.write(b'SS\2')
                reply=exchange(proc,2)
                if reply[0] not in b'BW':
                    break
            if reply!=bytes([69,expected]):
                raise SystemExit(f'wrong replay receipt: {reply}')
        finally:
            proc.kill()
    return [(int(s)-2,int(v,16),int(w,16)) for v,s,w in re.findall(
        rb'v=(..) .*cpl=3 .*SP=001b:000000000002([2-5])... .*\nRAX=([0-9a-f]{16})',trace.read_bytes())]


events=receipt('native',2,2)
requests=[w&0xffffffff for s,v,w in events if s==1 and v==129 and w>>60==7]
check(requests==[0x103,7] and not any(s>=2 for s,v,w in events) and disk.read_bytes()==before,
      'CPL3 dispatcher only opens and reads FILE with both worker slots dormant')


def change(offset,value):
    # Keep all container checksums valid; the dispatcher must reject semantic drift.
    raw=bytearray(before)
    latest=max((1,3),key=lambda n:struct.unpack_from('<I',raw,n*512+8)[0])
    data=(5+(raw[latest*512+32]&15))*512
    raw[data+offset]=value
    for sector in (latest,latest+1):
        pos=sector*512
        struct.pack_into('<I',raw,pos+36,zlib.crc32(raw[data:data+512]))
        struct.pack_into('<I',raw,pos+508,zlib.crc32(raw[pos:pos+508]))
    disk.write_bytes(raw)
    return raw


verified=[]
for index,(offset,value) in enumerate([(11,15),(3,54),(13,1),(9,19),(10,201),(1,2),(8,64+55)]):
    damaged=change(offset,value)
    verified.append(receipt(f'inconsistent-{index}',2,243))
    if disk.read_bytes()!=damaged:
        raise SystemExit('verification wrote to damaged queue')
check(len(verified)==7 and all(verified),'checksum-valid result, parent, history, condition and dependency inconsistencies refused')
disk.write_bytes(before)
cli('submit','primes',1)
cli('priority',5,'high')
cli('next')
check(cli('replay',5)['execution']['result']==0,'completed zero is not a missing result')
