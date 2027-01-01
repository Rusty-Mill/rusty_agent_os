"""Exercise offline lifecycle operations and boot every resulting installation."""
import argparse
import json
from pathlib import Path
import secrets
import struct
import subprocess
import sys
import zlib

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('bundle',type=Path)
p.add_argument('output',type=Path)
a=p.parse_args()
a.output.mkdir()
tools=Path(__file__).resolve().parents[1]/'tools'
disk=a.output/'runtime.raw'

def invoke(tool,*args,error=None):
    r=subprocess.run([sys.executable,'-B',str(tools/tool),*map(str,args)],capture_output=True,text=True,timeout=15)
    if error is not None:
        if not r.returncode or error not in r.stderr:
            raise SystemExit(f'{tool}: expected {error}, got {r}')
        return
    if r.returncode:
        raise SystemExit(f'{tool}: {r.stderr}')
    return [json.loads(line) for line in r.stdout.splitlines()]


def guest(*commands,**options):
    return invoke('runtime.py','--disk',disk,'--iso',a.bundle/'runtime.iso',*commands,**options)


def pkg(*args,**options):
    result=invoke('package.py',*args,**options)
    return result[0] if result else None


def check(value,label):
    if not value:
        raise SystemExit('failed: '+label)
    print('PASS:',label)


def journal(seed):
    return guest('start 41',f'run 83 {seed}')[-1]['result']


invoke('install-runtime.py','--bundle',a.bundle,disk)
x=1+secrets.randbelow(180)
check(journal(x)==0 and journal(0)==x,'seeded original installation')
original=disk.read_bytes()
v2=a.output/'v2.pkg'
pkg('build',a.bundle/'journal2.elf',v2,'--version','2','--workspace')
pkg('apply',disk,v2)
check(journal(0)==x and disk.read_bytes()[:22*512]==original[:22*512],'preserved exact workspace on upgrade')
check(journal(x+1)==x+1 and journal(0)==x+1,'new executable returns new value and persists it')

check(pkg('status',disk)['version']==2,'version 2 installed')
current=disk.read_bytes()
pkg('apply',disk,v2,error='version must increase')
check(disk.read_bytes()==current,'same version not replayed')
private=a.output/'private.pkg'
pkg('build',a.bundle/'journal2.elf',private,'--version',3)
plan=pkg('plan',disk,private)
pkg('apply',disk,private,error='approval required')
pkg('apply',disk,private,'--approve','wrong',error='approval required')
check(plan['approval_required'] and not plan['after']['workspace'] and disk.read_bytes()==current,
      'no permission change without exact approval')
# Test-only simulated owner confirmation on an isolated copy.
pkg('apply',disk,private,'--approve',plan['approval'])
check(not guest('list')[0][1]['workspace'] and journal(0)==254,'workspace denial enforced after reboot')
pkg('apply',disk,v2,error='version must increase')
v4=a.output/'v4.pkg'
pkg('build',a.bundle/'journal2.elf',v4,'--version',4,'--workspace')
ap=pkg('plan',disk,v4)
pkg('apply',disk,v4,'--approve',plan['approval'],error='approval required')
pkg('apply',disk,v4,'--approve',ap['approval'])
check(journal(0)==x+1,'restoring file permission recovers original workspace')
current=disk.read_bytes()
removal=pkg('plan',disk)
pkg('remove',disk,error='approval required')
check(disk.read_bytes()==current and removal['approval_required'],'removal requires confirmation')
pkg('remove',disk,'--approve',removal['approval'])
removed=disk.read_bytes()
check(removed[:22*512]==current[:22*512] and all(not any(removed[i*512:(i+24)*512]) for i in (56,152)),
      'remove clears both executable banks but leaves workspace intact')
