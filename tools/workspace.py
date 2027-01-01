"""Run a workspace operation in a fresh guest on a disposable disk."""
import argparse
import json
from pathlib import Path
import re
import struct
from file_guest import launch

p=argparse.ArgumentParser(description=__doc__)
p.add_argument('--bundle',type=Path,default=Path('.'))
p.add_argument('--disk',type=Path,required=True)
p.add_argument('--id',type=int,choices=[83,96,97],default=83)
p.add_argument('--cut',action='store_true')
actions=['mkdir','create','open','list','remove','usage','read','write','exchange','snapshot','inspect','compare','restore','audit']
p.add_argument('action',choices=actions)
p.add_argument('args',nargs='*')
a=p.parse_args()
if (a.disk.is_symlink() or not a.disk.is_file() or a.disk.stat().st_size not in (16384,65536)
        or (a.disk.stat().st_size,a.disk.read_bytes()[:8]) not in
        ((16384,b'RAOSWSP1'),(65536,b'RAOSWSP2'))):
    p.error('expected a disposable WSP1 or WSP2 disk')
op=actions.index(a.action)+1
packet=bytearray(1088)
if a.cut and op not in (8,9,10,13):
    p.error('cut requires write, exchange, snapshot or restore')
if op in (7,8):
    if len(a.args)!=3:
        p.error('expected HANDLE OFFSET HOST_FILE')
    h,pos,path=a.args
    if not h.isdecimal() or not pos.isdecimal() or not 0<int(h)<=0xffffffff or not 0<=int(pos)<=3072:
        p.error('invalid handle or byte offset')
    payload=b''
    if op==8:
        if not Path(path).is_file():
            p.error('expected a regular file')
        with open(path,'rb') as stream:
            payload=stream.read(513)
        if not 1<=len(payload)<=512:
            p.error('expected 1 to 512 bytes')
        packet[64:64+len(payload)]=payload
    struct.pack_into('<III',packet,44,int(h),int(pos),len(payload))
elif a.action=='audit':
    if a.args:
        p.error('audit takes no arguments')
    struct.pack_into('<I',packet,44,1)
elif a.action in ('snapshot','inspect','compare','restore'):
    if len(a.args)!=(2 if a.action=='compare' else 1) or any(x not in ('1','2','3') for x in a.args):
        p.error('expected revision 1, 2 or 3')
    struct.pack_into('<I',packet,44,int(a.args[0]))
elif op==9:
    if len(a.args)!=2 or not all(x.isdecimal() and 0<int(x)<=0xffffffff for x in a.args):
        p.error('expected two file handles')
    struct.pack_into('<II',packet,44,*map(int,a.args))
elif op==6:
    if a.args:
        p.error('usage takes no path')
else:
    if len(a.args)!=1 and not (op==4 and not a.args):
        p.error('expected one relative path')
    parts=a.args[0].split('/') if a.args else []
    if len(parts)>3 or not all(re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.-]{0,11}',v) for v in parts):
        p.error('invalid path')
    for j,part in enumerate(parts):
        packet[j*12:j*12+len(part)]=part.encode()
    op|=len(parts)<<8
struct.pack_into('<I',packet,40,op)
def inspect(slot):
    def fetch(cmd, index=0):
        struct.pack_into('<III',packet,40,cmd,slot,index)
        sector = launch(a,packet,'workspace',b'WSP1')
        if len(sector) != 512:
            raise SystemExit('incomplete snapshot')
        return sector

    header = fetch(11)
    rows = list(struct.iter_unpack('<12s9I', header[12:300]))
    tree = {}
    for name, handle, meta, mapping, *_ in rows:
        if not handle:
            continue
        path = [name.rstrip(b'\0').decode()]
        parent = (meta >> 8) & 255
        while parent:
            row = rows[parent-1]
            path.insert(0, row[0].rstrip(b'\0').decode())
            parent = (row[2] >> 8) & 255
        size = meta >> 16
        value = None
        if size != 65535:
            blocks = (fetch(12, (mapping >> (4*j)) & 15) for j in range((size+511)//512))
            value = b''.join(blocks)[:size].hex()
        tree['/'.join(path)] = value
    return tree


if a.action=='compare':
    left, right = (inspect(int(slot)) for slot in a.args)
    print(json.dumps(dict(added=sorted(right.keys()-left.keys()),
                          removed=sorted(left.keys()-right.keys()),
                          changed=sorted(k for k in left.keys() & right.keys() if left[k]!=right[k]))))
    raise SystemExit
if a.action=='inspect':
    print(json.dumps(inspect(int(a.args[0])),sort_keys=True))
    raise SystemExit

data=launch(a,packet,'workspace',b'WSP1')
if a.action=='audit':
    result=[dict(sequence=seq,slot=slot) for seq,slot in struct.iter_unpack('<II',data)]
elif a.action=='list':
    result=[n.rstrip(b'\0').decode() for n, in struct.iter_unpack('<12s',data)]
elif a.action=='usage':
    result=dict(zip(['entries','bytes','blocks','free_blocks'],struct.unpack('<4I',data)))
elif a.action=='read':
    with open(path,'xb') as f:
        f.write(data)
    result=dict(bytes=len(data))
elif a.action in ('create','open'):
    result=dict(handle=struct.unpack('<I',data)[0])
else:
    result=dict(ok=True)
print(json.dumps(result))
