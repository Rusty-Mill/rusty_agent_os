"""Single-owner dashboard. Persist labels and run bindings, never capabilities."""
from contextlib import contextmanager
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

NAME = serve.AGENT
MAX_EXTERNAL = 32
MAX_PROFILES = 512


def valid(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value)


def encode(data):
    return json.dumps(data, sort_keys=True).encode('ascii')


def read_registry(path, default):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return default
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (info.st_mode != stat.S_IFREG | 0o600 or info.st_uid != os.geteuid()
                or info.st_nlink != 1 or info.st_size > 32768):
            raise ValueError('unsafe dashboard file')
        raw = stream.read(32769)
    data = json.loads(raw)
    if encode(data) != raw:
        raise ValueError('invalid dashboard')
    return data


def load(path):
    data = read_registry(path, dict(names=[], recent=[]))
    if not isinstance(data, dict) or set(data) != {'names', 'recent'}:
        raise ValueError('invalid dashboard')
    names, recent = data.get('names'), data.get('recent')
    if (not isinstance(names, list) or len(names) > MAX_PROFILES
            or not all(valid(NAME, n) for n in names)
            or not isinstance(recent, list) or len(recent) > 20
            or not all(isinstance(r, dict) and set(r) == {'name', 'workspace', 'run'}
                       and r['name'] in names and valid(serve.ID, r['workspace'])
                       and valid(serve.ID, r['run']) for r in recent)
            or len({r['run'] for r in recent}) != len(recent)):
        raise ValueError('invalid dashboard')
    return names, recent


def check_profiles(names, external):
    if (not isinstance(external, list) or len(external) > MAX_EXTERNAL
            or not all(isinstance(row, dict) and set(row) == {'name', 'provider'}
                       and valid(NAME, row['name']) and valid(serve.PROVIDER, row['provider'])
                       for row in external)):
        raise ValueError('invalid external profiles')
    # 0.6 allowed case variants locally. Never merge those identities.
    local = {name.lower() for name in names}
    targets = {row['name'].lower() for row in external}
    if len(set(names)) != len(names) or len(targets) != len(external) or local & targets:
        raise ValueError('duplicate profile')


@contextmanager
def replace_registry(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(encode(data))
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(tmp, path)
            # Publish in memory even if syncing the directory later fails.
            yield
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            tmp.unlink(missing_ok=True)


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
        self._external_path = state / 'external.json'
        self._external = read_registry(self._external_path, [])
        check_profiles(self._names, self._external)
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
        with replace_registry(self._path, dict(names=names, recent=recent)):
            self._names, self._recent = names, recent

    def _check_update(self, names, external):
        if read_registry(self._external_path, []) != self._external:
            raise ValueError('external registry changed')
        check_profiles(names, external)

    def _edit_external(self, verb, provider, name):
        rows = self._external.copy()
        profile = dict(name=name, provider=provider)
        if verb == 'external':
            rows.append(profile)
        else:
            rows.remove(profile)
        self._check_update(self._names, rows)
        with replace_registry(self._external_path, rows):
            self._external = rows

    def snapshot(self):
        with self._lock:
            agents = []
            for name in self._names:
                wid, _, seconds = self._grant(name)
                agents.append(dict(name=name, workspace=wid, seconds=seconds))
            result = dict(enabled=True, agents=agents, recent=[r.copy() for r in self._recent],
                          evidence=self._evidence.copy())
            if self._external:
                result['external'] = [row.copy() for row in self._external]
            return result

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
                    if (len(self._names) >= MAX_PROFILES or
                            name.lower() in {old.lower() for old in self._names}):
                        raise ValueError('invalid profile')
                    names = [*self._names, name]
                    self._check_update(names, self._external)
                    self._save(names, self._recent)
                case ['external' | 'forget' as verb, provider, name]:
                    self._edit_external(verb, provider, name)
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
