"""Exercise the installed bridge layout with a fake sibling raosd only."""
import concurrent.futures
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


WID, HEAD, RID = 'a' * 32, 'b' * 32, 'c' * 32
KEY = b'd' * 64 + b'\n'
SCOPE = f'scope {WID} {HEAD} edit-note\n'.encode()
RUN = ('run', WID, HEAD, '5000')
FAKE = r"""#!/usr/bin/python3 -IB
import sys
from pathlib import Path

op, root, *args = sys.argv[1:]
base = Path(__file__).parent.parent
assert root == str(base / 'daemon root')
assert sys.stdin.buffer.read() == b'd' * 64 + b'\n'
with (base / 'calls').open('a') as log:
    print(op, *args, file=log)
print('private diagnostic', file=sys.stderr)
sys.stdout.buffer.write((base / op).read_bytes())
sys.exit(int((base / (op + '.fail')).exists()))
"""


class BridgeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).absolute()
        self.session = self.base / 'session'
        self.session.mkdir(mode=0o700)
        self.bridge = self.base / 'bin' / 'dispatch-bridge'
        self.bridge.parent.mkdir()
        source = Path(__file__).with_name('dispatch_bridge.py')
        self.assertTrue(source.is_file(), 'dispatch bridge not implemented')
        shutil.copy(source, self.bridge)
        daemon = self.bridge.with_name('raosd')
        daemon.write_text(FAKE)
        daemon.chmod(0o700)
        self.request = dict(root=str(self.base / 'daemon root'), workspace=WID, head=HEAD)
        self.private('request.json', json.dumps(self.request).encode())
        self.private('key', KEY)
        (self.base / 'scope').write_bytes(SCOPE)
        (self.base / 'run').write_text(f'run {RID}\n')
        self.calls = self.base / 'calls'
        self.accepted = self.session / 'accepted'

    def private(self, name, data):
        path = self.session / name
        path.write_bytes(data)
        path.chmod(0o600)

    def call(self, op, *args, key=KEY):
        proc = subprocess.run([self.bridge, op, self.session, *args], env={}, input=key,
                              capture_output=True, timeout=12)
        self.assertEqual(proc.stderr, b'')
        if proc.returncode:
            self.assertEqual(proc.stdout, b'')
            return None
        return proc.stdout

    def test_only_pinned_edit_note_scope(self):
        self.assertEqual(self.call('scope'), SCOPE)
        for bad in [SCOPE.replace(b'edit-note', b'edit-usage'), SCOPE.replace(b'b', b'a'),
                    SCOPE.replace(b'a', b'b'), SCOPE.rstrip(), SCOPE + b'private\n']:
            (self.base / 'scope').write_bytes(bad)
            self.assertIsNone(self.call('scope'))
        (self.base / 'scope').write_bytes(SCOPE)
        (self.base / 'scope.fail').touch()
        self.assertIsNone(self.call('scope'))

    def test_private_session_and_exact_request_required_before_daemon_contact(self):
        for key in [KEY[:-1], KEY + b'x', b'e' * 64 + b'\n']:
            self.assertIsNone(self.call('scope', key=key))
        self.assertFalse(self.calls.exists())
        for path in [self.session, self.session / 'request.json', self.session / 'key']:
            mode = path.stat().st_mode
            path.chmod(mode | 0o040)
            self.assertIsNone(self.call('scope'))
            path.chmod(mode)
            saved = path.with_suffix('.saved')
            path.rename(saved)
            path.symlink_to(saved)
            self.assertIsNone(self.call('scope'))
            path.unlink()
            saved.rename(path)
        for change in [dict(root='relative'), dict(workspace=WID.upper()), dict(head=1),
                       dict(daemon='/other')]:
            self.private('request.json', json.dumps(self.request | change).encode())
            self.assertIsNone(self.call('scope'))
        duplicate = '{"head":"other",' + json.dumps(self.request)[1:]
        self.private('request.json', duplicate.encode())
        self.assertIsNone(self.call('scope'))
        self.assertFalse(self.calls.exists())

    def test_exact_run_rechecks_scope_and_claims_once_across_processes(self):
        for bad in [('scope', 'extra'), ('result', RID), ('cancel', RID), ('run', HEAD, HEAD, '5000'),
                    ('run', WID, WID, '5000'), ('run', WID, HEAD, '5001'), (*RUN, 'text')]:
            self.assertIsNone(self.call(*bad))
        self.assertFalse(self.calls.exists())
        (self.base / 'scope').write_bytes(SCOPE.replace(HEAD.encode(), WID.encode()))
        self.assertIsNone(self.call(*RUN))
        self.assertTrue(self.calls.exists(), "missing scope check")
        self.assertEqual(self.calls.read_text(), 'scope\n')
        (self.base / 'scope').write_bytes(SCOPE)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            replies = list(pool.map(lambda _: self.call(*RUN), range(8)))
        self.assertCountEqual(replies, [f'run {RID}\n'.encode()] + [None] * 7)
        self.assertIsNone(self.call(*RUN))
        calls = self.calls.read_text().splitlines()
        self.assertEqual([line for line in calls if line != 'scope'], [' '.join(RUN)])
        self.assertEqual(self.accepted.read_bytes(), f'{RID}\n'.encode())
        self.assertEqual(self.accepted.stat().st_mode & 0o777, 0o600)

    def test_ambiguous_run_consumes_claim_without_publishing(self):
        for reply, fail in [(f'run {RID}\nprivate', False), (f'run {RID.upper()}\n', False),
                            (f'run {RID}\n', True)]:
            (self.base / 'run').write_text(reply)
            if fail:
                (self.base / 'run.fail').touch()
            self.assertIsNone(self.call(*RUN))
            self.assertIsNone(self.call(*RUN))
            self.assertFalse(self.accepted.exists())
            self.assertTrue(self.calls.exists(), "missing run attempt")
            self.assertEqual(self.calls.read_text().splitlines().count(' '.join(RUN)), 1)
            (self.session / 'claimed').unlink()
            self.calls.unlink()

    def test_status_only_for_accepted_id_and_known_states(self):
        status = self.base / 'status-run'
        status.write_text(f'status {RID} running\n')
        self.assertIsNone(self.call('status-run', RID))
        self.assertFalse(self.calls.exists())
        self.assertIsNotNone(self.call(*RUN))
        for bad in [('status-run', HEAD), ('status-run', RID, 'more'), ('cancel', RID), ('result', RID)]:
            self.assertIsNone(self.call(*bad))
        self.assertEqual(len(self.calls.read_text().splitlines()), 2)
        for state in 'accepted running stopping completed failed cancelled timed_out denied unknown'.split():
            reply = f'status {RID} {state}\n'.encode()
            status.write_bytes(reply)
            self.assertEqual(self.call('status-run', RID), reply)
        for bad in [f'status {RID} running\nprivate', f'status {RID} private\n', f'status {HEAD} running\n']:
            status.write_text(bad)
            self.assertIsNone(self.call('status-run', RID))
