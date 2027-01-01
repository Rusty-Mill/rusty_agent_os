"""One owner review, one disposable Workbench; never execute package code here."""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess as sp
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parent))
_RUNNER = Path(__file__).resolve().parents[1] / 'buildvm/run.py'
_ID = r'[0-9a-f]{32}'


def _require(ok):
    if not ok:
        raise ValueError('invalid or changed flow input')


def _directory(path, private=True):
    path = path.absolute()
    info = path.lstat()
    _require(path == path.resolve(strict=True) and stat.S_ISDIR(info.st_mode)
             and info.st_uid == os.getuid() and not info.st_mode & 0o022)
    if private:
        _require(stat.S_IMODE(info.st_mode) == 0o700)
    return path


def _read(path, limit, private=True):
    info = path.lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= limit
             and info.st_uid == os.getuid() and not info.st_mode & 0o022)
    if private:
        _require(stat.S_IMODE(info.st_mode) == 0o600)
    with path.open('rb') as source:
        data = source.read(limit + 1)
    _require(len(data) == info.st_size)
    return data


def _tree(root, private=True):
    # Workbench imports normalize permissions. Patchlab forbids empty directories.
    files = {}
    remaining = 4 << 20

    def visit(folder, depth):
        nonlocal remaining
        _require(depth <= 12)
        _directory(folder, private)
        before = len(files)
        for path in folder.iterdir():
            if stat.S_ISDIR(path.lstat().st_mode):
                visit(path, depth + 1)
            else:
                _require(len(files) < 256)
                data = _read(path, min(remaining, 1 << 20), private)
                remaining -= len(data)
                files[str(path.relative_to(root))] = data
        _require(len(files) > before)

    visit(root, 0)
    _require({'Cargo.toml', 'Cargo.lock', 'src/main.rs'} <= files.keys())
    return files


