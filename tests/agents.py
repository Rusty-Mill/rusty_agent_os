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
        if not result.returncode or error not in result.stderr or result.stdout or 'Traceback' in result.stderr:
            raise SystemExit(f'expected {error}: {result}')
        return
    if result.returncode:
        raise SystemExit(result.stderr)
    return json.loads(result.stdout)


disk=install('tasks')
check(cli('agents')==['sum','primes'],'two live agents identify their registered capabilities')
x=15+secrets.randbelow(47)
check(cli('submit','sum',x)=={'task':1},'native enqueue')
check(cli('show',1)==dict(task=1,agent='sum',input=x,state='queued',attempts=0,result=None,history=['queued'],priority='normal',paused=False,after=None,order=None),
      'definition stored across VM restart')

y=20+secrets.randbelow(44)
check(cli('submit','primes',y)=={'task':2},'second worker queued')
cli('submit','sum',9)
cli('cancel',3)
check(cli('show',3)['history']==['queued','cancelled'],'cancel before assignment')
check(cli('next')=={'task':1},'oldest pending task dispatched first')
first=cli('show',1)
check(first['result']==x*(x+1)//2 and first['attempts']==1 and first['history']==['queued','running','done'],
      'native sum and history survive reboot')
check(cli('next')=={'task':2},'next eligible task')
expected=sum(all(n%d for d in range(2,n)) for n in range(2,y+1))
check(cli('show',2)['result']==expected,'prime count verified independently')
settled=disk.read_bytes()
cli('next',error='nothing queued')
cli('retry',1,error='invalid transition')
cli('cancel',2,error='invalid transition')
cli('retry',3,error='invalid transition')
cli('show',4,error='missing task')
check(disk.read_bytes()==settled,'no replay of completed or cancelled work')
for n in range(4,9):
    check(cli('submit','sum',n)=={'task':n},f'stable task ID {n}')
full=disk.read_bytes()
cli('submit','primes',7,error='queue full')
check(disk.read_bytes()==full,'queue capacity never overwrites earlier history')
disk=install('restricted','--allow','sum')
check(cli('agents')==['sum'],'registration filtered by installed permission')
before=disk.read_bytes()
cli('submit','primes',8,error='agent unavailable')
check(disk.read_bytes()==before,'denied task cannot allocate queue state')
cli('submit','sum',63)
cli('next')
check(cli('show',1)['result']==2016,'authorized worker still runs')

# The test-only dispatcher traps immediately after receiving a valid answer.
# Replace only that mirrored executable in a private test fixture.
import re
import struct
import zlib
import time
sys.path.insert(0,str(tools))
from runtime import command
from file_guest import exchange


def substitute(image,data):
    raw=bytearray(image)
    padded=data.ljust(12288,b'\0')
    for sector in (56,152):
        raw[sector*512:sector*512+12288]=padded
    for sector in (22,23):
        at=512*sector
        struct.pack_into('<II',raw,at+44,len(data),zlib.crc32(padded))
        struct.pack_into('<I',raw,at+508,zlib.crc32(raw[at:at+508]))
    return raw


# Exercise a full-width result byte independently of the built-in arithmetic.
disk=install('reads')
for n in (10,11,12):
    cli('submit','sum',n)
cli('run',3)
raw=bytearray(disk.read_bytes())
latest=max((1,3),key=lambda n:struct.unpack_from('<I',raw,n*512+8)[0])
data=(5+(raw[latest*512+32]&15))*512
raw[data+8+3]=244
for sector in (latest,latest+1):
    pos=sector*512
    struct.pack_into('<I',raw,pos+36,zlib.crc32(raw[data:data+512]))
    struct.pack_into('<I',raw,pos+508,zlib.crc32(raw[pos:pos+508]))
disk.write_bytes(raw)
check(cli('show',2)['result']==244,'result byte 244 is data')
failed=substitute(raw,(a.bundle/'dispatch-cut.elf').read_bytes())
disk.write_bytes(failed)
for task in (2,3,1):
    cli('show',task,error='workspace failure')
    check(disk.read_bytes()==failed,f'task {task} read failure gives no partial record or write')


