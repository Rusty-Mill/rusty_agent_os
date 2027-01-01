"""Fresh-boot CLI acceptance; only ever use a new disposable virtual disk."""
from pathlib import Path
import argparse
import subprocess
import sys
import json
import struct
import shutil
from types import SimpleNamespace

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('bundle', type=Path)
p.add_argument('output', type=Path)
a = p.parse_args()
root = Path(__file__).resolve().parents[1]
a.output.mkdir()
disk = a.output/'files.raw'
subprocess.run([sys.executable, str(root/'tools/make-store.py'), str(disk), '--snapshots'],check=True)


def call(*cmd, user=83, error=None, cut=False):
    argv = [sys.executable, "-B", str(root/'tools/workspace.py'), '--bundle', str(a.bundle),
            '--disk', str(disk), '--id', str(user)]
    if cut:
        argv.append('--cut')
    result = subprocess.run(argv+list(map(str,cmd)),capture_output=True,timeout=12)
    if error:
        if result.returncode == 0 or result.stderr.decode().strip().splitlines()[-1] != error:
            raise SystemExit(f'{cmd}: expected {error}: {result}')
    elif result.returncode:
        raise SystemExit(f'{cmd}: {result.stderr.decode()}')
    else:
        return json.loads(result.stdout)


def check(value,label):
    if not value:
        raise SystemExit(label)
    print('PASS:',label)


source = a.output/'input'


def write(handle, data, user=83):
    for pos in range(0, len(data), 512):
        source.write_bytes(data[pos:pos+512])
        call('write', handle, pos, source, user=user)


target = a.output/'returned'


def read(handle, pos=0, **kwargs):
    target.unlink(missing_ok=True)
    call('read', handle, pos, target, **kwargs)
    if 'error' not in kwargs:
        return target.read_bytes()


sys.path.insert(0,str(root/'tools'))
from file_guest import launch


handle = call('create','file')['handle']
write(handle,b'old!')
call('snapshot',1)
write(handle,b'temp')
write(handle,b'live')
base = disk.read_bytes()
packet = bytearray(1088)
struct.pack_into('<II',packet,40,13,1)
args = SimpleNamespace(bundle=a.output, disk=disk,id=83,cut=True,action='restore')
shutil.copyfile(a.bundle/'workspace.elf',a.output/'workspace.elf')
shutil.copyfile(a.bundle/'fileprobe.elf',a.output/'fileprobe.elf')


def cut(point):
    disk.write_bytes(base)
    shutil.copyfile(a.bundle/f'{point}.iso',a.output/'workspace-cut.iso')
    try:
        launch(args,packet,'workspace',b'WSP1',cut_marker=f'CUT {point}\n'.encode())
    except SystemExit as e:
        if str(e)!='interrupted':
            raise
    else:
        raise SystemExit('no interruption')
    image = disk.read_bytes()
    def generation(data):
        return struct.unpack_from('<I', data, 21*512+4)[0]
    if generation(image)!=generation(base)+1:
        raise SystemExit('wrong generation reservation')
    if image[32*512:]!=base[32*512:]:
        raise SystemExit('history overwritten')
    return {i for i in range(32) if image[i*512:(i+1)*512]!=base[i*512:(i+1)*512]}


check(cut('reserved')=={21} and read(handle)==b'live' and call('audit')==[],
      'cut after reserving identity exposes only a generation gap')
changed = cut('copied')
check(len(changed)==2 and 21 in changed and 5<=min(changed)<=20 and
      disk.read_bytes()[min(changed)*512:(min(changed)+1)*512]==b'old!'+bytes(508) and
      read(handle)==b'live' and call('audit')==[], 'payload cut leaves only an unreferenced copy and generation gap')
changed = cut('committed')
read(handle,error='stale')
fresh = call('open','file')['handle']
check(fresh>handle and read(fresh)==b'old!' and [r['slot'] for r in call('audit')]==[1] and
      len(changed)==4, 'lost acknowledgement leaves restored bytes and exactly one durable record')
# A single independently loaded client and a single FILE provider, no reboot
# between restore, lookup, read and replacement.
disk.write_bytes(base)
args.cut = False
shutil.copyfile(a.bundle/'workspace.iso',a.output/'workspace.iso')
shutil.copyfile(a.bundle/'restoreprobe.elf',a.output/'fileprobe.elf')
launch(args,None,'workspace',b'WSP1',expected_replies=(0,4,4,0))
new_handle = call('open','file')['handle']
check(new_handle>handle and read(new_handle)==b'next' and len(call('audit'))==1,
      'same provider reads restored data then writes through the fresh handle before reboot')
disk.write_bytes(base)
launch(args,None,'workspace',b'WSP1',expected_replies=(0,4,4,0),slow_writes=True)
check(read(call('open','file')['handle'])==b'next' and len(call('audit'))==1,
      'limited IDE write throughput permits restore and subsequent durable mutation')