def _save(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def _digest(files):
    # Same framing and Path ordering as tools/buildvm/run.py:snapshot.
    digest = hashlib.sha256()
    for name in sorted(files, key=Path):
        digest.update(name.encode() + b'\0' + hashlib.sha256(files[name]).digest())
    return digest.hexdigest()


def _observed(text, digest, count):
    # Only the host envelope binds this invocation. Serial lines can be forged.
    header = f'package sha256 {digest} files {count}\nUNTRUSTED guest output (not a verdict):\n'
    if not text.startswith(header) or re.search(
            r'(?i)\b(?:error|panic|panicked|failed to|failures|aborting|traceback)\b|\.\.\. FAILED', text):
        return False
    lines = [line.strip() for line in text.split('\n') if line.strip()]
    if not re.fullmatch(r'QEMU exit 0 elapsed seconds \d+(?:\.\d+)?', lines[-1]):
        return False
    markers = [line for line in lines[:-1] if line.startswith((
        'Finished ', 'cargo test', 'running ', 'test result:', 'guest process status', 'QEMU exit'))]
    if len(markers) != 6:
        return False
    dev, command, test, running, result, status = markers
    total = re.fullmatch(r'running ([1-9][0-9]*) tests?', running)
    # Single-threaded libtest may interleave the daemon's ready line with a test.
    cases = '\n'.join(lines[lines.index(running) + 1:lines.index(result)])
    rows = cases.replace(' ... ready\nok', ' ... ok').split('\n')
    if not total or total[1] != str(len(rows)) or not all(
            re.fullmatch(r'test \S+ \.\.\. ok', row) for row in rows):
        return False
    # Cargo switches to whole minutes and seconds on slower builds.
    duration = r'(?:\d+(?:\.\d+)?|[1-9]\d*m [0-5]?\d)s'
    profile = r' profile \[unoptimized\] target\(s\) in ' + duration
    return bool(re.fullmatch('Finished `dev`' + profile, dev)
                and command == 'cargo test --locked --offline'
                and re.fullmatch('Finished `test`' + profile, test)
                and re.fullmatch(r'test result: ok\. ' + total[1] + r' passed; 0 failed; 0 ignored; '
                                 r'0 measured; 0 filtered out; finished in \d+(?:\.\d+)?s', result)
                and status == 'guest process status 0')


def _checksum(facts):
    return hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest().encode()


def _submit(ledger, facts):
    try:
        return ledger.record(f"flow:{facts['run']}:{facts['event']}", facts)
    except Exception:
        raise RuntimeError('evidence unavailable') from None


def reconcile_outcome(session: Path, ledger):
    """Owner-only replay of checked metadata. Never reconstruct or retry an action."""
    return _submit(ledger, outcome_facts(session))


def outcome_facts(session: Path):
    session = _directory(session)
    raw = _read(session / 'decision.json', 1024)
    decision = json.loads(raw)
    _require(json.dumps(decision).encode() == raw)
    _require(isinstance(decision, dict) and decision.keys() == {
        'run', 'workspace', 'target', 'candidate', 'review_sha256', 'action'})
    for name in ('run', 'workspace', 'target'):
        _require(re.fullmatch(_ID, decision[name]))
    _require(_read(session / 'run', 32) == decision['run'].encode())
    _require(re.fullmatch('[a-f0-9]{64}', decision['candidate']))
    review = _read(session / 'review.json', 64 << 20)
    _require(hashlib.sha256(review).hexdigest() == decision['review_sha256'])
    state = _read(session / 'outcome', 8).decode('ascii')
    _require((decision['action'] == 'accept' and state in ('accepted', 'stale', 'unknown'))
             or (decision['action'] == 'reject' and state == 'rejected'))
    proposal = hashlib.sha256(_read(session / 'proposal', 1 << 20)).hexdigest()
    facts = dict(event='outcome', state=state, proposal_sha256=proposal, **decision)
    # Before checkpoint recording, accepted outcomes had no extra fields.
    accepted = session / 'accepted.json'
    if state == 'accepted' and accepted.exists():
        raw = _read(accepted, 256)
        refs = json.loads(raw)
        _require(isinstance(refs, dict) and refs.keys() == {'checkpoint', 'promoted_head'})
        _require(json.dumps(refs, sort_keys=True).encode() == raw)
        _require(all(isinstance(v, str) and re.fullmatch(_ID, v) for v in refs.values()))
        _require(refs['promoted_head'] != decision['target'])
        facts.update(refs)
    _require(_read(session / 'outcome.sha256', 64) == _checksum(facts))
    return facts


class Flow:
    def __init__(self, *, raosd: Path, root: Path, owner: bytes, workspace: str,
                 baseline: Path, allow: list[str], patchlab: Path, assets: Path,
                 scratch: Path, session: Path, ledger=None):
        _require(os.getuid() and re.fullmatch(_ID, workspace) and re.fullmatch(rb'[0-9a-fA-F]{64}', owner))
        self._lock = threading.Lock()
        self._ledger = ledger
        self._proposal = None
        self._coding = False
        self._review = None
        self._state = 'pending'
        self._workspace = workspace
        self._owner = owner
        self._allow = tuple(allow)
        try:
            self._root = _directory(root)
            self._baseline = _directory(baseline, private=False)
            self._scratch = _directory(scratch)
            self._session = _directory(session)
            self._assets = assets.resolve(strict=True)
            self._daemon = raosd.resolve(strict=True)
            self._lab = patchlab.resolve(strict=True)
            for path in (self._root, self._baseline, self._scratch, self._assets):
                _require(not self._session.is_relative_to(path) and not path.is_relative_to(self._session))
            _require(not self._scratch.is_relative_to(self._root)
                     and not self._scratch.is_relative_to(self._baseline))
            _require(not any(self._session.iterdir()))
            self._original = _tree(self._baseline, private=False)
            _require(_tree(self._live(workspace)) == self._original)
            self._target = self._head()
            self._run = secrets.token_hex(16)
            _save(self._session / 'run', self._run.encode())
        except (OSError, sp.SubprocessError):
            raise RuntimeError('cannot initialize review') from None

    @property
    def target(self):
        return self._target

    def _live(self, workspace):
        return self._root / 'workspaces' / workspace / 'tree'

    def _cli(self, op, *args):
        result = sp.run([self._daemon, op, self._root, *args], input=self._owner + b'\n',
                        capture_output=True, env={}, timeout=15, check=True)
        return result.stdout.decode('ascii').split()

    def _head(self):
        kind, wid, head, _ = self._cli('inspect', self._workspace)
        _require(kind == 'workspace' and wid == self._workspace and re.fullmatch(_ID, head))
        return head

    def _check_parent(self):
        _require(self._head() == self.target and _tree(self._baseline, False) == self._original
                 and _tree(self._live(self._workspace)) == self._original)

    def _build(self, digest, count):
        env = {key: os.environ[key] for key in ('PATH', 'RUSTUP_HOME') if key in os.environ}
        env.update(HOME=str(self._scratch), TMPDIR=str(self._scratch))
        # run.py bounds serial to 256 KiB and owns the VM deadline/cleanup.
        result = sp.run([sys.executable, '-ISB', _RUNNER, self._assets, self._scratch, self._candidate],
                        cwd=self._scratch, env=env, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.DEVNULL)
        limit = (256 << 10) + 1024
        text = ''.join(chr(b) if b == 10 or 32 <= b <= 126 else f'\\x{b:02x}'
                       for b in result.stdout[:limit])
        if len(result.stdout) > limit or len(text) > limit:
            return text[:limit] + '\n[truncated]', False
        if result.returncode:
            return text + '\n[build runner failed]', False
        return text, _observed(text, digest, count)

    def _facts(self, event, **details):
        return dict(event=event, run=self._run, workspace=self._workspace, target=self.target,
                    proposal_sha256=self._proposal, **details)

    def _record(self, event, **details):
        if self._ledger is not None:
            try:
                _submit(self._ledger, self._facts(event, **details))
            except RuntimeError:
                self._state = 'unknown'
                raise

    def _finish(self, state, binding):
        try:
            _directory(self._session)
            _save(self._session / 'outcome', state.encode())
            if self._ledger is not None:
                facts = self._facts('outcome', state=state, **binding)
                _save(self._session / 'outcome.sha256', _checksum(facts))
        except (OSError, ValueError):
            state = 'unknown'
        self._record('outcome', state=state, **binding)
        self._state = state

    def check_selection(self, baseline, path):
        with self._lock:
            _require(self._state == 'pending' and self._proposal is None)
            _require(baseline == self._baseline and path in self._allow)
            self._check_parent()

    def ingest(self, patch: bytes, *, provider=None):
        with self._lock:
            self._ingest(patch, provider)

    def _ingest(self, patch, provider=None):
        _require(isinstance(patch, bytes) and len(patch) <= 1 << 20 and self._state == 'pending')
        digest = hashlib.sha256(patch).hexdigest()
        if self._proposal is None:
            details = dict(baseline_sha256=_digest(self._original))
            if provider is not None:
                _require(provider in ('codex', 'claude', 'hermes'))
                details['provider'] = provider
                self._coding = True
            self._proposal = digest
            self._record('proposal', **details)
        else:
            _require(self._proposal == digest)

    def prepare(self, patch: bytes):
        with self._lock:
            if self._review is not None:
                raise RuntimeError('review already prepared')
            self._ingest(patch)
            digest = None
            try:
                self._check_parent()
                _directory(self._session)
                source = self._session / 'proposal'
                _save(source, patch)
                output = self._session / 'output'
                sp.run([self._lab, self._baseline, source, output, *self._allow], env={},
                       stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL, check=True, timeout=30)
                self._candidate = output / 'candidate'
                self._diff = output / 'review.diff'
                files = _tree(self._candidate)
                _require(files.keys() == self._original.keys())
                changed = sorted(name for name in files if files[name] != self._original[name])
                _require(changed and set(changed) <= set(self._allow))
                diff = _read(self._diff, 8 << 20).decode('ascii')
                digest = _digest(files)
                diagnostics, observed = self._build(digest, len(files))
                _require(_tree(self._candidate) == files)
                review = dict(run=self._run, target=self.target, workspace=self._workspace,
                              candidate=digest, files=changed, diff=diff, diagnostics=diagnostics,
                              observed=observed, state='pending')
                encoded = json.dumps(review, sort_keys=True).encode()
                _save(self._session / 'review.json', encoded)
                self._record('build_test', candidate=digest, observed=observed,
                             diagnostics_sha256=hashlib.sha256(diagnostics.encode()).hexdigest(),
                             review_sha256=hashlib.sha256(encoded).hexdigest())
                self._review = encoded
            except (OSError, ValueError, sp.SubprocessError):
                self._state = 'unknown'
                self._record('build_test', candidate=digest, observed=False,
                             failure='preparation' if digest is None else 'incomplete')
                raise RuntimeError('cannot prepare proposal') from None

    def preview(self):
        with self._lock:
            if self._review is None:
                raise RuntimeError('no review available')
            return dict(json.loads(self._review), state=self._state)

    def _snapshot(self, wid, head):
        kind, workspace, rev, parent, _, _ = self._cli('snapshot', wid, head)
        _require((kind, workspace, parent) == ('snapshot', wid, head) and re.fullmatch(_ID, rev))
        return rev

    def _revalidate(self, review):
        self._check_parent()
        _directory(self._session)
        _require(_read(self._session / 'run', 32) == self._run.encode())
        _require(_read(self._session / 'review.json', len(self._review)) == self._review)
        _directory(self._diff.parent)
        _require(_read(self._diff, 8 << 20) == review['diff'].encode())
        files = _tree(self._candidate)
        _require(_digest(files) == review['candidate'])
        return files

    def _stage(self, review):
        files = self._revalidate(review)
        parent = self._workspace
        base = self._snapshot(parent, self.target)
        kind, child, head, _ = self._cli('branch', parent, base)
        _require(kind == 'workspace' and child != parent and re.fullmatch(_ID, child)
                 and re.fullmatch(_ID, head))
        tree = self._live(child)
        _require(_tree(tree) == self._original)
        for name in review['files']:
            with (tree / name).open('r+b') as out:
                out.write(files[name])
                out.truncate()
        _require(_tree(tree) == files)
        revision = self._snapshot(child, head)
        _require(self._revalidate(review) == _tree(tree))
        return child, revision, base

    def _decide_once(self, action, review, binding):
        if action == 'reject':
            return 'rejected'
        try:
            child, revision, checkpoint = self._stage(review)
        except (ValueError, FileNotFoundError):
            return 'stale'
        _save(self._session / 'promotion', f'{child} {revision}\n'.encode())
        if self._coding:
            # Bind the exact pending operation before any potentially ambiguous commit.
            self._record('promotion_intent', child=child, revision=revision,
                         checkpoint=checkpoint, **binding)
        kind, wid, head, _ = self._cli('promote', self._workspace, child, revision)
        _require(kind == 'workspace' and wid == self._workspace and head != self.target
                 and head == self._head() and _digest(_tree(self._live(wid))) == review['candidate'])
        refs = dict(checkpoint=checkpoint, promoted_head=head)
        _save(self._session / 'accepted.json', json.dumps(refs, sort_keys=True).encode())
        binding.update(refs)
        return 'accepted'

    def decide(self, action: str, run: str, target: str, candidate: str):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError('review busy')
        try:
            if self._review is None or self._state != 'pending':
                raise RuntimeError('no pending review')
            review = json.loads(self._review)
            _require(action in ('accept', 'reject') and (run, target, candidate) ==
                     (self._run, self.target, review['candidate']))
            _require(action != 'accept' or review['observed'])
            # Consume before any I/O. A missing reply is never permission to retry.
            self._state = 'unknown'
            try:
                _directory(self._session)
                binding = dict(action=action, candidate=review['candidate'],
                               review_sha256=hashlib.sha256(self._review).hexdigest())
                evidence = dict(run=self._run, workspace=self._workspace, target=self.target, **binding)
                _save(self._session / 'decision.json', json.dumps(evidence).encode())
                self._record('decision', **binding)
                try:
                    state = self._decide_once(action, review, binding)
                except (OSError, ValueError, sp.SubprocessError):
                    state = 'unknown'
                self._finish(state, binding)
            except (OSError, ValueError, RuntimeError, sp.SubprocessError):
                pass  # unknown, including failures writing evidence after promotion
            return dict(review, state=self._state)
        finally:
            self._lock.release()
