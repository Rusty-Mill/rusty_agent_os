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


disk=install('priority')
for role,n in [('sum',10),('primes',20),('sum',12),('primes',30)]:
    cli('submit',role,n)
cli('after',3,2)
cli('priority',3,'high')
cli('priority',2,'high')
cli('pause',2)
check(cli('show',2)['paused'] and cli('show',3)['after']==2,'workflow settings survive fresh boots')
check(cli('run',1)=={'completed':1,'interrupted':0},'one-step budget')
check(cli('show',1)['result']==55 and cli('show',4)['state']=='queued','paused parent blocks higher priority child; FIFO for equals')
cli('resume',2)
check(cli('run',2)=={'completed':2,'interrupted':0},'single launch drives two dependent steps')
check([cli('show',n)['order'] for n in (1,2,3,4)]==[1,2,3,None],'ready high priority tasks precede independent normal work')
check(cli('show',3)['result']==78 and cli('show',2)['result']==8,'results retained across reboot')
check(cli('run',4)=={'completed':1,'interrupted':0} and cli('show',4)['order']==4,'drain stops at end of eligible work')
settled=disk.read_bytes()
cli('pause',1,error='invalid transition')
cli('after',1,2,error='earlier')
cli('after',2,2,error='earlier')
check(cli('run',4)=={'completed':0,'interrupted':0} and disk.read_bytes()==settled,'no mutation on empty run or invalid controls')

# Exercise all four decisions in a single dispatcher process. Do not use
# the CLI to advance between steps; inspect actual guest IPC and commits.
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


disk=install('chain')
for i in range(1,9):
    cli('submit','sum' if i%2 else 'primes',i+1)
for i in [2,3,4,8]:
    cli('after',i,i-1)
cli('priority',4,'high')
events=batch('chain',4,4)
check(tasks(events)==[1,2,3,4] and sum(s==1 and v==129 and w>>8==7 for s,v,w in events)==1,
      'four-step dependency chain under one guest dispatcher launch')
check(sum(s==0 and v==129 and w==14<<60 for s,v,w in events)==8,'four claims and completions committed separately')
check(cli('show',4)['order']==4 and cli('show',5)['attempts']==0,'strict batch budget survives reboot')
cli('priority',8,'high')
cli('priority',7,'high')
cli('after',8,5,error='invalid transition')
check(tasks(batch('remaining',4,4))==[7,8,5,6],'highest dependency ID and stable equal-priority ordering')
check(cli('show',6)['order']==8,'eighth completion retained')

disk=install('blocked')
for n in [5,8,9]:
    cli('submit','sum',n)
cli('after',2,1)
cli('priority',2,'high')
cli('cancel',1)
check(cli('next')=={'task':3} and cli('show',2)['attempts']==0,'cancelled prerequisite never unlocks a child')
cli('cancel',2)
check(cli('show',2)['history']==['queued','cancelled'],'blocked child cancellable')

disk=install('fault')
for role in ['sum','primes','sum','primes']:
    cli('submit',role,12)
cli('after',2,1)
healthy=disk.read_bytes()
fault=bytearray(healthy)
data=(a.bundle/'sum-fault.elf').read_bytes()
padded=data.ljust(12288,b'\0')
for n in (80,176):
    fault[n*512:n*512+12288]=padded
for n in (22,23):
    start=n*512
    struct.pack_into('<II',fault,start+52,len(data),zlib.crc32(padded))
    struct.pack_into('<I',fault,start+508,zlib.crc32(fault[start:start+508]))
disk.write_bytes(fault)
events=batch('fault',4,9)
check(tasks(events)==[1,4] and any(s==2 and v==6 for s,v,w in events),
      'worker fault leaves unrelated worker runnable in the same guest')

disk.write_bytes(disk.read_bytes()[:22*512]+healthy[22*512:])
check([cli('show',n)['state'] for n in range(1,5)]==['interrupted','queued','queued','done'],
      'unresolved claim, dependent and skipped tasks persist independently')
check(cli('run',4)==dict(completed=1,interrupted=0) and cli('show',2)['attempts']==0,
      'healthy reboot does not replay an uncertain attempt or unblock its child')
cli('retry',1)
check(cli('run',2)==dict(completed=2,interrupted=0) and cli('show',1)['attempts']==2
      and cli('show',2)['order']==4,'explicit retry unblocks dependent work after verified completion')

disk=install('controls')
cli('submit','primes',19)
cli('priority',1,'high')
cli('pause',1)
paused=disk.read_bytes()
cli('pause',1)
cli('priority',1,'high')
cli('next',error='nothing queued')
check(cli('show',1)['priority']=='high' and disk.read_bytes()==paused,'repeated controls preserve paused state and priority')
cli('priority',1,'normal')
cli('resume',1)
cli('resume',1)
check(cli('show',1)['priority']=='normal' and cli('run',1)['completed']==1,'normal priority and idempotent resume')
