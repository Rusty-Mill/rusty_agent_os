"""Owner-only, networkless QEMU transports for the native M4 fixtures."""
from contextlib import contextmanager
from pathlib import Path
import socket
import subprocess
import sys
import time

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
from file_guest import exchange,path
from runtime import command,hold_volume


@contextmanager
def machine(bundle,out,role,*,service=b'FED1',client='peer'):
    manifest=out/(role+'.directory')
    trace=out/(role+'.trace')
    manifest.write_bytes(b'LIV1'+bytes([41,8,0,0])+service+b''.join(
        bytes([i,8,mask,0])+bytes(4) for i,mask in ((83,1),(96,1),(97,1))))
    cmd=['qemu-system-x86_64','-machine','pc,accel=tcg','-m','128M','-smp','1',
         '-nodefaults','-no-user-config','-no-reboot','-display','none','-monitor','none',
         '-nic','none','-serial','stdio','-boot','order=d,strict=on','-d','int','-D',str(trace),
         '-drive',f'file={path(bundle/"directory.iso")},format=raw,media=cdrom,if=ide,readonly=on',
         '-fw_cfg','name=opt/raos/profile,string=Launch',
         '-fw_cfg',f'name=opt/raos/directory,file={path(manifest)}']
    for i,role in enumerate((role,client,client,client)):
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


def boot(bundle,disk,op,value,damaged=False,fault=False):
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
