"""External, evidence-only check for the fixed Workbench usage change (Linux)."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile


sys.path.insert(0, str(Path(__file__).resolve().parent / 'console'))
from usage_receipt import MAIN, TITLE, USAGE, digest, encode, expected, private, require


@contextmanager
def directory(name, parent=None):
    fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def snapshot(fd, expected=None, prefix=Path()):
    """Only descend into expected directories; cap candidate reads by trusted sizes."""
    tree = {}
    with os.scandir(fd) as entries:
        for entry in entries:
            path = prefix / entry.name
            info = entry.stat(follow_symlinks=False)
            folder = stat.S_ISDIR(info.st_mode)
            if expected is not None:
                require(path in expected and folder == (expected[path] is None))
            if folder:
                tree[path] = None
                with directory(entry.name, fd) as child:
                    tree.update(snapshot(child, expected, path))
            else:
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
                if expected is not None:
                    require(info.st_size == len(expected[path]))
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                with os.fdopen(os.open(entry.name, flags, dir_fd=fd), 'rb') as stream:
                    opened = os.fstat(stream.fileno())
                    require(os.path.samestat(info, opened) and opened.st_nlink == 1)
                    tree[path] = stream.read(info.st_size + 1)
                    require(len(tree[path]) == info.st_size)
    return tree


def require_binding(receipt, binding):
    if binding is not None:
        for key in ('baseline_sha256', 'candidate_sha256'):
            require(receipt[key] == binding[key])


def verify_review(source, candidate, folder, header, report, verifier, flag=None):
    require(len(candidate.parents) >= 3 and candidate == candidate.resolve(strict=True))
    root = candidate.parents[2]
    private(folder, root)
    trusted = source.resolve(strict=True)
    require(not trusted.is_relative_to(root / 'workspaces') and not folder.is_relative_to(trusted))
    binding = expected(root, header, flag)
    _, run, _, _, child, *_ = header.split()
    require(candidate == root / 'workspaces' / child / 'tree')
    verifier(source, candidate, report, binding)
    private(folder, root)
    payload = encode(header, dict(report, verified=True))
    require(payload == encode(header, binding))
    with tempfile.NamedTemporaryFile(dir=folder) as stream:
        stream.write(payload)
        stream.flush()
        os.link(stream.name, folder / (run + '.json'))


def build(root, tree, checks, before=None):
    stage = 'before' if before is None else 'after'
    root.mkdir(mode=0o700)
    src = root / 'source'
    src.mkdir()
    for path, data in tree.items():
        if data is None:
            (src / path).mkdir()
        else:
            (src / path).write_bytes(data)

    cargo = shutil.which('cargo')
    require(cargo and os.path.isabs(cargo))
    env = {'PATH': os.path.dirname(cargo) + ':/usr/bin:/bin', 'HOME': str(root),
           'TMPDIR': str(root), 'CARGO_HOME': str(root / 'cargo'),
           'CARGO_NET_OFFLINE': 'true', 'RUSTUP_AUTO_INSTALL': '0'}
    env['RUSTUP_HOME'] = os.environ.get('RUSTUP_HOME', str(Path.home() / '.rustup'))

    def run(key, args, capture=False):
        output = subprocess.PIPE if capture else subprocess.DEVNULL
        proc = subprocess.run(args, cwd=src, env=env, stdin=subprocess.DEVNULL,
                              stdout=output, stderr=output, timeout=10 if capture else 120)
        checks[key] = proc.returncode
        return proc

    flags = ['--locked', '--offline', '--target-dir', root / 'target']
    require(run(stage + '_build', [cargo, 'build', *flags]).returncode == 0)
    cli = run(stage + '_usage', [root / 'target/debug/raosd'], capture=True)
    if before is None:
        matches = cli.stderr.startswith(b'raosd: ' + USAGE) and TITLE not in cli.stderr
    else:
        matches = cli.stderr == before.replace(USAGE, TITLE + b'\n' + USAGE, 1)
    checks[stage + '_matches'] = matches and not cli.stdout and cli.returncode == 1
    require(checks[stage + '_matches'])
    if before is not None:
        require(run('tests', [cargo, 'test', *flags]).returncode == 0)
    return cli.stderr


def verify(source, candidate, receipt, binding=None):
    temp = Path(os.environ.get('TMPDIR', '/tmp')).resolve(strict=True)
    for tree in (source, candidate):
        require(not temp.is_relative_to(tree.resolve(strict=True)))
    with directory(source) as fd:
        baseline = snapshot(fd)
    main = baseline.get(MAIN)
    require(main is not None and main.count(USAGE) == 1 and TITLE not in main)
    changed = baseline.copy()
    changed[MAIN] = main.replace(USAGE, TITLE + br'\n' + USAGE)
    with directory(candidate) as fd:
        require(snapshot(fd, changed) == changed)
    receipt['candidate_sha256'] = digest(changed)
    receipt['baseline_sha256'] = digest(baseline)
    require_binding(receipt, binding)
    with tempfile.TemporaryDirectory(dir=temp) as name:
        scratch = Path(name).resolve()
        for parent in scratch.parents:
            for config in ('config', 'config.toml'):
                require(not os.path.lexists(parent / '.cargo' / config))
        before = build(scratch / 'baseline', baseline, receipt['checks'])
        build(scratch / 'changed', changed, receipt['checks'], before)


if __name__ == '__main__':
    result = {'verified': False, 'checks': {}}
    try:
        require(len(sys.argv) == 3 or (len(sys.argv) == 6 and sys.argv[3] == '--review'))
        source, candidate = map(Path, sys.argv[1:3])
        if len(sys.argv) == 6:
            verify_review(source, candidate, Path(sys.argv[4]), sys.argv[5], result, verify)
        else:
            verify(source, candidate, result)
        result['verified'] = True
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        pass
    print(json.dumps(result))
    sys.exit(0 if result['verified'] else 1)
