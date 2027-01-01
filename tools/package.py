"""Offline, single-owner package updates for disposable RUN1 images on Linux."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import zlib
from runtime_elf import validate

SIZE=224*512
SLOT=12288
HEADER=struct.Struct('<4sIBBHI')


def require(ok,reason):
    if not ok:
        raise SystemExit(reason)


def bounded(path,limit):
    require(path.is_file(),'expected regular input')
    with path.open('rb') as f:
        data=f.read(limit+1)
    require(len(data)<=limit,'input too large')
    return data


def unpack(blob):
    require(len(blob)>=HEADER.size+4,'short package')
    magic,version,app,grant,ticks,n=HEADER.unpack_from(blob)
    data=blob[HEADER.size:-4]
    require(magic==b'RPK1' and app==83 and version>0 and grant<=1 and 1<=ticks<=8
            and n==len(data) and struct.unpack('<I',blob[-4:])[0]==zlib.crc32(blob[:-4]),'invalid package')
    validate(data)
    return version,grant,ticks,data


def inspect(image):
    require(len(image)==SIZE and image[:8]==b'RAOSRUN1' and not any(image[8:512]),'not a RUN1 volume')
    h=image[22*512:23*512]
    require(h==image[23*512:24*512] and zlib.crc32(h[:508])==struct.unpack_from('<I',h,508)[0],
            'catalog damaged or inconsistent')
    version,removed=struct.unpack_from('<II',h,68)
    require(h[:12]==b'RUN1'+bytes([41,8,0,4])+b'FILE' and removed<=1 and not any(h[76:508])
            and (not removed or version!=0),'bad package metadata')
    for i,app in enumerate((41,83,96,97)):
        if i:
            rec=h[4+8*i:12+8*i]
            require(rec[0]==app and 1<=rec[1]<=8 and rec[2]<=int(i==1) and not any(rec[3:]),'invalid binding')
        n,crc=struct.unpack_from('<II',h,36+8*i)
        at=(32+24*i)*512
        data=image[at:at+SLOT]
        require(data==image[at+96*512:at+96*512+SLOT],'image mirrors disagree')
        if i==1 and removed:
            require(not n and not crc and not h[14] and not any(data),'invalid removed slot')
            continue
        require(n<=SLOT and zlib.crc32(data)==crc and not any(data[n:]),'bad executable checksum')
        validate(data[:n])
    return dict(id=83,version=version or 1,installed=not removed,workspace=bool(h[14]),ticks=h[13])


def prepare(image,blob):
    before=inspect(image)
    new=bytearray(image)
    h=new[22*512:23*512]
    if blob is None:
        require(before['installed'],'already removed')
        version,grant,ticks,data=before['version'],0,8,b''
    else:
        version,grant,ticks,data=unpack(blob)
        require(version>before['version'],'version must increase')
    padded=data.ljust(SLOT,b'\0')
    for sector in (56,152):
        new[sector*512:sector*512+SLOT]=padded
    h[13:15]=bytes([ticks,grant])
    struct.pack_into('<II',h,44,len(data),zlib.crc32(padded) if data else 0)
    struct.pack_into('<II',h,68,version,int(not data))
    struct.pack_into('<I',h,508,zlib.crc32(h[:508]))
    new[22*512:24*512]=h+h
    after=inspect(new)
    approval=any(before[k]!=after[k] for k in ('installed','workspace','ticks'))
    plan=dict(before=before,after=after,approval_required=approval,
              approval=hashlib.sha256(b'RUN1 owner plan\0'+image+new).hexdigest())
    return plan,new


def publish(path,source,image,new):
    # Same-directory rename is the only publication point. Never truncate the
    # original. A crash before rename may leave an unreferenced private file.
    dfd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,prefix='.run1-',delete=False) as staging:
            temp=Path(staging.name)
            staging.write(new)
            staging.flush()
            os.fsync(staging.fileno())
            require(temp.read_bytes()==new,'staging verification failed')
            source.seek(0)
            require(os.path.samestat(os.fstat(source.fileno()),path.lstat()) and source.read(SIZE+1)==image,
                    'source changed')
            os.replace(temp,path)
            temp=None
            os.fsync(dfd)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
        os.close(dfd)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='cmd',required=True)
    b=sub.add_parser('build')
    b.add_argument('elf',type=Path)
    b.add_argument('output',type=Path)
    b.add_argument('--version',type=int,required=True)
    b.add_argument('--workspace',action='store_true')
    b.add_argument('--ticks',type=int,choices=range(1,9),default=8)
    for name in ['status','plan','apply','remove']:
        p=sub.add_parser(name)
        p.add_argument('disk',type=Path)
        if name in ('plan','apply'):
            p.add_argument('package',type=Path,nargs='?' if name=='plan' else None)
        if name in ('apply','remove'):
            p.add_argument('--approve')
    a=parser.parse_args()
    if a.cmd=='build':
        require(1<=a.version<=0xffffffff,'bad version')
        data=bounded(a.elf,SLOT)
        validate(data)
        body=HEADER.pack(b'RPK1',a.version,83,a.workspace,a.ticks,len(data))+data
        with a.output.open('xb') as out:
            out.write(body+struct.pack('<I',zlib.crc32(body)))
        return dict(version=a.version,bytes=len(data))
    info=a.disk.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==os.getuid() and info.st_size==SIZE,
            'expected an owned RUN1 regular file with one link')
    with os.fdopen(os.open(a.disk,os.O_RDWR|os.O_NOFOLLOW),'r+b') as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            fcntl.lockf(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('disk busy')
        image=f.read(SIZE+1)
        if a.cmd=='status':
            return inspect(image)
        blob=bounded(a.package,SLOT+20) if getattr(a,'package',None) else None
        plan,new=prepare(image,blob)
        if a.cmd=='plan':
            return plan
        if plan['approval_required'] or a.approve is not None:
            require(a.approve==plan['approval'],'exact owner approval required')
        publish(a.disk,f,image,new)
        return plan['after']


if __name__=='__main__':
    print(json.dumps(main()))
