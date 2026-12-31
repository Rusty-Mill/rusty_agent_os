"""Single-owner dashboard. Persist labels and run bindings, never capabilities."""
import json
import os
from math import ceil
from pathlib import Path
import re
import stat
import tempfile
from threading import Lock
from time import monotonic

import serve

NAME = r'[A-Za-z][A-Za-z0-9_-]{0,23}'
MAX_PROFILES = 512


def valid(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value)


def encode(names, recent):
    return json.dumps(dict(names=names, recent=recent), sort_keys=True).encode('ascii')


def load(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return [], []
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (info.st_mode != stat.S_IFREG | 0o600 or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_size > 32768):
            raise ValueError('unsafe dashboard file')
        raw = stream.read(32769)
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('invalid dashboard')
    names, recent = data.get('names'), data.get('recent')
    if (not isinstance(names, list) or len(names) > MAX_PROFILES
            or not all(valid(NAME, n) for n in names) or len(set(names)) != len(names)
            or not isinstance(recent, list) or len(recent) > 20
            or not all(isinstance(r, dict) and set(r) == {'name', 'workspace', 'run'}
                       and r['name'] in names and valid(serve.ID, r['workspace'])
                       and valid(serve.ID, r['run']) for r in recent)
            or len({r['run'] for r in recent}) != len(recent) or encode(names, recent) != raw):
        raise ValueError('invalid dashboard')
    return names, recent


class Conflict(ValueError):
    """Daemon explicitly declined a busy or stale request."""


class Dashboard:
    def __init__(self, raosd: Path, root: Path, owner: bytes, state: Path, ledger):
        exe = raosd.lstat()
        if (not stat.S_ISREG(exe.st_mode) or exe.st_uid not in (0, os.geteuid())
                or exe.st_mode & 0o022 or not os.access(raosd, os.X_OK)):
            raise ValueError('untrusted daemon executable')
        for path in (root, state):
            info = path.lstat()
            if info.st_mode != stat.S_IFDIR | 0o700 or info.st_uid != os.geteuid():
                raise ValueError('expected private directory')
        if (not all(p.is_absolute() for p in (raosd, root, state))
                or not re.fullmatch(rb'[0-9a-fA-F]{64}\n', owner)):
            raise ValueError('invalid dashboard configuration')
        self._binary, self._root, self._owner = raosd, root, owner
        self._ledger = ledger
        self._path = state / 'profiles.json'
        self._names, self._recent = load(self._path)
        self._lock = Lock()
        self._grants = {}
        self._evidence = dict(state='error', records=0)
        try:
            if any(ledger.directory.iterdir()):
                self._verify()
            else:
                self._evidence = dict(state='empty', records=0)
        except Exception:
            # An unreadable ledger must not prevent revocation or owner review.
            pass

    def _verify(self):
        report = self._ledger.verify()
        count = report['records']
        if report['verified'] is not True or type(count) is not int or count <= 0:
            raise RuntimeError('unverified evidence')
        self._evidence = dict(state='verified', records=count)

    def _sync(self, wid):
        self._head(wid)
        self._evidence = dict(state='error', records=0)
        try:
            from attest_events import sync
            count = sync(self._binary, self._root, self._owner[:-1], wid, self._ledger)
            if type(count) is not int or count <= 0:
                raise RuntimeError('empty timeline')
            self._verify()
        except Exception:
            raise RuntimeError('evidence unavailable') from None

    def _save(self, names, recent):
        directory = self._path.parent
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as stream:
            tmp = Path(stream.name)
            try:
                stream.write(encode(names, recent))
                stream.flush()
                os.fsync(stream.fileno())
                os.replace(tmp, self._path)
                self._names, self._recent = names, recent
                fd = os.open(directory, os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            finally:
                tmp.unlink(missing_ok=True)

    def snapshot(self):
        with self._lock:
            agents = []
            for name in self._names:
                wid, _, seconds = self._grant(name)
                agents.append(dict(name=name, workspace=wid, seconds=seconds))
            return dict(enabled=True, agents=agents, recent=[r.copy() for r in self._recent],
                        evidence=self._evidence.copy())

    def _grant(self, name):
        if name in self._grants:
            wid, key, deadline = self._grants[name]
            seconds = ceil(deadline - monotonic())
            if seconds > 0:
                return wid, key, seconds
            del self._grants[name]
        return None, None, 0

    def _request(self, key, command):
        try:
            return serve.service(self._root / 'control.sock', key, command)
        except serve.Denied as error:
            if error.status == 409 and error.code in ('busy', 'stale_revision'):
                raise Conflict() from None
            if error.status < 500:
                raise ValueError('denied') from None
        except (ValueError, OSError):
            pass
        raise RuntimeError('service unavailable')

    def _head(self, wid):
        try:
            workspaces = serve.inventory(self._request(self._owner, 'list'))['workspaces']
        except serve.Unavailable:
            raise RuntimeError('invalid inventory') from None
        for item in workspaces:
            if item['id'] == wid:
                return item['head']
        raise ValueError('unknown workspace')

    def _issue(self, name, wid):
        if self._grant(name)[0]:
            raise ValueError('already granted')
        head = self._head(wid)
        deadline = monotonic() + 300
        rows = self._request(self._owner, f'grant {wid} 300')
        if len(rows) != 1 or not valid(r'[a-f0-9]{64}', rows[0]):
            raise RuntimeError('invalid grant')
        key = rows[0].encode('ascii') + b'\n'
        if (key == self._owner.lower() or self._request(key, 'scope') !=
                [f'scope {wid} {head} edit-note']):
            raise RuntimeError('invalid scope')
        self._grants[name] = wid, key, deadline

    def _revoke(self, name, wid):
        # Owner revoke is by workspace, not grant ID. Confirm that the
        # capability still belongs to this profile before issuing it.
        grant = self._grants.pop(name)
        try:
            rows = self._request(grant[1], 'scope')
            if len(rows) != 1 or not valid(rf'scope {wid} {serve.ID} edit-note', rows[0]):
                raise RuntimeError('invalid scope')
            if self._request(self._owner, f'revoke {wid}') != []:
                raise RuntimeError('invalid revocation')
        except Conflict:
            # A definite refusal is not a revocation. Keep the original expiry.
            self._grants[name] = grant
            raise

    def _run(self, name, wid, head):
        if self._head(wid) != head:
            raise ValueError('stale head')
        # Restore authority only after an unambiguous, durable binding.
        grant = self._grants.pop(name)
        try:
            rows = self._request(grant[1], f'run {wid} {head} 5000')
        except Conflict:
            self._grants[name] = grant
            raise
        match = len(rows) == 1 and re.fullmatch(rf'run ({serve.ID})', rows[0])
        if not match or any(r['run'] == match[1] for r in self._recent):
            raise RuntimeError('unknown run outcome')
        item = dict(name=name, workspace=wid, run=match[1])
        self._save(self._names, [item, *self._recent[:19]])
        self._grants[name] = grant
        return {'ok': True, 'run': match[1]}

    def action(self, parts):
        if not isinstance(parts, list) or not all(isinstance(s, str) for s in parts):
            raise ValueError('invalid request')
        with self._lock:
            match parts:
                case ['register', name] if valid(NAME, name):
                    if name in self._names or len(self._names) >= MAX_PROFILES:
                        raise ValueError('invalid profile')
                    self._save([*self._names, name], self._recent)
                case ['grant', name, wid] if name in self._names and valid(serve.ID, wid):
                    self._issue(name, wid)
                case ['revoke', name, wid] if self._grant(name)[0] == wid:
                    self._revoke(name, wid)
                case ['run', name, wid, head] if (valid(serve.ID, head)
                                                 and self._grant(name)[0] == wid):
                    return self._run(name, wid, head)
                case ['sync', wid] if valid(serve.ID, wid):
                    self._sync(wid)
                case _:
                    raise ValueError('invalid request')
            return {'ok': True}