"""Owner-side observation log. A receipt is not an authorization."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


class Ledger:
    def __init__(self, binary: Path, directory: Path):
        self.binary = binary
        self.directory = directory
        self.store = directory / 'store'
        self.index = directory / 'receipts.json'
        self._check_paths()

    def _check_paths(self):
        exe = self.binary.lstat()
        if (not self.binary.is_absolute() or not stat.S_ISREG(exe.st_mode)
                or exe.st_uid not in (0, os.geteuid()) or exe.st_mode & 0o022
                or not os.access(self.binary, os.X_OK)):
            raise ValueError('expected trusted absolute Attest executable')
        info = self.directory.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            raise ValueError('expected owner-created 0700 ledger directory')

    @contextmanager
    def _locked(self):
        fd = os.open(self.directory, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self._check_paths()
            yield fd
        finally:
            os.close(fd)

    def _call(self, *requests):
        result = subprocess.run(
            [self.binary, '--data-dir', self.store, '--writer', 'workbench'],
            input=b''.join(_json(req) + b'\n' for req in requests), env={},
            capture_output=True, check=True, timeout=30)
        replies = [json.loads(line) for line in result.stdout.splitlines()]
        for req, reply in zip(requests, replies, strict=True):
            if (reply.get('ok') is not True or reply.get('op') != req['op']
                    or reply.get('contract') != 'attest/1' or reply.get('mode') != 'exact'):
                raise RuntimeError('Attest rejected ' + req['op'])
        return replies

    def record(self, key: str, facts: dict) -> dict:
        if type(key) is not str or not re.fullmatch(r'[a-zA-Z0-9:._-]{1,256}', key):
            raise ValueError('invalid observation key')
        encoded = _json(facts)
        if type(facts) is not dict or len(encoded) > 65536:
            raise ValueError('expected JSON metadata up to 64 KiB')
        decoded = json.loads(encoded)
        if decoded != facts:  # No implicit tuple conversion or stringifying numeric keys.
            raise ValueError('expected JSON types')
        payload = _json({'key': key, 'facts': decoded})
        with self._locked() as fd:
            return self._record(key, payload, fd)

    def _record(self, key, payload, fd):
        digest = sha256(payload).hexdigest()
        entries = self._load()
        if key in entries:
            if entries[key]['digest'] != digest:
                raise ValueError('observation key already bound')
            self._verify({key: entries[key]}, len(entries))
            return entries[key]['receipt']
        batch = [dict(kind='evidence', payload=payload.decode(), media_type='application/json',
                      capture='tool_result', source='urn:sha256:' + digest,
                      observed_at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')),
                 dict(kind='assertion', subject='workbench', predicate='observation',
                      value=digest, evidence=['#0'])]
        _, _, receipt = self._call(
            dict(op='declare_entity', id='workbench'),
            dict(op='declare_predicate', id='observation', definition='Metadata digest, not permission.',
                 value_type='string', cardinality='multi'),
            dict(op='write', idem_key=sha256(key.encode()).hexdigest(), batch=batch))
        entries[key] = dict(receipt=receipt, digest=digest)
        self._verify({key: entries[key]}, len(entries))
        manifest = dict(entries=entries, files=self._files())
        pending = self.directory / 'pending'
        with pending.open('xb') as out:
            out.write(_json(dict(manifest=manifest, checksum=sha256(_json(manifest)).hexdigest())))
            out.flush()
            os.fsync(out.fileno())
        pending.replace(self.index)
        os.fsync(fd)
        return receipt

    def _files(self):
        # Check before opening: upstream can recover a torn tail or create missing files.
        hashes = {}
        for path in self.store.rglob('*'):
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise RuntimeError('unexpected Attest store entry')
            if path.is_file():
                with path.open('rb') as src:
                    hashes[str(path.relative_to(self.store))] = file_digest(src, 'sha256').hexdigest()
        return hashes

    def _load(self):
        paths = set(self.directory.iterdir())
        if not paths:
            return {}
        if paths != {self.store, self.index} or any(p.is_symlink() for p in paths):
            raise RuntimeError('incomplete or foreign ledger')
        if not self.index.is_file() or not self.store.is_dir():
            raise RuntimeError('invalid ledger layout')
        raw = self.index.read_bytes()
        data = json.loads(raw)
        manifest = data['manifest']
        if (raw != _json(data) or sha256(_json(manifest)).hexdigest() != data['checksum']
                or self._files() != manifest['files']):
            raise RuntimeError('ledger changed outside record')
        return manifest['entries']

    def _verify(self, entries, count, observations=None):
        queries = [dict(op='get', id=item['receipt']['ids'][1]) for item in entries.values()]
        report, *results = self._call(dict(op='verify'), *queries)
        # attest/1: two declarations (2 records each), then evidence, assertion, commit.
        if report['verified'] is not True or report['records'] != 4 + 3 * count:
            raise RuntimeError('unverified or incomplete Attest store')
        for (key, item), result in zip(entries.items(), results, strict=True):
            receipt, digest = item['receipt'], item['digest']
            assertion = result['object']
            evidence, = result['evidence']
            payload = evidence['payload'].encode()
            expected = dict(ok=True, op='write', contract='attest/1', mode='exact',
                            ids=[evidence['id'], assertion['id']], conflicts=[],
                            txn=assertion['txn'], snapshot=assertion['lsn'] + 1)
            if (_json(receipt) != _json(expected) or assertion['txn'] != evidence['txn']
                    or assertion['writer'] != 'workbench' or evidence['writer'] != 'workbench'
                    or evidence['capture'] != 'tool_result' or evidence['media_type'] != 'application/json'
                    or assertion['kind'] != 'assertion' or assertion['subject'] != 'workbench'
                    or assertion['predicate'] != 'observation' or assertion['value'] != digest
                    or assertion['evidence'] != [evidence['id']] or evidence['kind'] != 'evidence'
                    or evidence['source'] != 'urn:sha256:' + digest
                    or sha256(payload).hexdigest() != digest or json.loads(payload)['key'] != key):
                raise RuntimeError('Attest receipt does not match stored observation')
            if observations is not None:
                observations[key] = json.loads(payload)['facts']
        return report

    def observations(self, keys, *, absent=()):
        """Read existing verified observations only. Never create a missing key."""
        with self._locked():
            entries = self._load()
            if any(key in entries for key in absent):
                raise ValueError('unexpected observation')
            selected = {key: entries[key] for key in keys}
            if not selected:
                raise ValueError('no observations selected')
            result = {}
            self._verify(selected, len(entries), result)
            return result

    def verify(self) -> dict:
        with self._locked():
            entries = self._load()
            if not entries:
                raise RuntimeError('no observations to verify')
            return self._verify(entries, len(entries))
