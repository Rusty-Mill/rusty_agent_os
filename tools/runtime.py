"""Owner console for the disposable disk-backed M1 runtime."""
from pathlib import Path
import argparse
import fcntl
import os
from contextlib import contextmanager
import subprocess
import time
from file_guest import path,exchange


def command(iso,disk):
    if disk.is_symlink() or not disk.is_file() or disk.stat().st_size!=224*512:
        raise SystemExit('expected a disposable runtime disk')
    return ['qemu-system-x86_64','-machine','pc,accel=tcg','-m','128M','-smp','1',
            '-nodefaults','-no-user-config','-no-reboot','-display','none','-monitor','none',
            '-nic','none','-serial','stdio','-boot','order=d,strict=on',
            '-drive',f'file={path(disk)},format=raw,if=ide,index=0,cache=writethrough',
            '-drive',f'file={path(iso)},format=raw,media=cdrom,if=ide,index=2,readonly=on']

@contextmanager
def hold_volume(disk):
    # Coordinate with offline package publication, including a rename that
    # finished between open and lock. QEMU retains its own block locks.
    with disk.open('rb') as source:
        try:
            fcntl.flock(source,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('disk busy')
        if not os.path.samestat(os.fstat(source.fileno()),disk.lstat()):
            raise SystemExit('disk changed')
        yield


def main():
    import json
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--iso',type=Path,default=Path('runtime.iso'))
    p.add_argument('--disk',type=Path,required=True)
    p.add_argument('commands',nargs='*',help='quoted commands, one VM per invocation')
    a=p.parse_args()
    cmd=command(a.iso,a.disk)+['-fw_cfg','name=opt/raos/profile,string=Launch']
    with hold_volume(a.disk), subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
        try:
            prefix=b'raos: rust64 memory ok\nRUN1 '
            if exchange(proc,len(prefix))!=prefix:
                raise SystemExit('runtime refused installation')
            ids=exchange(proc,4)

            def ask(op,app,arg=0):
                proc.stdin.write(bytes([ord(op),app,arg]))
                letter,value=exchange(proc,2)
                return chr(letter),value

            def describe(app):
                op,bits=ask('M',app)
                if op!='M':
                    raise SystemExit('discovery denied')
                if bits==64:
                    return None
                return dict(id=app,ticks=bits&15,workspace=bool(bits&16),provider=bool(bits&128))

            def execute(line):
                words=line.split()
                if words==['list']:
                    return [entry for i in ids if (entry:=describe(i)) is not None]
                if len(words) not in (2,3) or not all(w.isdecimal() for w in words[1:]):
                    raise SystemExit('expected list, or ACTION ID [SEED]')
                verb=words[0]
                app=int(words[1])
                seed=int(words[2]) if len(words)==3 else 0
                if verb=='version' and app==83 and len(words)==2:
                    parts=[ask('P',83,i) for i in range(4)]
                    if any(code!='P' for code,_ in parts):
                        raise SystemExit('not installed')
                    return dict(id=83,version=int.from_bytes(bytes(n for _,n in parts),'little'))
                if app not in ids or seed>255 or verb not in ('start','stop','status','restart','run','revoke'):
                    raise SystemExit('invalid action, ID or seed')
                state,gen=ask('A',app)
                if verb in ('stop','revoke') or (verb=='restart' and state in 'BW'):
                    op='R' if verb=='revoke' else 'C'
                    state,_=ask(op,app,gen)
                    if state!=op:
                        raise SystemExit('control denied')
                if verb in ('start','restart','run'):
                    state,gen=ask('N',app,seed)
                    if state!='H':
                        raise SystemExit('launch denied')
                    if verb=='run':
                        for _ in range(100):
                            state,value=ask('S',app,gen)
                            if state not in 'BW':
                                break
                            time.sleep(0.01)
                        if state!='E':
                            raise SystemExit(f'no normal exit: {state}')
                        return dict(id=app,generation=gen,state=state,result=value)
                return dict(id=app,generation=gen,state=state)

            for line in a.commands or ['list']:
                print(json.dumps(execute(line)),flush=True)
        finally:
            proc.kill()


if __name__=='__main__':
    main()
