"""Three distinct FILE clients sharing one provider and one guest boot."""
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
from file_guest import exchange, path


def session(bundle, disk, bad, handle, expected):
    ids = [41, 96, 83, 97]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        manifest = root/'directory'
        manifest.write_bytes(b'WSP1'+bytes([41,8,0,4])+b'FILE'+b''.join(
            bytes([i,8,1,0])+bytes(4) for i in ids[1:]))
        images = [manifest, bundle/'workspace.elf']
        for user, packet in zip(ids[1:], [bad, (12,1,0), (7,handle,0)]):
            image = bytearray((bundle/'fileprobe.elf').read_bytes())
            base = image.index(bytes.fromhex('ab73c13400000000'),8192)+8
            struct.pack_into('<III',image,base+40,*packet)
            client = root/f'{user}.elf'
            client.write_bytes(image)
            images.append(client)
        trace = root/'session.trace'
        cmd = ['qemu-system-x86_64','-machine','pc,accel=tcg','-m','128M','-smp','1',
               '-nodefaults','-no-user-config','-no-reboot','-display','none','-monitor','none',
               '-nic','none','-serial','stdio','-boot','order=d,strict=on','-d','int','-D',str(trace),
               '-drive',f'file={path(disk)},format=raw,if=ide,index=0,cache=writethrough',
               '-drive',f'file={path(bundle/"workspace.iso")},format=raw,media=cdrom,if=ide,index=2,readonly=on',
               '-fw_cfg','name=opt/raos/profile,string=Launch']
        for key, file in zip(['directory','app0','app1','app2','app3'], images):
            cmd += ['-fw_cfg',f'name=opt/raos/{key},file={path(file)}']
        with subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as proc:
            try:
                boot = b'raos: rust64 memory ok\nWSP1 '+bytes(ids)
                if exchange(proc,len(boot)) != boot:
                    raise SystemExit('session mount refused')
                for gen, user in enumerate(ids,1):
                    proc.stdin.write(bytes([78,user,4 if gen>1 else 0]))
                    if exchange(proc,2) != bytes([72,gen]):
                        raise SystemExit(f'session launch refused: {user}')
                    if gen == 1:
                        continue
                    for _ in range(100):
                        time.sleep(0.01)
                        proc.stdin.write(bytes([83,user,gen]))
                        status, code = exchange(proc,2)
                        if status not in b'BW':
                            break
                    expected_code = (1 if bad[0] == 12 else 7) if gen == 2 else 0
                    if status != 69 or code != expected_code:
                        raise SystemExit(f'after {bad}, client {user}: status {status}, exit {code}')
            finally:
                proc.kill()
        records = trace.read_bytes()
        for stack, want in zip((4,5), expected):
            words = [int(w,16) for w in re.findall(
                rb'v=81 .*cpl=3 .*SP=001b:000000000002%d... .*\nRAX=(f[0-9a-f]{15})' % stack, records)]
            if (any(w>>32 != 0xf0000000|i for i,w in enumerate(words)) or
                    b''.join(struct.pack('<I',w&0xffffffff) for w in words) != want):
                raise SystemExit(f'bad client transfer on stack {stack}')
    return True
