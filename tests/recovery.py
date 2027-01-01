"""Installed applications on a new disposable virtual disk, no host app injection."""
import argparse
from pathlib import Path
import secrets
import subprocess
import sys
import re
import json
import fcntl
from worker import expect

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


def check(ok, label):
    if not ok:
        raise SystemExit(label)
    print('PASS:',label)


def recovery(name, volume, iso='runtime.iso'):
    trace = a.output/(name+'.trace')
    before = volume.read_bytes()
    cmd = command(a.bundle/iso,volume)+['-d','int','-D',str(trace),
        '-fw_cfg','name=opt/raos/profile,string=Launch']
    sent = b'K0 ERROR invalid-installation\nK0 READY Recovery\n'
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
        try:
            expect(proc, b'raos: rust64 memory ok\n'+sent)
            proc.stdin.write(b'N)\0NS\0\nnot a command\n')
            for _ in range(2):
                nonce = b'K0 STATUS '+secrets.token_hex(8).encode()
                proc.stdin.write(nonce+b'\n')
                answer = nonce+b' Recovery executions=0\n'
                expect(proc,answer)
                sent += answer
        finally:
            proc.kill()
    data = trace.read_bytes()
    calls = [int(v,16) for v in re.findall(
        rb'v=80 .*i=1 cpl=3 IP=0023:000000000000d... .*\nRAX=([0-9a-f]+)',data)]
    return (256 in calls and bytes(v for v in calls if v!=256)==sent and
            not re.search(rb'cpl=3 .*SP=001b:000000000002[2345]...',data) and
            volume.read_bytes()==before)


def journal(volume, value):
    cmd = [sys.executable,'-B',str(root/'tools/runtime.py'),'--iso',str(a.bundle/'runtime.iso'),
           '--disk',str(volume),'start 41',f'run 83 {value}']
    return json.loads(subprocess.check_output(cmd).splitlines()[-1])['result']


trusted = a.output/'trusted.raw'
trusted.write_bytes(disk.read_bytes())
seed = secrets.randbelow(200)+1
check(journal(disk,seed)==0 and journal(disk,0)==seed,'live journal verified before failed image trial')
original = disk.read_bytes()
failed = bytearray(original)
for bank in (32,128):
    failed[bank*512+4096] ^= 1
disk.write_bytes(failed)
check(recovery('both-banks',disk),'two damaged FILE images automatically boot protected status-only Recovery')


def rescue(source, donor, dest, error=None):
    result = subprocess.run([sys.executable,'-B',str(root/'tools/recover-runtime.py'),
                             str(source),str(donor),str(dest)],text=True,capture_output=True,timeout=15)
    if error is not None:
        if result.returncode==0 or error not in result.stderr:
            raise SystemExit(f'expected {error}: {result}')
        return
    if result.returncode:
        raise SystemExit(result.stderr)
    return json.loads(result.stdout)


repaired = a.output/'repaired.raw'
report = rescue(disk,trusted,repaired)
check(report['replaced']==[41] and repaired.read_bytes()==original and disk.read_bytes()==failed,
      'offline rebuild restores exactly the damaged app banks on a separate disk')
check(journal(repaired,0)==seed and journal(repaired,seed+1)==seed and journal(repaired,0)==seed+1,
      'fresh boots of rebuilt installation read original data and persist new writes')
rescue(disk,trusted,repaired,error='destination exists')
check(journal(repaired,0)==seed+1 and disk.read_bytes()==failed,
      'second recovery refuses to overwrite the recovered volume')
refused = a.output/'refused.raw'
denied = a.output/'no-grant.raw'
subprocess.run(install[:-1]+['--no-workspace',str(denied)],check=True)
rescue(disk,denied,refused,error='catalog mismatch')
check(not refused.exists() and disk.read_bytes()==failed,'foreign grant table cannot replace live policy')
corrupt_donor = a.output/'donor.raw'
corrupt_donor.write_bytes(failed)
rescue(disk,corrupt_donor,refused,error='bad executable checksum')
with disk.open('rb') as busy:
    fcntl.flock(busy,fcntl.LOCK_EX)
    rescue(disk,trusted,refused,error='disk busy')
check(not refused.exists() and disk.read_bytes()==failed, 'damaged donor and locked source refuse output')
link = a.output/'redirect.raw'
link.symlink_to(disk.resolve())
rescue(link,trusted,refused,error='expected regular')
rescue(disk,trusted,link,error='destination exists')
check(not refused.exists() and disk.read_bytes()==failed,'input and output symlinks cannot redirect recovery')
for lba in (22,23):
    failed[lba*512] ^= 1
disk.write_bytes(failed)
rescue(disk,trusted,refused,error='catalog mismatch')
check(not refused.exists() and recovery('catalog',disk),'unreadable catalog stays in Recovery without guessing grants')
disk.write_bytes(original)
corrupt = bytearray(original)
corrupt[21*512] ^= 1
disk.write_bytes(corrupt)
check(recovery('generation',disk),'invalid workspace generation also enters Recovery without writes')
agent = a.output/'agent.raw'
subprocess.run(install[:-1]+['--agents',str(agent)],check=True)
image = bytearray(agent.read_bytes())
for bank in (56,152):
    image[bank*512+4096] ^= 1
agent.write_bytes(image)
check(recovery('agents',agent,'agents.iso'),'damaged dispatcher enters Recovery without running queued work')
# Recovery must not import a stronger grant or resurrect a removed package.
def damage_service(source):
    bad = bytearray(source.read_bytes())
    for sector in (32,128):
        bad[sector*512+4096] ^= 1
    disk.write_bytes(bad)


def console(volume, cmd):
    return subprocess.run([sys.executable,'-B',str(root/'tools/runtime.py'),'--iso',
                           str(a.bundle/'runtime.iso'),'--disk',str(volume),cmd],
                          capture_output=True,text=True,timeout=10,check=cmd=='list')


damage_service(denied)
rescue(disk,trusted,refused,error='catalog mismatch')
private = a.output/'private.raw'
rescue(disk,denied,private)
check(not refused.exists() and not json.loads(console(private,'list').stdout)[1]['workspace']
      and journal(private,0)==254,'recovery never regrants denied workspace access')
removed = a.output/'removed.raw'
removed.write_bytes(trusted.read_bytes())
package = [sys.executable,'-B',str(root/'tools/package.py')]
plan = json.loads(subprocess.check_output(package+['plan',str(removed)]))
subprocess.run(package+['remove',str(removed),'--approve',plan['approval']],
               check=True,capture_output=True)
damage_service(removed)
rescue(disk,trusted,refused,error='catalog mismatch')
rebuilt = a.output/'still-removed.raw'
rescue(disk,removed,rebuilt)
attempt = console(rebuilt,'start 83')
check(not refused.exists() and rebuilt.read_bytes()==removed.read_bytes() and attempt.returncode!=0 and
      'launch denied' in attempt.stderr and [app['id'] for app in
      json.loads(console(rebuilt,'list').stdout)]==[41,96,97],
      'removed app stays absent in both recovered executable banks')
