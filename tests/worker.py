"""Run the unchanged K0 gate and check ring-3 serial traffic on a separate boot."""
import argparse
import json
from pathlib import Path
import re
import select
import subprocess
import sys
import time


def expect(proc, data):
    deadline = time.monotonic() + 3
    for byte in data:
        wait = deadline - time.monotonic()
        if (wait <= 0 or not select.select([proc.stdout], [], [], wait)[0]
                or proc.stdout.read(1) != bytes([byte])):
            sys.exit(f'missing or unexpected serial data; expected {data!r}')


def probe(argv, profile, trace):
    # Reuse the gate's offline machine with QEMU's interrupt trace enabled.
    cmd = argv + ['-d', 'int', '-D', str(trace)]
    if profile is not None:
        cmd += ['-fw_cfg', f'name=opt/raos/profile,string={profile}']
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          bufsize=0) as proc:
        try:
            mode = b'Worker' if profile in (None, 'Worker') else b'Recovery'
            expect(proc, b'raos: rust64 memory ok\n')
            sent = b'K0 ERROR invalid-profile\n' if mode == b'Recovery' else b''
            sent += b'K0 READY ' + mode + b'\n'
            expect(proc, sent)
            proc.stdin.write(b'K0 STATUS 0123456789abcdeg\n')
            proc.stdin.write(b'xK0 STATUS 0123456789abcdef\n')
            for request in (b'K0 STATUS 0123456789abcdef', b'K0 STATUS FEDCBA9876543210'):
                proc.stdin.write(request + b'\r\n')
                reply = request + b' ' + mode + b' executions=0\n'
                expect(proc, reply)
                sent += reply
        finally:
            proc.kill()
    # Reconstruct every transmitted protocol byte from the task's RAX at
    # INT 80h, not just from the console (which the kernel can also write).
    calls = [int(value, 16) for value in re.findall(
        rb'v=80 .*i=1 cpl=3 IP=0023:000000000000d... .*\nRAX=([0-9a-f]+)',
        trace.read_bytes())]
    if 256 not in calls or bytes(value for value in calls if value != 256) != sent:
        sys.exit(f'ring-3 serial IPC mismatch in {trace}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    out = parser.parse_args().output
    out.mkdir()
    image = out / 'k0.iso'
    logs = out / 'gate'
    subprocess.run(['sh', 'tools/build-kernel.sh', str(image)], check=True)
    subprocess.run([sys.executable, 'tools/k0.py', str(image), str(logs),
                    '--timeout', '3'], check=True)
    report = json.loads((logs / 'results.json').read_text())
    for profile in (None, 'Worker', 'Bogus!', 'INVALID'):
        probe(report['cases'][0]['argv'], profile, out / f'{profile}.trace')
