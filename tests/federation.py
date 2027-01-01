"""Two isolated LIV1 machines; only the owner relay moves guest frames."""
from contextlib import contextmanager
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from file_guest import exchange,path

bundle=Path(sys.argv[1])
out=Path(sys.argv[2])
out.mkdir()


def check(ok,label):
    if not ok:
        raise SystemExit(label)
    print('PASS:',label)


@contextmanager
def machine(role):
    manifest=out/(role+'.directory')
    trace=out/(role+'.trace')
    manifest.write_bytes(b'LIV1'+bytes([41,8,0,0])+b'FED1'+b''.join(
        bytes([i,8,mask,0])+bytes(4) for i,mask in ((83,1),(96,1),(97,1))))
    cmd=['qemu-system-x86_64','-machine','pc,accel=tcg','-m','128M','-smp','1',
         '-nodefaults','-no-user-config','-no-reboot','-display','none','-monitor','none',
         '-nic','none','-serial','stdio','-boot','order=d,strict=on','-d','int','-D',str(trace),
         '-drive',f'file={path(bundle/"directory.iso")},format=raw,media=cdrom,if=ide,readonly=on',
         '-fw_cfg','name=opt/raos/profile,string=Launch',
         '-fw_cfg',f'name=opt/raos/directory,file={path(manifest)}']
    for i,role in enumerate((role,'peer','peer','peer')):
        cmd+=['-fw_cfg',f'name=opt/raos/app{i},file={path(bundle/(role+".elf"))}']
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
            yield invoke
        finally:
            proc.kill()


@contextmanager
def link():
    left,right=socket.socketpair()
    with left,right:
        left.settimeout(1)
        right.settimeout(1)
        def relay(value,reverse=False):
            tx,rx=(right,left) if reverse else (left,right)
            tx.sendall(bytes([value]))
            return rx.recv(1)[0]
        yield relay


with machine('issuer') as origin, machine('executor') as target:
    n=2+secrets.randbelow(3)
    job=16+n
    receipt=0x90+n*(n+1)//2
    with link() as send:
        frame=origin(83,job)
        check(frame==job and target(97,frame)==242 and target(83,0x25)==240,
              'same peer has a bounded route; unknown principal and excessive operand refused')
        check(target(83,0x61)==242 and target(96,0)==0,
              'peer cannot advance provider clock and refusals do not consume effects')
        answer=target(83,send(frame))
        check(answer==receipt and target(96,0)==1,'destination charges one execution before reply loss')
        check(target(83,send(0x24))==245 and target(96,2)==4-n,
              'over-budget delegation refused without consuming units')
    # The reply was never forwarded. No inter-guest channel exists here.
    check(origin(83,receipt^1)==243 and origin(83,job)==job,
          'issuer rejects an inconsistent receipt and retains pending identity')
    check(target(96,1)==1 and target(96,1)==0 and target(96,1)==0,
          'local lease expires during disconnect and cannot wrap')
    with link() as send:
        check(target(83,send(0x21))==241 and target(83,send(0x11))==244,
              'new work after expiry and conflicting reuse of an ID are refused')
        recovered=target(83,send(origin(83,job)))
        check(recovered==receipt and origin(83,send(recovered,True))==receipt and
              origin(83,job)==receipt and target(96,0)==1 and target(96,2)==4-n,
              'reconnect reconciles the saved result without repeating the effect')

for role in ('issuer','executor'):
    events=re.findall(rb'v=81 .*cpl=3 .*SP=001b:0000000000022... .*\nRAX=([0-9a-f]{16})',
                      (out/(role+'.trace')).read_bytes())
    if not any((int(w,16)>>40)&255==83 and int(w,16)>>60==9 and int(w,16)&255==receipt for w in events):
        raise SystemExit('missing guest receipt: '+role)
check(bool(events),'both protected providers address the matching receipt to identity 83')
