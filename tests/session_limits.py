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


def stalled(frame):
    with subprocess.Popen(cmd+['--seconds','1'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        try:
            banner=proc.stdout.readline()
            if not banner or json.loads(banner)!={'resident':21}:
                return False
            proc.stdin.write(frame)
            proc.stdin.flush()
            return proc.wait(timeout=4)!=0 and proc.stderr.read().strip()==b'session expired' and not proc.stdout.read()
        finally:
            proc.kill()


check(stalled(b''),'idle delegate loses the VM at the owner deadline')
check(stalled(b'3'),'partial line cannot prolong the VM lifetime')
for frame in (b'12345\n',b'3'):
    proc=subprocess.run(cmd,input=frame,capture_output=True,timeout=8)
    if not proc.returncode or b'invalid frame' not in proc.stderr or len(proc.stdout.splitlines())!=1:
        raise SystemExit('bad framing accepted')
check(proc.returncode!=0,'overlong and incomplete frames stop before a delegated request')
proc=subprocess.run(cmd,input=b'\xff\n255\n'+b'0\n'*30+b'1\n',capture_output=True,timeout=8,check=True)
rows=list(map(json.loads,proc.stdout.splitlines()))
check(rows==[{'resident':21},{'error':'syntax'},{'error':'scope'}]+[{'error':'syntax'}]*30,
      '32 frames maximum including non-ASCII syntax and scope refusals')