check([r['id'] for r in guest('list')[0]]==[41,96,97],'absent slot omitted from guest discovery')
guest('start 83',error='launch denied')
check(guest('run 96 17')[0]['result']==17^90,'removed app cannot start and sibling remains runnable')
pkg('apply',disk,v4,error='version must increase')
v5=a.output/'v5.pkg'
pkg('build',a.bundle/'journal2.elf',v5,'--version',5,'--workspace')
ap=pkg('plan',disk,v5)
pkg('apply',disk,v5,error='approval required')
pkg('apply',disk,v5,'--approve',ap['approval'])
check(journal(0)==x+1 and pkg('status',disk)['version']==5,'approved reinstall retains private state')

# Kill the real updater process on either side of the publication point.
# The staging write, fsync, re-read and atomic replacement are not mocked.
cut_script="""
import os,sys,runpy
where=sys.argv.pop(1)
sys.argv=sys.argv[1:]
sys.path.insert(0,os.path.dirname(sys.argv[0]))
real=os.replace
def cut(src,dst):
    if where=='before': os._exit(81)
    real(src,dst)
    os._exit(82)
os.replace=cut
runpy.run_path(sys.argv[0],run_name='__main__')
"""
for where,exitcode in [('before',81),('after',82)]:
    disk=a.output/(where+'.raw')
    with disk.open('xb') as stream:
        stream.write(original)
    r=subprocess.run([sys.executable,'-B','-c',cut_script,where,str(tools/'package.py'),'apply',str(disk),str(v2)],timeout=10)
    check(r.returncode==exitcode and (disk.read_bytes()==original)==(where=='before')
          and pkg('status',disk)['version']==(1 if where=='before' else 2)
          and journal(0)==x and journal(x+2)==(x if where=='before' else x+2),
          'process cut '+where+' publication boots the complete expected version')

# A plan cannot be reused after the workspace changes, or for a different ELF.
plan=pkg('plan',disk,private)
journal(x+4)
current=disk.read_bytes()
pkg('apply',disk,private,'--approve',plan['approval'],error='approval required')
other=a.output/'other.pkg'
pkg('build',a.bundle/'app.elf',other,'--version',3)
pkg('apply',disk,other,'--approve',pkg('plan',disk,private)['approval'],error='approval required')
check(disk.read_bytes()==current,'stale and substituted-package approvals refused')
corrupt=a.output/'corrupt.pkg'
raw=bytearray(v4.read_bytes())
raw[16+4096]^=1
corrupt.write_bytes(raw)
pkg('apply',disk,corrupt,error='invalid package')
raw[16+24]^=1
struct.pack_into('<I',raw,len(raw)-4,zlib.crc32(raw[:-4]))
corrupt.write_bytes(raw)
pkg('apply',disk,corrupt,error='unsupported ELF')
check(disk.read_bytes()==current,'damaged package and checksum-valid malformed ELF rejected')
changed=a.output/'cpu.pkg'
pkg('build',a.bundle/'journal2.elf',changed,'--version',6,'--workspace','--ticks',5)
pkg('apply',disk,changed,error='approval required')
pkg('apply',disk,changed,'--approve',pkg('plan',disk,changed)['approval'])
check(guest('list')[0][1]['ticks']==5,'approved CPU budget visible in guest')
import fcntl
with disk.open('r+b') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX)
    pkg('remove',disk,error='disk busy')
    guest('list',error='disk busy')
check(journal(0)==x+4,'offline update and boot refuse a locked volume')

check(guest('version 83')[0]=={'id':83,'version':6},'guest reports installed version independently of host parser')
large=a.output/'large.pkg'
pkg('build',a.bundle/'journal2.elf',large,'--version',0x01020304,'--workspace','--ticks',5)
pkg('apply',disk,large)
check(guest('version 83')[0]['version']==0x01020304,'all four version bytes survive boot')
# A corrupted manifest cannot claim removal while retaining an active grant.
broken=bytearray(removed)
for sector in (22,23):
    base=sector*512
    broken[base+14]=1
    struct.pack_into('<I',broken,base+508,zlib.crc32(broken[base:base+508]))
disk.write_bytes(broken)
guest('list',error='runtime refused')
check(disk.read_bytes()==broken,'tombstone with active permission rejected')
