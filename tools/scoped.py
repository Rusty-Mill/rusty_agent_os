"""Owner starts one scoped session. Delegate only its stdin/stdout, never UART."""
import argparse
import json
import signal
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from file_guest import exchange, path


def expired(signum, frame):
    raise SystemExit('session expired')


def session(bundle, stream, emit, seconds):
    with tempfile.TemporaryDirectory() as directory:
        manifest=Path(directory)/'scope.directory'
        manifest.write_bytes(b'LIV1'+bytes([41,8,0,0])+b'SUM1'+b''.join(
            bytes([i,8,1,0])+bytes(4) for i in (83,96,97)))
        cmd=['qemu-system-x86_64','-machine','pc,accel=tcg','-m','128M','-smp','1',
             '-nodefaults','-no-user-config','-no-reboot','-display','none','-monitor','none',
             '-nic','none','-serial','stdio','-boot','order=d,strict=on',
             '-drive',f'file={path(bundle/"directory.iso")},format=raw,media=cdrom,if=ide,readonly=on',
             '-fw_cfg','name=opt/raos/profile,string=Launch',
             '-fw_cfg',f'name=opt/raos/directory,file={path(manifest)}']
        for i,role in enumerate(('quota','resident','adapter','adapter')):
            cmd+=['-fw_cfg',f'name=opt/raos/app{i},file={path(bundle/(role+".elf"))}']
        with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
            try:
                signal.alarm(seconds)
                banner=b'raos: rust64 memory ok\nLIV1 '+bytes([41,83,96,97])
                if exchange(proc,len(banner))!=banner:
                    raise SystemExit('directory refused')

                def client(identity,value):
                    proc.stdin.write(bytes([78,identity,value]))
                    status,handle=exchange(proc,2)
                    if status!=72 or not handle:
                        raise SystemExit('admission refused')
                    if identity==41:
                        return
                    for _ in range(100):
                        proc.stdin.write(bytes([83,identity,handle]))
                        status,result=exchange(proc,2)
                        if status==69:
                            return result
                        if status not in b'BW':
                            raise SystemExit('client failed')
                        time.sleep(.01)
                    raise SystemExit('outcome unknown')

                client(41,0)
                if client(97,3)!=242:
                    raise SystemExit('unrecognized caller not refused')
                result=client(83,3)
                if result!=21:
                    raise SystemExit('resident failed')
                emit({'resident':result})
                for _ in range(32):
                    line=stream.readline(5)
                    if not line:
                        return
                    if not line.endswith(b'\n'):
                        raise SystemExit('invalid frame')
                    raw=line[:-1]
                    if not raw.isdigit() or raw.startswith(b'0') or int(raw)>255:
                        emit({'error':'syntax'})
                        continue
                    answer=client(96,int(raw))
                    if answer in (240,241):
                        emit({'error':'scope' if answer==240 else 'budget'})
                    elif int(raw)<=4 and answer==int(raw)*(int(raw)+1)//2:
                        emit({'sum':answer})
                    else:
                        raise SystemExit('unexpected tool result')
            finally:
                try:
                    signal.pthread_sigmask(signal.SIG_BLOCK,{signal.SIGALRM})
                    signal.alarm(0)
                finally:
                    proc.kill()


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle',type=Path)
    parser.add_argument('--seconds',type=int,default=60)
    args=parser.parse_args()
    if not 1<=args.seconds<=300:
        parser.error('expected 1 to 300 seconds')
    signal.signal(signal.SIGALRM,expired)
    signal.pthread_sigmask(signal.SIG_UNBLOCK,{signal.SIGALRM})
    session(args.bundle,sys.stdin.buffer,lambda row:print(json.dumps(row),flush=True),args.seconds)