def interrupt(label):
    original=disk.read_bytes()
    disk.write_bytes(substitute(original,(a.bundle/'dispatch-cut.elf').read_bytes()))
    log=a.output/(label+'.trace')
    cmd=command(a.bundle/'agents.iso',disk)+['-fw_cfg','name=opt/raos/profile,string=Launch','-d','int','-D',str(log)]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
        try:
            expected=b'raos: rust64 memory ok\nAGT1 '+bytes([41,83,96,97])
            if exchange(proc,len(expected))!=expected:
                raise SystemExit('test boot failed')
            proc.stdin.write(b'N)\0N`\0Na\0NS\x80')
            if exchange(proc,8)!=b'H\1H\2H\3H\4':
                raise SystemExit('test launch failed')
            time.sleep(.15)
            proc.stdin.write(b'AS\0')
            if exchange(proc,2)!=b'F\4':
                raise SystemExit('missing post-answer dispatcher fault')
        finally:
            proc.kill()
    disk.write_bytes(disk.read_bytes()[:22*512]+original[22*512:])
    return [(int(s)-2,int(v,16),int(w,16)) for v,s,w in re.findall(
        rb'v=(..) .*cpl=3 .*SP=001b:000000000002([2-5])... .*\nRAX=([0-9a-f]{16})',log.read_bytes())]


disk=install('interrupted')
cli('submit','sum',13)
events=interrupt('answer')
commit=events.index((0,129,14<<60))
request=next(i for i,(s,v,w) in enumerate(events) if s==1 and v==129 and w>>60==7 and w&0xffffffff==0xd201110d)
reply=next(i for i,(s,v,w) in enumerate(events) if s==2 and v==129 and w>>60==9 and w&0xffffffff==0xd311005b)
fault=next(i for i,(s,v,w) in enumerate(events) if s==1 and v==6)
check(commit<request<reply<fault and not any(s==0 and w==14<<60 for s,v,w in events[request:]),
      'durable claim precedes worker request, answer precedes fault, no completion commit')
interrupted=disk.read_bytes()
cli('next',error='nothing queued')
check(cli('show',1)==dict(task=1,agent='sum',input=13,state='interrupted',attempts=1,result=None,
                          history=['queued','running'],priority='normal',paused=False,after=None,order=None) and disk.read_bytes()==interrupted,
      'no automatic retry or uncommitted result after reboot')
cli('replay',1,error='invalid transition')
check(disk.read_bytes()==interrupted,'replay does not reissue an uncertain execution')
cli('retry',1)
cli('next')
row=cli('show',1)
check(row['result']==91 and row['history']==['queued','running','queued','running','done']
      and row['attempts']==2,'explicit retry completes once and retains both attempts')
settled_retry=disk.read_bytes()
check(cli('replay',1)==dict(mode='recorded',execution=row) and disk.read_bytes()==settled_retry,
      'verified replay preserves both attempts after explicit recovery')
cli('submit','primes',40)
interrupt('cancel')
cli('cancel',2)
check(cli('show',2)['state']=='cancelled','abandon interrupted task without re-execution')
cli('submit','sum',19)
for i in range(3):
    interrupt('limit'+str(i))
    if i<2:
        cli('retry',3)
cli('retry',3,error='invalid transition')
check(cli('show',3)['attempts']==3,'retry bound persists across guest restarts')

# If the persisted claim is damaged, never silently fall back to queued.
# At this checkpoint the latest directory maps the running record, and the
# other valid directory still describes the earlier queued task.
broken=bytearray(interrupted)
newest=max((1,3),key=lambda n:struct.unpack_from('<I',broken,n*512+8)[0])
physical=struct.unpack_from('<I',broken,newest*512+32)[0]&15
broken[(5+physical)*512+1]^=1
disk.write_bytes(broken)
cli('next',error='agent runtime refused installation')
check(disk.read_bytes()==broken,'damaged claim cannot roll back to runnable work')

# Both checkpoints are valid but a forged worker binding should be refused.
bad=bytearray(interrupted)
for lba in (22,23):
    pos=lba*512
    bad[pos+22]=1
    struct.pack_into('<I',bad,pos+508,zlib.crc32(bad[pos:pos+508]))
disk.write_bytes(bad)
cli('agents',error='agent runtime refused installation')
check(disk.read_bytes()==bad,'unauthorized worker storage access rejected at boot')
disk=install('disabled','--allow','none')
check(cli('agents')==[],'no implicit registration with zero grants')
cli('submit','sum',10,error='agent unavailable')
cli('submit','primes',10,error='agent unavailable')
disk=install('minimum')
cli('submit','primes',1)
cli('next')
check(cli('show',1)['result']==0,'legitimate zero result is distinct from missing output')
