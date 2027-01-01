"""Single-owner dashboard. Persist labels and run bindings, never capabilities."""
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager
import json
import os
from math import ceil
from pathlib import Path
import re
import secrets
import stat
import tempfile
from threading import Event, Lock, Thread
from time import monotonic
from types import MappingProxyType

import serve

NAME = serve.AGENT
PROVIDERS = ('claude', 'codex', 'hermes')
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
        self._runs_path = state / 'claude-runs.json'
        # Keep the exact disk representation for conflict checks until the next append.
        runs = self._provider_runs = read_registry(self._runs_path, [])
        if (not isinstance(runs, list) or len(runs) > 20 or not all(
                isinstance(r, dict) and (set(r) == {'name', 'workspace', 'run'}
                    or (set(r) == {'name', 'workspace', 'run', 'provider'}
                        and r['provider'] in PROVIDERS))
                and valid(NAME, r['name']) and valid(serve.ID, r['workspace'])
                and valid(serve.ID, r['run']) for r in runs)
                or len({r['run'] for r in runs}) != len(runs)):
            raise ValueError('invalid provider history')
        self._lock = Lock()
        self._grants = {}
        self._dispatch = self._worker = None
        self._stop = Event()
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
        if self._dispatch:
            if self._dispatch['state'] == 'working':
                raise ValueError('dispatch active')
            self._dispatch['nonce'] = secrets.token_hex(16)
        rows = self._external.copy()
        profile = dict(name=name, provider=provider)
        if verb == 'external':
            rows.append(profile)
        else:
            rows.remove(profile)
        self._check_update(self._names, rows)
        with replace_registry(self._external_path, rows):
            self._external = rows

    def _history(self):
        # The original file held Claude runs only, regardless of today's labels.
        return [{'provider': 'claude', **row} for row in self._provider_runs]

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
            if self._dispatch:
                result['dispatch'] = dict(self._dispatch, providers=list(self._providers))
            if self._provider_runs:
                result['provider_runs'] = self._history()
            return result

    def enable_dispatch(self, providers):
        routes = dict(providers)
        if not routes or not all(
                name in PROVIDERS and isinstance(route, tuple) and len(route) == 2
                and isinstance(route[0], Path) and callable(route[1])
                for name, route in routes.items()):
            raise ValueError('invalid dispatch providers')
        with self._lock:
            if self._dispatch or self._stop.is_set():
                raise ValueError('dispatch already configured or closed')
            self._providers = MappingProxyType(routes)
            self._dispatch = dict(state='idle', run=None, name=None, workspace=None,
                                  provider=None, nonce=secrets.token_hex(16))

    def close(self):
        self._stop.set()
        if self._worker:
            self._worker.join()

    def dispatch(self, payload):
        with self._lock:
            state = self._dispatch
            if (not state or self._stop.is_set() or state['state'] in ('working', 'unknown')
                    or not isinstance(payload, dict)
                    or set(payload) != {'nonce', 'provider', 'name', 'workspace', 'head', 'task'}
                    or not all(isinstance(v, str) for v in payload.values())
                    or payload['nonce'] != state['nonce']):
                raise ValueError('not available')
            state['nonce'] = secrets.token_hex(16)
            name, wid, head, task = (payload[k] for k in ('name','workspace','head','task'))
            provider = payload['provider']
            if (provider not in self._providers or not valid(NAME, name)
                    or dict(name=name, provider=provider) not in self._external
                    or not valid(serve.ID, wid) or not valid(serve.ID, head)
                    or not 1 <= len(task) <= 800 or task != task.strip()
                    or re.search(r'[\x00-\x09\x0b-\x1f\x7f-\x9f\ud800-\udfff]|[a-fA-F0-9]{64}', task)
                    or re.search(r'://|\b(?:www\.|https?:|data:|mailto:|file:)', task, re.I)
                    or self._head(wid) != head):
                raise ValueError('invalid dispatch')
            self._check_update(self._names, self._external)
            rows = self._request(self._owner, f'grant {wid} 120')
            if len(rows) != 1 or not valid(r'[a-f0-9]{64}', rows[0]):
                raise RuntimeError('grant unavailable')
            key = rows[0].encode('ascii') + b'\n'
            if key == self._owner.lower():
                raise RuntimeError('grant unavailable')
            state.update(state='working', phase='waiting', run=None, workspace=wid, name=name,
                         provider=provider)
            self._worker = Thread(target=self._dispatch_job, args=(key, provider, name, wid, head, task))
            try:
                self._worker.start()
            except Exception:
                self._worker = None
                state.update(state='unknown')
                self._release(key, wid)
                raise
            return {'ok': True}

    def _release(self, key, wid):
        # Never revoke a replacement grant when the original expired.
        scope = self._request(key, 'scope')
        if (len(scope) != 1 or not valid(rf'scope {wid} {serve.ID} edit-note', scope[0])
                or self._request(self._owner, f'revoke {wid}') != []):
            raise RuntimeError('revoke unconfirmed')

    def _observe(self, key, session, name, wid):
        # Verify the bridge receipt with the scoped grant, not provider output.
        if not (session / 'claimed').exists():
            return None
        try:
            receipt = (session / 'accepted').read_bytes()
        except FileNotFoundError:
            return None
        if not re.fullmatch(rb'[0-9a-f]{32}\n', receipt):
            raise RuntimeError('invalid receipt')
        rid = receipt[:-1].decode('ascii')
        rows = self._request(key, f'status-run {rid}')
        phases = 'accepted|running|stopping|unknown|completed|failed|cancelled|timed_out|denied'
        match = len(rows) == 1 and re.fullmatch(f'status {rid} ({phases})', rows[0])
        if not match:
            raise RuntimeError('invalid run status')
        with self._lock:
            previous = self._dispatch['run']
            if previous is None:
                item = dict(provider=self._dispatch['provider'], name=name, workspace=wid, run=rid)
                if (any(row['run'] == rid for row in self._provider_runs)
                        or read_registry(self._runs_path, []) != self._provider_runs):
                    raise RuntimeError('history conflict')
                runs = [item, *self._history()[:19]]
                with replace_registry(self._runs_path, runs):
                    self._provider_runs = runs
            elif previous != rid:
                raise RuntimeError('receipt changed')
            self._dispatch.update(run=rid, phase=match[1])
        return rid, match[1]

    def _dispatch_job(self, key, provider, name, wid, head, task):
        state, run = 'unknown', None
        try:
            if self._request(key, 'scope') != [f'scope {wid} {head} edit-note']:
                raise RuntimeError('scope changed')
            with tempfile.TemporaryDirectory(dir=self._path.parent) as directory:
                session = Path(directory)
                for filename, data in [('key', key), ('request.json', encode(dict(
                        root=str(self._root), workspace=wid, head=head)))]:
                    with os.fdopen(os.open(session / filename, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
                        f.write(data)
                binary = self._binary.parent
                executable, invoke = self._providers[provider]
                with ThreadPoolExecutor(max_workers=1) as pool:
                    future = pool.submit(invoke, executable, binary / 'raos-mcp',
                                         binary / 'dispatch-bridge', session, name, wid, head, task, self._stop)
                    while not wait([future], timeout=.25).done:
                        observed = self._observe(key, session, name, wid)
                        if observed and observed[1] not in ('accepted', 'running', 'stopping'):
                            break
                    if future.exception() is not None:
                        # A bridge receipt can outlive a failed provider process.
                        self._observe(key, session, name, wid)
                        return
                if not (session / 'claimed').exists():
                    state = 'failed'
                else:
                    deadline = monotonic() + 7
                    while monotonic() < deadline:
                        observed = self._observe(key, session, name, wid)
                        if not observed:
                            raise RuntimeError('missing receipt')
                        rid, phase = observed
                        if phase in ('failed', 'timed_out', 'denied', 'cancelled'):
                            state = 'failed'
                            break
                        if phase == 'completed':
                            preview = serve.run_preview(self._request(self._owner, f'preview {rid}'), rid)
                            if (preview['parent'], preview['target'], preview['changes']) == (wid, head, ['M note']):
                                state, run = 'review', rid
                            break
                        if self._stop.wait(.15):
                            break
        except Exception:
            state = 'unknown'
        finally:
            with self._lock:
                try:
                    self._release(key, wid)
                except Exception:
                    state = 'unknown'
                self._dispatch.update(state=state, run=run, nonce=secrets.token_hex(16))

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
            return serve.service(self._root / 'control.sock', key, command, daemon=self._binary)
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
                    if (self._dispatch and self._dispatch['state'] == 'working'
                            and self._dispatch['workspace'] == wid):
                        raise ValueError('dispatch active')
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
