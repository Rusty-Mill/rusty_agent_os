"""Run one guest-side FILE operation on a disposable M1 virtual disk."""
import argparse
import json
from pathlib import Path
import re
import struct
from file_guest import launch

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('--bundle', type=Path, default=Path('.'))
p.add_argument('--disk', type=Path, required=True)
p.add_argument('--id', type=int, choices=(83, 96, 97), default=83)
actions = ['create','update','read','list','rename','copy','delete','share','revoke']
p.add_argument('--cut',action='store_true',help='test-only: interrupt the first block write')
p.add_argument('action',choices=actions)
p.add_argument('name',nargs='?')
p.add_argument('arg',nargs='?')
a = p.parse_args()
if a.disk.is_symlink() or not a.disk.is_file() or a.disk.stat().st_size != 16384 or a.disk.read_bytes()[:8]!=b'RAOSFIL1':
    p.error('expected a disposable RAOSFIL1 file')
if a.cut and a.action not in ('create','update','copy'):
    p.error('cut requires a data write')
if (a.action=='list') != (a.name is None) or ((a.action in ('read','create','update','copy','rename','share')) != (a.arg is not None)):
    p.error('wrong number of arguments')


def filename(value):
    if not re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,19}',value):
        p.error('expected 1-20 ASCII characters in a single filename')
    return value.encode().ljust(20,b'\0')


packet = bytearray(1088)
if a.name:
    packet[:20] = filename(a.name)
cmdword = actions.index(a.action)+1
if a.action in ('rename','copy'):
    packet[20:40] = filename(a.arg)
elif a.action in ('create','update'):
    source = Path(a.arg)
    if not source.is_file():
        p.error('expected a regular source file')
    with source.open('rb') as f:
        payload = f.read(1025)
    if len(payload)>1024:
        p.error('file too large')
    packet[64:64+len(payload)] = payload
    cmdword |= len(payload)<<8
elif a.action=='share':
    if a.arg not in ('83','96','97'):
        p.error('expected a reader ID')
    cmdword |= int(a.arg)<<8
elif a.action=='revoke':
    cmdword = 8
struct.pack_into('<I',packet,40,cmdword)


data = launch(a,packet)
n = len(data)
if a.action=='read':
    with Path(a.arg).open('xb') as dest:
        dest.write(data)
    result = dict(bytes=n)
elif a.action=='list':
    result = [dict(name=name.rstrip(b'\0').decode('ascii'), owner=flags&255,
                   reader=(flags>>8)&255, bytes=(flags>>16)&32767)
              for name,flags in struct.iter_unpack('<20sI',data)]
else:
    result = dict(ok=True)
print(json.dumps(result))