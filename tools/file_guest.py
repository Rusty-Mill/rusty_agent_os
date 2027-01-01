"""Shared QEMU transport for FILE and workspace fixtures."""
import os
from pathlib import Path
import re
import select
import struct
import subprocess
import tempfile
import time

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


def launch(a,packet,stem='files',magic=b'FIL1',*,grant=True,cut_marker=None,expected_replies=None,slow_writes=False):
    ids = [41,83,96,97]
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        manifest = folder/'files.directory'
        manifest.write_bytes(magic+bytes([41,8,0,4])+b'FILE'+b''.join(bytes([i,8,int(grant or i!=a.id),0])+bytes(4) for i in ids[1:]))
        client = folder/'client.elf'
        image = bytearray((a.bundle/'fileprobe.elf').read_bytes())
        if packet is not None:
            base = image.index(bytes.fromhex('ab73c13400000000'),8192)+8
            image[base:base+len(packet)] = packet
        client.write_bytes(image)
        trace = folder/'file.trace'
        iso = stem+('-cut.iso' if a.cut else '.iso')
        cmd = ['qemu-system-x86_64','-machine','pc,accel=tcg','-m','128M','-smp','1',
               '-nodefaults','-no-user-config','-no-reboot','-display','none','-monitor','none',
               '-nic','none','-serial','stdio','-boot','order=d,strict=on','-d','int','-D',str(trace),
               '-drive',f'file={path(a.disk)},format=raw,if=ide,index=0,cache=writethrough'+(',throttling.iops-write=20' if slow_writes else ''),
               '-drive',f'file={path(a.bundle/iso)},format=raw,media=cdrom,if=ide,index=2,readonly=on',
               '-fw_cfg','name=opt/raos/profile,string=Launch']
        for key,file in zip(['directory','app0','app1','app2','app3'], [manifest,a.bundle/(stem+'.elf'),client,client,client]):
            cmd += ['-fw_cfg',f'name=opt/raos/{key},file={path(file)}']
        with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
            try:
                expected = b'raos: rust64 memory ok\n'+magic+b' '+bytes(ids)
                if exchange(proc,len(expected)) != expected:
                    raise SystemExit('mount refused')
                proc.stdin.write(b'N)\0'+bytes([78,a.id,4]))
                if exchange(proc,4) != b'H\1H\2':
                    raise SystemExit('launch refused')
                if a.cut:
                    marker = b'CUT AFTER DATA\n' if stem=='workspace' and a.action in ('exchange','snapshot','restore') else b'CUT AFTER BLOCK\n'
                    marker = cut_marker or marker
                    if exchange(proc,len(marker))!=marker:
                        raise SystemExit('cut missing')
                    raise SystemExit('interrupted')
                for _ in range(100):
                    time.sleep(0.01)
                    proc.stdin.write(bytes([83,a.id,2]))
                    status, code = exchange(proc,2)
                    if status not in b'BW':
                        break
                if status != 69:
                    raise SystemExit(f'guest failed: {status} {code}')
            finally:
                proc.kill()
        trace_bytes = trace.read_bytes()
        words = [int(w,16) for w in re.findall(rb'v=81 .*cpl=3 .*SP=001b:0000000000022... .*\nRAX=(9[0-9a-f]{15})',trace_bytes)]
        if expected_replies is not None:
            route = (0x90000002 | (a.id<<8))<<32
            if code or words != [route | (i<<48) | n for i,n in enumerate(expected_replies,1)]:
                raise SystemExit(f'wrong same-boot replies: {words}, exit {code}')
            return
        if not grant and code==30 and not words:
            raise SystemExit('FILE permission denied')
        if len(words)!=1 or words[0]>>32 != 0x90010002|(a.id<<8):
            raise SystemExit('no matching service reply')
        n = words[0]&0xffffffff
        if code or n>1024:
            if n != 0x80000000|code or not 1<=code<=9:
                raise SystemExit('bad guest response')
            raise SystemExit(['invalid','denied','missing','exists','quota','full','io','stale','not empty'][code-1])
        stack = ids.index(a.id)+2
        parts = [int(w,16) for w in re.findall(rb'v=81 .*cpl=3 .*SP=001b:000000000002%d... .*\nRAX=(f[0-9a-f]{15})' % stack, trace_bytes)]
        if len(parts)!=(n+3)//4 or any(w>>32 != 0xf0000000|i for i,w in enumerate(parts)):
            raise SystemExit('incomplete transfer')
        data = b''.join(struct.pack('<I',w&0xffffffff) for w in parts)[:n]
    return data
