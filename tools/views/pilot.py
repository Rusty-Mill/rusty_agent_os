"""Owner-only disposable checkpoint view pilot. No agent code is accepted."""
import hashlib
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess as sp
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from buildvm.run import PINS, collect


def observed(lines, hashes):
    a, b = hashes
    return lines == [f'VIEW mounted a {a}', f'VIEW mounted b {b}', 'VIEW revoked a',
                     'VIEW retained b', 'VIEW closed b', 'VIEW complete']


def digest(files):
    h = hashlib.sha256()
    for name, data in sorted(files.items()):
        h.update(name.encode('ascii') + b'\0' + hashlib.sha256(data).digest())
    return h.hexdigest()


def boot(tmp, assets, binary, trees):
    tree = tmp / 'tree'
    tree.mkdir()
    for slot, files in zip('ab', trees, strict=True):
        for name, data in files.items():
            if not re.fullmatch(r'[a-zA-Z0-9_.-]+(/[a-zA-Z0-9_.-]+)*', name) or any(
                    part in ('.', '..') for part in name.split('/')):
                raise ValueError('invalid view path')
            path = tree / 'backing' / slot / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            path.chmod(0o400)
    (tree / 'guard').mkdir()
    for target, src in [('init', HERE / 'init'), ('guard/guest.py', HERE / 'guest.py'),
                        ('guard/raos-view', binary)]:
        shutil.copyfile(src, tree / target)
        (tree / target).chmod(0o755)
    paths = sorted(tree.rglob('*'))
    for p in paths:
        if p.is_dir():
            p.chmod(0o700 if p.relative_to(tree).parts[0] == 'backing' else 0o755)
    image = tmp / 'boot.cpio'
    shutil.copyfile(assets / 'base.cpio', image)
    with image.open('ab') as output:
        sp.run(['/usr/bin/cpio', '--quiet', '-o', '-H', 'newc', '--owner=0:0'], cwd=tree,
               input=b''.join(os.fsencode(p.relative_to(tree)) + b'\n' for p in paths),
               stdout=output, check=True)
    qemu = Path(shutil.which('qemu-system-x86_64')).resolve()
    cmd = [qemu, '-accel', 'tcg', '-cpu', 'max', '-m', '1024', '-smp', '2', '-nodefaults',
           '-no-user-config', '-display', 'none', '-monitor', 'none', '-serial', 'stdio',
           '-nic', 'none', '-no-reboot', '-sandbox',
           'on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny',
           '-kernel', assets / 'kernel', '-initrd', image,
           '-append', 'console=ttyS0 quiet panic=1 rdinit=/init']
    with sp.Popen(cmd, cwd=tmp, env={'PATH': '/usr/bin:/bin', 'HOME': str(tmp), 'TMPDIR': str(tmp)},
                  stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT) as vm:
        try:
            status, data = collect(vm, time.monotonic() + 90)
        finally:
            if vm.poll() is None:
                vm.kill()
    if status:
        raise RuntimeError('view VM failed')
    return bytes(data)


def run(raosd, root, owner, workspace, revisions, assets, binary, scratch, ledger):
    from checkpoint import export
    scratch = scratch.resolve(strict=True)
    if (not os.getuid() or scratch.stat().st_uid != os.getuid() or not scratch.is_dir()
            or scratch.stat().st_mode & 0o077 or len(revisions) != 2
            or any(not re.fullmatch('[a-f0-9]{32}', x) for x in [workspace, *revisions])):
        raise ValueError('need private scratch, workspace and two checkpoints')
    for name, pin in PINS.items():
        if hashlib.sha256((assets / name).read_bytes()).hexdigest() != pin:
            raise ValueError('unexpected VM assets')
    run_id = secrets.token_hex(16)
    facts = dict(workspace=workspace, revisions=list(revisions), run=run_id,
                 supervisor=hashlib.sha256(binary.read_bytes()).hexdigest())
    def record(event, **extra):
        return ledger.record(f'views:{run_id}:{event}', dict(facts, event=event, **extra))
    receipts = [record('requested')]
    try:
        trees = [export(raosd, root, owner, workspace, rev) for rev in revisions]
        hashes = [digest(files) for files in trees]
        if not all(trees) or hashes[0] == hashes[1]:
            raise ValueError('pilot requires two distinct nonempty images')
        with tempfile.TemporaryDirectory(dir=scratch) as name:
            data = boot(Path(name), assets.resolve(), binary, trees)
        lines = [line for line in data.decode('ascii', 'replace').splitlines() if line.startswith('VIEW ')]
        if not observed(lines, hashes):
            raise RuntimeError('incomplete view lifecycle')
    except (Exception, SystemExit):
        record('unconfirmed')
        raise
    facts['guest_report_sha256'] = hashlib.sha256(data).hexdigest()
    for phase in ('mounted', 'unmounted'):
        for i, slot in enumerate('ab'):
            receipts.append(record(f'guest_{phase}_{slot}', uid=1001+i, revision=revisions[i],
                                   tree_sha256=hashes[i], reason=('granted' if phase == 'mounted'
                                   else ('revoke' if i == 0 else 'owner_eof'))))
    return receipts
