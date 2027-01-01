"""Independent boots on fresh AGT1 disks; never attach an existing disk."""
from pathlib import Path
import argparse
import json
import secrets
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
        if not result.returncode or error not in result.stderr:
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


def batch(label,budget,expected):
    trace=a.output/(label+'.trace')
    cmd=command(a.bundle/'agents.iso',disk)+['-fw_cfg','name=opt/raos/profile,string=Launch','-d','int','-D',str(trace)]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
        try:
            banner=b'raos: rust64 memory ok\nAGT1 '+bytes([41,83,96,97])
            if exchange(proc,len(banner))!=banner:
                raise SystemExit('boot failed')
            proc.stdin.write(b'N)\0N`\0Na\0NS'+bytes([251+budget]))
            if exchange(proc,8)!=b'H\1H\2H\3H\4':
                raise SystemExit('admission failed')
            for _ in range(80):
                time.sleep(.01)
                proc.stdin.write(b'SS\4')
                reply=exchange(proc,2)
                if reply[0] not in b'BW':
                    break
            if reply!=bytes([69,expected]):
                raise SystemExit(f'wrong batch receipt: {reply}')
        finally:
            proc.kill()
    return [(int(s)-2,int(v,16),int(w,16)) for v,s,w in re.findall(
        rb'v=(..) .*cpl=3 .*SP=001b:000000000002([2-5])... .*\nRAX=([0-9a-f]{16})',trace.read_bytes())]


def tasks(events):
    return [(w>>12)&15 for s,v,w in events if s==1 and v==129 and w>>60==7 and (w>>24)&255==0xd2]


disk=install('flow')
x=6+secrets.randbelow(5)
value=x*(x+1)//2
count=sum(all(n%d for d in range(2,n)) for n in range(2,value+1))
cli('submit','sum',x)
check(cli('pipe','primes',1)=={'task':2},'append task sourced from an earlier worker')
cli('pipe','sum',2)
check(cli('show',2)['input'] is None,'unresolved input is not a placeholder operand')
events=batch('flow',3,3)
requests=[(w>>16&255,w&255) for s,v,w in events if s==1 and v==129 and w>>60==7 and w>>24&255==0xd2]
check(requests==[(1,x),(2,value),(1,count)],'guest trace shows actual outputs reused as operands')
check(cli('show',3)['result']==count*(count+1)//2,'three-stage result survives reboot')

disk=install('branches')
cli('submit','primes',10)
cli('pipe','sum',1,'--when','odd')
cli('pipe','sum',1,'--when','even')
cli('pipe','primes',2)
cli('submit','sum',9)
check(tasks(batch('branches',4,3))==[1,3,5],'false branch issues no request and independent work continues')
row=cli('show',2)
check(row['state']=='skipped' and row['attempts']==0 and row['result'] is None and row['when']=='odd',
      'false condition is terminal without a worker attempt')
check(cli('show',3)['result']==10 and cli('show',3)['input']==4,'true branch consumes the complete result')
check(cli('show',4)['state']=='queued','descendant of skipped task remains blocked')
cli('retry',2,error='invalid transition')
cli('cancel',4)
for name,role,n in [('zero','primes',1),('overflow','sum',23)]:
    disk=install(name)
    cli('submit',role,n)
    cli('pipe','primes',1)
    cli('submit','sum',1)
    check(tasks(batch(name,3,2))==[1,3],name+' not truncated or sent')
    check(cli('show',2)['state']=='rejected' and cli('show',2)['attempts']==0,name+' has durable rejection')
disk=install('resume')
cli('submit','sum',10)
cli('pipe','primes',1,'--when','odd')
cli('pipe','sum',2)
cli('run',1)
check(cli('show',1)['result']==55 and cli('show',2)['input'] is None,'saved result at a batch boundary')
check(tasks(batch('resume',2,2))==[2,3] and cli('show',3)['result']==136,'resume from disk without rerunning producer')

disk=install('denied','--allow','sum')
cli('submit','sum',5)
original=disk.read_bytes()
cli('pipe','primes',1,error='agent unavailable')
cli('pipe','sum',4,error='missing task')
check(disk.read_bytes()==original,'denied worker and missing source preserve disk')
disk=install('answer')
cli('submit','primes',10)
cli('pipe','sum',1,'--when','even')
cli('pipe','primes',2)
cli('submit','primes',8)
healthy=disk.read_bytes()
# Same route, generation, attempt and request tag; invalid output for SUM.
fault=bytearray(healthy)
data=(a.bundle/'sum-bad.elf').read_bytes()
padded=data.ljust(12288,b'\0')
for n in (80,176):
    fault[n*512:n*512+12288]=padded
for n in (22,23):
    start=n*512
    struct.pack_into('<II',fault,start+52,len(data),zlib.crc32(padded))
    struct.pack_into('<I',fault,start+508,zlib.crc32(fault[start:start+508]))
disk.write_bytes(fault)
events=batch('bad-answer',4,10)
check(tasks(events)==[1,2,4] and any(s==2 and v==129 and w&0xffffffff==0xd321ffff for s,v,w in events),
      'malformed tagged answer cannot unlock downstream task')
disk.write_bytes(disk.read_bytes()[:22*512]+healthy[22*512:])
row=cli('show',2)
check(row['state']=='interrupted' and row['result'] is None and row['input']==4 and row['when']=='even',
      'uncertain attempt retains its resolved input, not the rejected answer')
check(cli('run',4)==dict(completed=0,interrupted=0),'reboot does not replay the uncertain stage')
cli('retry',2)
check(tasks(batch('recover',2,2))==[2,3] and cli('show',3)['result']==4 and cli('show',2)['attempts']==2,
      'explicit recovery runs only remaining stages')
