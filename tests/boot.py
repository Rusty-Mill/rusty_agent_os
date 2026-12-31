"""Real QEMU acceptance for the pre-userspace kernel. Not a Worker pass."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def check(out, variant, serial, verdict):
    image = out / (variant + '.iso')
    subprocess.run(['sh', 'tools/build-kernel.sh', str(image), variant], check=True)
    logs = out / variant
    result = subprocess.run([sys.executable, 'tools/k0.py', str(image), str(logs),
                             '--timeout', '2'])
    report = json.loads((logs / 'results.json').read_text())
    if result.returncode != 1 or report['incomplete']:
        sys.exit(f'{variant}: expected completed, failing Worker gate')
    digest = hashlib.sha256(image.read_bytes()).hexdigest()
    cases = report['cases']
    if [case['name'] for case in cases] != ['worker-1', 'worker-2', 'invalid']:
        sys.exit('missing boots')
    for case in cases:
        name = case['name']
        if (case['image_id'] != digest or case['result'] != verdict or
                (logs / (name + '.serial')).read_bytes() != serial):
            sys.exit(f'{variant}: unexpected boot; inspect {logs}/{name}.*')


parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('output', type=Path)
out = parser.parse_args().output
out.mkdir()
check(out, 'normal', b'raos: rust64 memory ok\n', 'timeout: missing readiness')
check(out, 'panic', b'raos: rust64 memory ok\nK0 PANIC\n', 'panic')
