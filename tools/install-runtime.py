"""Offline owner installer. Create only a NEW disposable M1 runtime disk."""
import argparse
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import zlib
from runtime_elf import validate

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--bundle',type=Path,default=Path('.'))
p.add_argument('--no-workspace',action='store_true',help='deny journal access to FILE')
p.add_argument('--journal',type=Path,help='owner-selected ELF for application 83')
p.add_argument('disk',type=Path)
p.add_argument('--agents',action='store_true',help='install the separate AGT1 task image')
p.add_argument('--allow',choices=('both','sum','primes','none'),default='both')
a=p.parse_args()
if (a.agents and (a.no_workspace or a.journal)) or (not a.agents and a.allow!='both'):
    p.error('agent and journal settings cannot be combined')
if a.disk.exists() or a.disk.is_symlink():
    p.error('destination must not exist')
with tempfile.TemporaryDirectory() as folder:
    path=Path(folder)/'base'
    subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('make-store.py')),str(path),'--workspace'],check=True)
    image=bytearray(path.read_bytes())
image.extend(bytes(192*512))
image[:8]=b'RAOSRUN1'
header=bytearray(512)
header[:36]=(b'RUN1'+bytes([41,8,0,4])+b'FILE'+bytes([83,8,int(not a.no_workspace),0])+bytes(4)
             +bytes([96,8,0,0])+bytes(4)+bytes([97,8,0,0])+bytes(4))
roles=('workspace','journal','app','companion')
if a.agents:
    roles=('workspace','dispatch','sum','primes')
    image[:8]=b'RAOSAGT1'
    mask={'sum':5,'primes':9,'both':13,'none':1}[a.allow]
    header[:4]=b'AGT1'
    header[14]=mask
    header[24:28]=b'SUM1'
    header[32:36]=b'PRIM'
for i,name in enumerate(roles):
    path=a.journal if i==1 and a.journal else a.bundle/(name+'.elf')
    if not path.is_file() or not 176<=path.stat().st_size<=12288:
        p.error(f'bad executable size: {path}')
    data=path.read_bytes()
    validate(data)
    padded=data.ljust(12288,b'\0')
    struct.pack_into('<II',header,36+8*i,len(data),zlib.crc32(padded))
    for bank in (32,128):
        pos=(bank+24*i)*512
        image[pos:pos+12288]=padded
struct.pack_into('<I',header,508,zlib.crc32(header[:508]))
for lba in (22,23):
    image[512*lba:512*(lba+1)]=header
with a.disk.open('xb') as stream:
    stream.write(image)
