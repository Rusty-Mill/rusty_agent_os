"""Installed applications on a new disposable virtual disk, no host app injection."""
import argparse
from pathlib import Path
import secrets
import subprocess
import sys
import struct
import zlib
from worker import expect, probe

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('bundle',type=Path)
p.add_argument('output',type=Path)
a=p.parse_args()
a.output.mkdir()
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'tools'))
disk=a.output/'system.raw'
install=[sys.executable,'-B',str(root/'tools/install-runtime.py'),'--bundle',str(a.bundle),str(disk)]
subprocess.run(install,check=True)
from runtime import command


def boot(name,steps=(),valid=True,extra=()):
    trace=a.output/(name+'.trace')
    cmd=command(a.bundle/'runtime.iso',disk)
    if any('opt/raos/app' in s or 'opt/raos/directory' in s or '.elf' in s for s in cmd):
        raise SystemExit('host application injection')
    cmd+=['-d','int','-D',str(trace),'-fw_cfg','name=opt/raos/profile,string=Launch',*extra]
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
        try:
            expect(proc,b'raos: rust64 memory ok\n'+(b'RUN1 '+bytes([41,83,96,97]) if valid else b'K0 ERROR invalid-installation\nK0 READY Recovery\n'))
            for send,reply in steps:
                if send is None:
                    import time
                    time.sleep(reply)
                else:
                    proc.stdin.write(send)
                    expect(proc,reply)
        finally:
            proc.kill()
    print('PASS:',name)
    return trace.read_bytes()


pause=(None,0.12)
x=secrets.randbelow(200)+1
boot('disk-discovery')
boot('two-independent-images',[(bytes([78,96,x,78,97,x]),b'H\1H\2'),pause,
                              (b'S`\1Sa\2',bytes([69,x^90,69,(x+55)&255]))])

original=disk.read_bytes()
start=(b'N)\0',b'H\1')

def journal(name,seed,expected):
    return boot(name,[start,(bytes([78,83,seed]),b'H\2'),pause,(b'SS\2',bytes([69,expected]))])


journal('workspace-write',x,0)
journal('workspace-reopened',0,x)
y=x+1
journal('workspace-replaced',y,x)
journal('workspace-read-again',0,y)
if disk.read_bytes()[22*512:]!=original[22*512:]:
    raise SystemExit('application write crossed into catalog or image sectors')
print('PASS: installed program area unchanged')

import re


def traps(trace,slot):
    return [int(w,16) for w in re.findall(rb'v=81 .*cpl=3 .*SP=001b:000000000002%d... .*\nRAX=([0-9a-f]{16})' % (slot+2),trace)]


persisted=disk.read_bytes()
log=boot('restart-and-stale-stop',[start,(b'C)\1N)\0C)\1',b'C\0H\2D\0'),
                  (b'NS\0',b'H\3'),pause,(b'SS\3',bytes([69,y]))])
if not all(any(w>>60==op for w in traps(log,0)) for op in [10,9,12,15]) or not any(
        w>>60==7 and w&0xffffffff==7 for w in traps(log,1)):
    raise SystemExit('missing native service or journal activity')
print('PASS: provider sector read and client request in CPL3 traces')
boot('revoke-and-block-relaunch',[start,(b'R)\1N)\0',b'R\0D\0')])
log=boot('runtime-timeout',[(b'N`\xfd',b'H\1'),(None,0.30),(b'A`\0T`\0',b'T\1T\1')])
if len(re.findall(rb'v=20 .*i=0 cpl=3 .*SP=001b:0000000000024...',log))!=8:
    raise SystemExit('incorrect charged tick count')
if subprocess.run(install,capture_output=True).returncode==0 or persisted!=disk.read_bytes():
    raise SystemExit('existing installation was changed')
print('PASS: installer refuses existing volume')


def damage(offset):
    raw=bytearray(persisted)
    for i in offset:
        raw[i]^=1
    disk.write_bytes(raw)
    return raw


for i in range(4):
    raw=damage([(32+24*i)*512+4096])
    journal('mirror-slot-'+str(i),0,y)
    if raw!=disk.read_bytes():
        raise SystemExit('fallback rewrote disk')
raw=damage([22*512])
journal('mirror-catalog',0,y)
for title,positions in [('bad-catalog',[22*512,23*512]),
                        ('bad-service',[32*512,128*512]),
                        ('bad-journal',[56*512,152*512]),
                        ('bad-unlaunched-app',[104*512,200*512])]:
    raw=damage(positions)
    log=boot(title,[(bytes(4)+b'\nK0 STATUS 0123456789abcdef\n',
                     b'K0 STATUS 0123456789abcdef Recovery executions=0\n')],False)
    if raw!=disk.read_bytes() or any(traps(log,i) for i in range(4)):
        raise SystemExit('refused installation executed a job or wrote disk')


