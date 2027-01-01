"""Exercise the external pipe, including a live but stalled writer."""
from pathlib import Path
import json
import subprocess
import sys

cmd=[sys.executable,'-B',str(Path(__file__).resolve().parents[1]/'tools/scoped.py'),sys.argv[1]]


def check(ok,label):
    if not ok:
        raise SystemExit(label)
    print('PASS:',label)


from contextlib import contextmanager
import os
import select
import signal
import time


@contextmanager
def bridge(*args):
    with subprocess.Popen(cmd+list(args),stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,start_new_session=True,bufsize=0) as proc:
        gone=False
        try:
            yield proc
            if proc.poll() is None:
                raise SystemExit('bridge did not exit')
            try:
                os.killpg(proc.pid,0)
            except ProcessLookupError:
                gone=True
                return
            raise SystemExit('guest survived bridge exit')
        finally:
            try:
                if not gone:
                    os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError:
                pass


def invoke(data,*args):
    with bridge(*args) as proc:
        out,err=proc.communicate(data,timeout=10)
        return subprocess.CompletedProcess(proc.args,proc.returncode,out,err)


def stalled(frame):
    start=time.monotonic()
    deadline=start+8
    # The owner may inherit a blocked signal. Expiry must still work.
    previous=signal.pthread_sigmask(signal.SIG_BLOCK,{signal.SIGALRM})
    try:
        with bridge('--seconds','3') as proc:
            banner=bytearray()
            while not banner.endswith(b'\n'):
                if len(banner)>100 or not select.select([proc.stdout],[],[],max(0,deadline-time.monotonic()))[0]:
                    return False
                byte=proc.stdout.read(1)
                if not byte:
                    return False
                banner.extend(byte)
            if json.loads(banner)!={'resident':21}:
                return False
            proc.stdin.write(frame)
            code=proc.wait(timeout=max(0,deadline-time.monotonic()))
            out,err=proc.communicate(timeout=max(0,deadline-time.monotonic()))
            return (code!=0 and not out and err.strip()==b'session expired'
                    and 2.9<=time.monotonic()-start<8)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK,previous)


check(stalled(b''),'idle delegate loses the VM at the owner deadline')
check(stalled(b'3'),'partial line cannot prolong the VM lifetime')
for frame in (b'12345\n',b'3'):
    proc=invoke(frame)
    if not proc.returncode or b'invalid frame' not in proc.stderr or len(proc.stdout.splitlines())!=1:
        raise SystemExit('bad framing accepted')
check(proc.returncode!=0,'overlong and incomplete frames stop before a delegated request')
proc=invoke(b'\xff\n255\n'+b'0\n'*30+b'1\n')
rows=list(map(json.loads,proc.stdout.splitlines()))
check(proc.returncode==0 and rows==[{'resident':21},{'error':'syntax'},{'error':'scope'}]+[{'error':'syntax'}]*30,
      '32 frames maximum including non-ASCII syntax and scope refusals')
results=[invoke(b'', '--seconds',v) for v in ('0','301','bad')]
check(all(r.returncode==2 and not r.stdout for r in results),'reject invalid deadlines before session admission')
