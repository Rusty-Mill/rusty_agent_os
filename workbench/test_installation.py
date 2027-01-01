"""External install checks never execute the inspected files during verification."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest


class Installation(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = self.home / 'app'
        self.assets = self.home / 'assets'
        self.assets.mkdir()
        self.app.mkdir(mode=0o700)
        self.manifest = self.home / 'manifest.json'
        self.archive = self.home / 'coding.tar'
        self.helper = self.assets / 'raos-sandbox'
        self.helper.write_bytes(b'original')
        self.helper_pin = hashlib.sha256(b'original').hexdigest()
        self.entry = self.app / 'tools/flow/start.py'
        self.entry.parent.mkdir(parents=True)
        with tarfile.open(self.archive, 'w') as tar:
            for name in ('tools', 'tools/flow', 'tools/flow/start.py'):
                path = self.app / name
                if name.endswith('.py'):
                    path.write_bytes(b'pass')
                path.chmod(0o700 if path.is_dir() else 0o600)
                tar.add(path, arcname=name, recursive=False)

    def invoke(self, *args):
        return subprocess.run([sys.executable, '-ISB', Path(__file__).with_name('installation.py'),
                               *args], cwd=self.home, env={}, capture_output=True, timeout=8)

    def issue(self):
        result = self.invoke('create', self.archive, self.helper_pin)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.manifest.write_bytes(result.stdout)
        self.pin = hashlib.sha256(result.stdout).hexdigest()

    def check(self, mode='verify'):
        return self.invoke(mode, self.app, self.assets, self.manifest, self.pin)

    def test_replaced_file_and_manifest_cannot_authorize_execution(self):
        self.issue()
        self.assertEqual(self.check().returncode, 0)
        self.entry.write_text("open('executed', 'w').close()")
        self.assertNotEqual(self.check('start').returncode, 0)
        self.assertFalse((self.home / 'executed').exists())
        data = json.loads(self.manifest.read_bytes())
        data['files']['tools/flow/start.py'] = [self.entry.stat().st_size,
                                             hashlib.sha256(self.entry.read_bytes()).hexdigest()]
        self.manifest.write_text(json.dumps(data, sort_keys=True, separators=(',', ':')) + '\n')
        self.assertNotEqual(self.check('start').returncode, 0)
        self.assertFalse((self.home / 'executed').exists())

    def test_matching_replacement_checksum_is_not_an_independent_pin(self):
        self.issue()
        self.helper.write_bytes(b'replacement')
        (self.assets / 'raos-sandbox.sha256').write_text(hashlib.sha256(b'replacement').hexdigest() + '\n')
        self.assertNotEqual(self.check().returncode, 0)

    def test_exact_tree_and_private_modes(self):
        self.issue()
        extra = self.app / 'unlisted'
        extra.touch()
        self.assertNotEqual(self.check().returncode, 0)
        extra.unlink()
        self.entry.chmod(0o644)
        self.assertNotEqual(self.check().returncode, 0)
        self.entry.chmod(0o600)
        other = self.home / 'other'
        other.hardlink_to(self.entry)
        self.assertNotEqual(self.check().returncode, 0)
        self.entry.unlink()
        self.assertNotEqual(self.check().returncode, 0)
        self.entry.symlink_to(other)
        self.assertNotEqual(self.check().returncode, 0)

    def test_missing_external_pin_cannot_start(self):
        self.issue()
        self.pin = ''
        self.assertNotEqual(self.check().returncode, 0)
