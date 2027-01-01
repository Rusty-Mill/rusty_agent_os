"""Run one guest-side OBJS transaction on a disposable M1 virtual disk."""
import argparse
import json
import os
from pathlib import Path
import re
import select
import struct
import subprocess
import tempfile
import time

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--bundle', type=Path, default=Path('.'))
p.add_argument('--disk', type=Path, required=True)
p.add_argument('--id', type=int, choices=(83, 96, 97), default=83)
p.add_argument('action', choices=('create','update','read','previous','share','revoke','delete','capacity'))
p.add_argument('name', nargs='?')
p.add_argument('arg', nargs='?', help='hexadecimal bytes, or the reader ID for share')
a = p.parse_args()
if a.disk.is_symlink() or not a.disk.is_file() or a.disk.stat().st_size != 8192 or a.disk.read_bytes()[:8] != b'RAOSOBJ1':
    p.error('expected a disposable 8192-byte RAOSOBJ1 regular file')
if a.action != 'capacity' and not re.fullmatch('[A-Z]{2}', a.name or ''):
    p.error('use a two-letter uppercase name')
if a.action not in ('create','update','share') and a.arg is not None:
    p.error('unexpected argument')
key = int.from_bytes((a.name or '').encode(), 'big') << 8
if a.action in ('create','update'):
    if not re.fullmatch('(?:[a-fA-F0-9]{2}){0,16}', a.arg or ''):
        p.error('expected up to 16 bytes of hex')
    data = bytes.fromhex(a.arg or '')
    ops = [((1 if a.action == 'create' else 2)<<24) | key | len(data)]
    for i in range(0,len(data),3):
        ops.append(int.from_bytes(b'\3'+data[i:i+3].ljust(3,b'\0'), 'big'))
    ops.append(4<<24)
elif a.action in ('read','previous'):
    old = int(a.action == 'previous')
    ops = [((10+old)<<24)|key] + [((6+old)<<24)|key|i for i in range(16)]
elif a.action == 'capacity':
    ops = [5<<24]
elif a.action == 'delete':
    ops = [(9<<24)|key]
else:
    if a.action == 'share' and a.arg not in ('83','96','97'):
        p.error('choose a reader ID of 83, 96 or 97')
    ops = [(8<<24)|key|int(a.arg or '0')]


def path(file):
    return str(file.resolve()).replace(',', ',,')


def exchange(proc, count):
    result = bytearray()
    deadline = time.monotonic() + 5
    while len(result) < count:
        if not select.select([proc.stdout], [], [], max(0, deadline-time.monotonic()))[0]:
            raise SystemExit('guest timeout; inspect the disk before retrying')
        chunk = os.read(proc.stdout.fileno(), count-len(result))
        if not chunk:
            raise SystemExit('guest stopped')
        result.extend(chunk)
    return bytes(result)


ids = [41,83,96,97]
with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp)
    manifest = folder/'objects.directory'
    manifest.write_bytes(b'OBJ1'+bytes([41,8,0,3])+b'OBJS'+b''.join(bytes([i,8,1,0])+bytes(4) for i in ids[1:]))
    client = folder/'client.elf'
    image = bytearray((a.bundle/'probe.elf').read_bytes())
    base = image.index(b'RAOSOPS1',8192)+8
    struct.pack_into('<I',image,base,len(ops))
    for i,op in enumerate(ops):
        struct.pack_into('<II',image,base+4+8*i,op,0)
    client.write_bytes(image)
    trace = folder/'object.trace'
    cmd = ['qemu-system-x86_64','-machine','pc,accel=tcg','-m','128M','-smp','1',
           '-nodefaults','-no-user-config','-no-reboot','-display','none','-monitor','none',
           '-nic','none','-serial','stdio','-boot','order=d,strict=on','-d','int','-D',str(trace),
           '-drive',f'file={path(a.disk)},format=raw,if=ide,index=0,cache=writethrough',
           '-drive',f'file={path(a.bundle/"objects.iso")},format=raw,media=cdrom,if=ide,index=2,readonly=on',
           '-fw_cfg','name=opt/raos/profile,string=Launch']
    for key,file in zip(['directory','app0','app1','app2','app3'], [manifest,a.bundle/'objects.elf',client,client,client]):
        cmd += ['-fw_cfg',f'name=opt/raos/{key},file={path(file)}']
    with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
        try:
            expected = b'raos: rust64 memory ok\nOBJ1 '+bytes(ids)
            if exchange(proc,len(expected)) != expected:
                raise SystemExit('mount refused')
            proc.stdin.write(b'N)\0'+bytes([78,a.id,4]))
            if exchange(proc,4) != b'H\1H\2':
                raise SystemExit('launch refused')
            for _ in range(50):
                time.sleep(0.01)
                proc.stdin.write(bytes([83,a.id,2]))
                status, count = exchange(proc,2)
                if status not in b'BW':
                    break
            if status != 69 or not 1 <= count <= len(ops):
                raise SystemExit('guest transaction did not complete')
        finally:
            proc.kill()
    # Observe replies on the provider stack. Only accept the expected
    # destination and monotonic tags after the client confirms delivery.
    words = [int(w,16) for w in re.findall(rb'v=81 .*cpl=3 .*SP=001b:0000000000022... .*\nRAX=(9[0-9a-f]{15})',trace.read_bytes())]
    if len(words)!=count or any(w>>32 != (9<<28)|(i<<16)|(a.id<<8)|2 for i,w in enumerate(words,1)):
        raise SystemExit('reply trace mismatch')
    values = [w & 0xffffffff for w in words]
errors = ['bad argument','denied','not found','already exists','owner quota','full','conflict','storage error']
if 0xfffffff1 <= values[-1] <= 0xfffffff8:
    raise SystemExit(errors[values[-1]-0xfffffff1])
if a.action in ('read','previous'):
    if count != 1+(values[0]&255):
        raise SystemExit('length mismatch')
    result = dict(version=values[0]>>8,hex=bytes(values[1:]).hex())
elif a.action=='capacity':
    result = dict(free_objects=values[0]>>8,owner_remaining=values[0]&255)
elif a.action in ('create','update'):
    result = dict(version=values[-1])
else:
    result = dict(ok=values[-1]==0)
print(json.dumps(result))