def fix_header(raw,lba):
    at=512*lba
    struct.pack_into('<I',raw,at+508,zlib.crc32(raw[at:at+508]))


for title,offset,value in [('forged-area',15,4),('forged-mask',22,1),('invalid-budget',13,9),('wrong-service',8,88)]:
    raw=bytearray(persisted)
    for lba in (22,23):
        raw[512*lba+offset]=value
        fix_header(raw,lba)
    disk.write_bytes(raw)
    boot(title,valid=False)
raw=bytearray(persisted)
raw[23*512+14]=0
fix_header(raw,23)
disk.write_bytes(raw)
boot('conflicting-catalogs',valid=False)
for bank in (56,152):
    at=bank*512
    raw[at+24]^=1
raw[23*512:24*512]=raw[22*512:23*512]
for lba in (22,23):
    struct.pack_into('<I',raw,lba*512+48,zlib.crc32(raw[at:at+12288]))
    fix_header(raw,lba)
disk.write_bytes(raw)
boot('malformed-elf-with-valid-crc',valid=False)
probe(command(a.bundle/'runtime.iso',disk),'INVALID',a.output/'recovery.trace')
if disk.read_bytes()!=raw:
    raise SystemExit('Recovery wrote to installation')
print('PASS: Recovery remains status-only with damaged installation')
# Explicit owner choices, each installed on a new disk.
disk=a.output/'no-access.raw'
subprocess.run(install[:-1]+['--no-workspace',str(disk)],check=True)
raw=disk.read_bytes()
log=journal('no-file-permission',x,254)
if raw!=disk.read_bytes() or any(w>>60==7 for w in traps(log,1)):
    raise SystemExit('unauthorized journal reached provider')
disk=a.output/'custom.raw'
subprocess.run(install[:-1]+['--journal',str(a.bundle/'app.elf'),str(disk)],check=True)
journal('owner-selected-replacement',x,x^90)
# Neither malformed nor missing supplied boot files can override disk selection.
empty=a.output/'empty'
empty.write_bytes(b'bad')
boot('ignore-host-images',[(bytes([78,83,x]),b'H\1'),pause,(b'SS\1',bytes([69,x^90]))],
     extra=['-fw_cfg',f'name=opt/raos/app1,file={empty}','-fw_cfg',f'name=opt/raos/directory,file={empty}'])

def console(*actions):
    import json
    result=subprocess.run([sys.executable,'-B',str(root/'tools/runtime.py'),'--iso',str(a.bundle/'runtime.iso'),
                           '--disk',str(disk),*actions],capture_output=True,check=True,text=True,timeout=12)
    return [json.loads(line) for line in result.stdout.splitlines()]


disk=a.output/'system.raw'
disk.write_bytes(persisted)
info=console('list')[0]
if info!=[{'id':i,'ticks':8,'workspace':i==83,'provider':i==41} for i in [41,83,96,97]]:
    raise SystemExit('missing guest manifest permissions')
print('PASS: guest-reported discovery and effective permission declarations')
state=console('start 41','restart 41','run 83 0','stop 41','run 96 19')
if ([r['generation'] for r in state]!=[1,2,3,2,4] or state[2]['result']!=y or
        state[3]['state']!='C' or state[4]['result']!=19^90):
    raise SystemExit('incorrect console lifecycle')
print('PASS: packaged runtime console controls')
disk=a.output/'no-access.raw'
if console('list')[0][1]['workspace']:
    raise SystemExit('denied permission advertised')
print('PASS: discovery reflects denied workspace on second installation')

# An interrupted or invalid offline install must never overwrite an existing image.
bad=a.output/'invalid.elf'
bad.write_bytes(bytes(1024))
target=a.output/'rejected.raw'
if subprocess.run(install[:-1]+['--journal',str(bad),str(target)],capture_output=True).returncode==0 or target.exists():
    raise SystemExit('invalid install created a disk')
print('PASS: offline installer rejects non-ELF before creating a volume')
# Verify the installed limit rather than assuming a fixed eight ticks.
disk=a.output/'short.raw'
short=bytearray(original)
for lba in (22,23):
    short[lba*512+21]=2
    fix_header(short,lba)
with disk.open('xb') as f:
    f.write(short)
trace=boot('installed-two-tick-limit',[(b'N`\xfd',b'H\1'),pause,(b'A`\0',b'T\1')])
if len(re.findall(rb'v=20 .*i=0 cpl=3 .*SP=001b:0000000000024...',trace))!=2 or console('list')[0][2]['ticks']!=2:
    raise SystemExit('installed budget ignored')
print('PASS: manifest budget reflected in discovery and IRQ trace')
