"""Regression tests for the inventory bound to a stopped recovery checkpoint."""
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

from recovery import fingerprint
import test_release_slot


class Recovery(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for name in ('daemon', 'evidence', 'first', 'second'):
            path = self.home / name
            path.mkdir(mode=0o700)
            if name in ('first', 'second'):
                (path / 'review').mkdir()
                (path / 'proposal.bin').write_bytes(b'proposal')
            else:
                (path / 'record').write_bytes(b'record')
        self.sessions = ['first', 'second']
        self.pin = 'a' * 64
        self.expected = self.digest()

    def digest(self):
        return fingerprint(self.home, self.pin, self.sessions)

    def test_checkpoint_binds_pin_session_set_and_all_trees(self):
        self.sessions.reverse()
        self.assertEqual(self.digest(), self.expected)
        self.assertNotEqual(fingerprint(self.home, 'b' * 64, self.sessions), self.expected)
        self.assertNotEqual(fingerprint(self.home, self.pin, ['first']), self.expected)
        for path in ('daemon/record', 'evidence/record', 'second/proposal.bin'):
            record = self.home / path
            data = record.read_bytes()
            record.write_bytes(data + b'!')
            self.assertNotEqual(self.digest(), self.expected)
            record.write_bytes(data)
            mode = record.stat().st_mode
            record.chmod(mode ^ 0o100)
            self.assertNotEqual(self.digest(), self.expected)
            record.chmod(mode)
        self.assertEqual(self.digest(), self.expected)

    def test_socket_exception_does_not_cover_nested_files(self):
        path = self.home / 'daemon/control.sock'
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(path))
        with self.assertRaises(ValueError):
            self.digest()
        self.assertEqual(fingerprint(self.home, self.pin, self.sessions, path), self.expected)
        (self.home / 'first/review/control.sock').symlink_to(path)
        with self.assertRaises(ValueError):
            fingerprint(self.home, self.pin, self.sessions, path)

    def test_missing_B_refused_before_installed_imports(self):
        for name in ('recovery.py', 'release_slot.py'):
            (self.home / name).write_bytes(Path(__file__).with_name(name).read_bytes())
        result = subprocess.run([sys.executable, '-IS', self.home / 'recovery.py', '--help'],
                                capture_output=True, timeout=5, env={})
        self.assertFalse((self.home / '__pycache__').exists())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'-ISB', result.stderr)

    def test_no_inbox_in_recovery_session(self):
        (self.home / 'second/inbox').mkdir()
        with self.assertRaises(ValueError):
            self.digest()

    def test_inspection_checks_exact_publication_without_writing(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        trial = parent / 'trial'
        self.home.rename(trial)
        self.home = trial
        self.assets = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.assets / 'raos-sandbox').write_bytes(b'fixture')
        self.pin = test_release_slot.Selection.release(self, b'one')
        (trial / 'fixture.tar').unlink()
        marker = trial / 'current'
        marker.write_text(self.pin + '\n')
        marker.chmod(0o600)
        saved = self.digest()

        def inspect(ok):
            result = subprocess.run([sys.executable, '-ISB', Path(__file__).with_name('recovery.py'),
                                     'inspect', parent, self.assets, self.pin, *self.sessions,
                                     '--checkpoint', saved], capture_output=True, timeout=10,
                                    stdin=subprocess.DEVNULL, env={})
            if ok:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, b'published-match\n')
            else:
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b'')

        def snapshot():
            return {p: (p.stat().st_ino, p.stat().st_mtime_ns, p.stat().st_ctime_ns)
                    for p in [parent, *parent.rglob('*')]}

        before = snapshot()
        inspect(True)
        inspect(True)
        self.assertEqual(snapshot(), before)
        hidden = parent / '.incomplete-test'
        trial.rename(hidden)
        inspect(False)
        hidden.rename(trial)
        hidden.mkdir()
        inspect(False)
        hidden.rmdir()
        alias = parent / 'elsewhere'
        trial.rename(alias)
        trial.symlink_to(alias)
        inspect(False)
        trial.unlink()
        alias.rename(trial)
        (trial / 'evidence/record').write_bytes(b'changed')
        inspect(False)
