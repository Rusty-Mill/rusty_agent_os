"""One private networkless LIV1 session per owner, new client per line."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

p=argparse.ArgumentParser()
p.add_argument('bundle',type=Path)
a=p.parse_args()


def check(ok,label):
    if not ok:
        raise SystemExit(label)
    print('PASS:',label)


def session(*lines):
    result=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve().parents[1]/'tools/scoped.py'),
        str(a.bundle)],input=b''.join(line+b'\n' for line in lines),capture_output=True,timeout=12)
    if result.returncode:
        raise SystemExit(result.stderr.decode())
    answers=[json.loads(line) for line in result.stdout.splitlines()]
    if len(answers)!=len(lines)+1:
        raise SystemExit('missing guest replies')
    return answers


resident,scope,ok,excess,last,empty=session(b'6',b'3',b'4',b'3',b'1')
check(resident=={'resident':21} and scope=={'error':'scope'},
      'resident chains sum 3 into sum 6 while external sum 6 is out of scope')
check(ok=={'sum':6} and last==ok and excess==empty=={'error':'budget'},
      'fresh external adapters share six units; refusals leave balance intact')
more=session(b'N)0',b'83 3',b'0',b'256',b'5',b'4',b'2',b'1')
check(more[1:5]==[{'error':'syntax'}]*4 and more[5]=={'error':'scope'} and
      more[6:]==[{'sum':10},{'sum':3},{'error':'budget'}],
      'owner commands and caller IDs cannot enter the delegated request stream')
# Drive the existing trusted owner interface independently of the delegate.
import re
import tempfile
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from file_guest import exchange,path

with tempfile.TemporaryDirectory() as tmp:
    manifest=Path(tmp)/'table'
    trace=Path(tmp)/'trace'
    manifest.write_bytes(b'LIV1'+bytes([41,8,0,0])+b'SUM1'+b''.join(
        bytes([i,8,mask,0])+bytes(4) for i,mask in ((83,1),(96,1),(97,0))))
    cmd=['qemu-system-x86_64','-machine','pc,accel=tcg','-m','128M','-smp','1',
         '-nodefaults','-no-user-config','-no-reboot','-display','none','-monitor','none',
         '-nic','none','-serial','stdio','-boot','order=d,strict=on','-d','int','-D',str(trace),
         '-drive',f'file={path(a.bundle/"directory.iso")},format=raw,media=cdrom,if=ide,readonly=on',
         '-fw_cfg','name=opt/raos/profile,string=Launch',
         '-fw_cfg',f'name=opt/raos/directory,file={path(manifest)}']
    for i,role in enumerate(('quota','resident','adapter','adapter')):
        cmd+=['-fw_cfg',f'name=opt/raos/app{i},file={path(a.bundle/(role+".elf"))}']
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
        def control(op,identity,value):
            proc.stdin.write(bytes([ord(op),identity,value]))
            return exchange(proc,2)

        def invoke(identity,operand):
            status,generation=control('N',identity,operand)
            if status!=72:
                raise SystemExit('not admitted')
            for _ in range(100):
                status,value=control('S',identity,generation)
                if status==69:
                    return value
                if status not in b'BW':
                    raise SystemExit('client stopped')
                time.sleep(.01)
            raise SystemExit('no result')

        try:
            banner=b'raos: rust64 memory ok\nLIV1 '+bytes([41,83,96,97])
            if exchange(proc,len(banner))!=banner or control('N',41,0)!=b'H\1':
                raise SystemExit('boot failed')
            check(invoke(97,3)==243,'no kernel grant prevents discovery before provider policy')
            check(invoke(83,3)==21 and invoke(83,1)==241 and invoke(96,4)==10,
                  'resident restart cannot reset quota or consume external allowance')
            check(control('R',41,1)==b'R\0' and control('N',41,0)==b'D\0' and invoke(96,1)==243,
                  'provider revocation stops later calls and forbids relaunch')
        finally:
            proc.kill()
    events=re.findall(rb'v=81 .*cpl=3 .*SP=001b:000000000002([2-5])... .*\nRAX=([0-9a-f]{16})',trace.read_bytes())
    replies=[((w>>40)&255,w&0xffffffff) for slot,word in events if slot==b'2'
             for w in [int(word,16)] if w>>60==9]
    check(replies==[(83,6),(83,21),(83,241),(96,10)],
          'one protected SUM1 provider replies to both distinct stamped caller identities')
