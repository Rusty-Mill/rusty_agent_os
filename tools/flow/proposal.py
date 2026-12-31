"""Private, one-shot handoff. The adapter sees only frozen authorized text."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time

MIB = 1 << 20
READ = 16384
SPAN = 32768
FRAME = 262144


def require(ok):
    if not ok:
        raise ValueError('denied')


def encode(args, target, files):
    require(type(args) is dict and args.keys() == {'target', 'edits'} and args['target'] == target)
    edits = args['edits']
    require(type(edits) is list and 1 <= len(edits) <= len(files))
    patch = bytearray(b'patchlab 1\n')
    seen = set()
    for edit in edits:
        require(type(edit) is dict and edit.keys() == {'path', 'old', 'new'})
        path, old, new = edit['path'], edit['old'], edit['new']
        require(type(path) is str and path in files and path not in seen)
        seen.add(path)
        require(old != new and all(type(s) is str and 0 < len(s) <= SPAN and '\0' not in s
                                   for s in (old, new)))
        before = files[path]
        index = before.find(old)
        require(index >= 0 and before.rfind(old) == index)
        after = before[:index] + new + before[index + len(old):]
        require(after.find(new) == after.rfind(new) == index)
        a, b = before.encode(), after.encode()
        patch.extend(f'replace {path} {len(a)} {len(b)}\n'.encode())
        patch.extend(a)
        patch.extend(b)
        require(len(patch) <= MIB)
    return bytes(patch)


@contextmanager
def locked(session):
    fd = os.open(session, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def save(session, data):
    with tempfile.NamedTemporaryFile(dir=session, delete=False) as f:
        f.write(json.dumps(data, ensure_ascii=False).encode())
    return Path(f.name)


def tool(grant, name, args):
    session = grant.parent
    queue = session / 'queued'
    with locked(session):
        data = json.loads(grant.read_bytes())
        files, target = data['files'], data['target']
        require(time.monotonic() < data['expires'] and not queue.exists())
        require(type(args) is dict)
        if name == 'scope' and not args:
            return json.dumps(dict(target=target, allow=list(files), read_chars=READ,
                                   span_chars=SPAN, patch_bytes=MIB, request_bytes=FRAME))
        if name == 'read':
            require(args.keys() <= {'path', 'offset', 'length'})
            path = args.get('path')
            require(type(path) is str and path in files)
            offset, length = args.get('offset', 0), args.get('length', READ)
            require(type(offset) is int and 0 <= offset <= len(files[path]))
            require(type(length) is int and 1 <= length <= READ)
            return files[path][offset:offset + length]
        require(name == 'propose')
        encode(args, target, files)
        pending = save(session, args)
        try:
            require(time.monotonic() < data['expires'])
            os.link(pending, queue)  # no replacement, even across adapter restarts
        finally:
            pending.unlink()
        return 'queued for review'


def snapshot(base):
    """Compare all bytes, not just editable paths. Stable private tree required."""
    require(base.resolve(strict=True) == base and base.is_dir())
    tree = {}
    budget = 8 * MIB

    def visit(directory):
        nonlocal budget
        names = set()
        for path in directory.iterdir():
            rel = path.relative_to(base).as_posix()
            name = path.name.lower()
            require(len(rel) <= 256 and name not in names)
            require(re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,79}', path.name))
            require(not name.endswith('.') and not re.fullmatch(
                r'con|prn|aux|nul|com[0-9]|lpt[0-9]', name.split('.')[0]))
            names.add(name)
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                visit(path)
            else:
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
                require(len(tree) < 256 and info.st_size <= min(MIB, budget))
                data = path.read_bytes()
                require(len(data) == info.st_size and b'\0' not in data)
                budget -= len(data)
                tree[rel] = data.decode()
        require(names)

    visit(base)
    return tree


class Inbox:
    def __init__(self, *, baseline: Path, allow: list[str], target: str, session: Path, ttl: int,
                 python_mcp: bool = False):
        self.base = baseline.absolute()
        self.session = session.absolute()
        require(type(target) is str and re.fullmatch('[a-f0-9]{32}', target))
        require(type(ttl) is int and 0 < ttl <= 86400)
        require(type(allow) is list and 1 <= len(allow) <= 32)
        require(self.session.resolve(strict=True) == self.session and self.session.is_dir())
        require(self.base != self.session and self.base not in self.session.parents)
        info = self.session.stat()
        require(info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700)
        require(not any(self.session.iterdir()))
        self.target = target
        self.original = snapshot(self.base)
        self.files = {}
        for path in allow:
            require(type(path) is str and path in self.original and path not in self.files)
            require(re.fullmatch(r'src/[^/]+\.rs', path))
            require(path.lower() not in ('src/tests.rs', 'src/build.rs'))
            self.files[path] = self.original[path]
        require(type(python_mcp) is bool)
        directory = Path(__file__).resolve().parent
        if python_mcp:
            self.adapter = [sys.executable, '-ISB', str(directory / 'mcp_patch.py')]
        else:
            binary = shutil.which('raos-patch-mcp')
            if not binary:
                raise FileNotFoundError('raos-patch-mcp not found on trusted PATH')
            self.adapter = [os.path.abspath(binary), sys.executable, str(directory / 'bridge.py')]
        self.expires = time.monotonic() + ttl
        self.grant = save(self.session, dict(target=target, files=self.files, expires=self.expires))

    @property
    def command(self) -> list[str]:
        return [*self.adapter, str(self.grant)]

    def receive(self, timeout: int) -> bytes:
        deadline = time.monotonic() + timeout
        queue = self.session / 'queued'
        while True:
            with locked(self.session):
                require(self.grant.exists() and time.monotonic() < self.expires)
                if queue.exists():
                    self.grant.unlink()
                    require(snapshot(self.base) == self.original)
                    patch = encode(json.loads(queue.read_bytes()), self.target, self.files)
                    require(time.monotonic() < self.expires)
                    return patch
            if time.monotonic() >= deadline:
                raise TimeoutError('no proposal')
            time.sleep(.025)

    def close(self):
        with locked(self.session):
            self.grant.unlink(missing_ok=True)
