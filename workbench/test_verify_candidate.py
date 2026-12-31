"""Run from the trusted checkout with python3 -IB workbench/test_verify_candidate.py."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
USAGE = b'usage: raosd serve|status|stop|list PRIVATE_DIR'
MARKED = br'Rusty Agent OS Workbench\n' + USAGE


class Verification(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        archive = subprocess.check_output(['git', 'archive', 'HEAD:workbench'], cwd=HERE.parent)
        subprocess.run(['tar', '-x'], input=archive, cwd=self.source, check=True)
        self.child = self.root / 'child'
        shutil.copytree(self.source, self.child)
        self.main = self.child / 'src/main.rs'
        self.main.write_bytes(self.main.read_bytes().replace(USAGE, MARKED))

    def verify(self, success=False, **environment):
        result = subprocess.run(
            [sys.executable, '-IB', HERE / 'verify_candidate.py', self.source, self.child],
            cwd=self.root, input=b'', capture_output=True, timeout=400,
            env=dict(os.environ, RUSTC_WRAPPER='/missing/secret', **environment),
        )
        self.assertEqual(result.stderr, b'')
        self.assertEqual(result.returncode, 0 if success else 1, result.stdout)
        self.assertLess(len(result.stdout), 1024)
        self.assertNotIn(b'secret', result.stdout)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt['verified'], success)
        return receipt

    def test_normalized_copy_passes_actual_build_tests_and_usage(self):
        for path in self.child.rglob('*'):
            path.chmod(0o700 if path.is_dir() else 0o600)
        receipt = self.verify(True)
        records = []
        for path in self.child.rglob('*'):
            name = bytes(path.relative_to(self.child)) + b'\0'
            if path.is_dir():
                records.append((name, b'D' + name))
            else:
                data = path.read_bytes()
                records.append((name, b'F' + name + len(data).to_bytes(8, 'big') + data))
        encoded = b''.join(record for _, record in sorted(records))
        self.assertEqual(receipt['candidate_sha256'], hashlib.sha256(encoded).hexdigest())
        self.assertNotEqual(receipt['candidate_sha256'], receipt['baseline_sha256'])
        self.assertEqual(receipt['checks'], {
            'before_build': 0, 'before_usage': 1, 'before_matches': True,
            'after_build': 0, 'after_usage': 1, 'after_matches': True, 'tests': 0,
        })
        self.assertEqual(set(self.root.iterdir()), {self.source, self.child})
        for tree in (self.source, self.child):
            self.assertFalse((tree / 'target').exists())
        self.assertIn(MARKED, self.main.read_bytes())
        self.assertNotIn(MARKED, (self.source / 'src/main.rs').read_bytes())

    def test_extra_config_rejected_before_build(self):
        config = self.child / '.cargo'
        config.mkdir()
        (config / 'config.toml').write_text('secret')
        self.assertEqual(self.verify()['checks'], {})

    def test_refuse_scratch_inside_input(self):
        receipt = self.verify(TMPDIR=str(self.child / 'src'), PATH='')
        self.assertNotIn('candidate_sha256', receipt)

    def test_ancestor_config_blocks_build(self):
        config = self.root / '.cargo'
        config.mkdir()
        (config / 'config.toml').write_text('secret')
        receipt = self.verify(TMPDIR=str(self.root))
        self.assertIn('candidate_sha256', receipt)
        self.assertEqual(receipt['checks'], {})

    def test_reject_missing_extra_and_modified_bytes(self):
        original = self.main.read_bytes()
        for replacement in (USAGE, MARKED.replace(br'\n', b'\n'), MARKED + b' '):
            self.main.write_bytes(original.replace(MARKED, replacement))
            self.assertEqual(self.verify()['checks'], {})
        self.main.write_bytes(original)
        other = self.child / 'Cargo.lock'
        other.write_bytes(b'x' * other.stat().st_size)
        self.assertEqual(self.verify()['checks'], {})
        other.unlink()
        self.assertEqual(self.verify()['checks'], {})
        shutil.copyfile(self.source / 'Cargo.lock', other)
        (self.child / 'empty').mkdir()
        self.assertEqual(self.verify()['checks'], {})

    def test_links_and_special_entries(self):
        other = self.child / 'Cargo.toml'
        other.rename(self.root / 'saved')
        other.symlink_to(self.root / 'saved')
        self.assertEqual(self.verify()['checks'], {})
        other.unlink()
        os.link(self.root / 'saved', other)
        self.assertEqual(self.verify()['checks'], {})
        other.unlink()
        os.mkfifo(other)
        self.assertEqual(self.verify()['checks'], {})

    def test_ambiguous_preimage(self):
        for tree in (self.source, self.child):
            with (tree / 'src/main.rs').open('ab') as stream:
                stream.write(b'// ' + USAGE)
        self.assertNotIn('candidate_sha256', self.verify())


if __name__ == '__main__':
    unittest.main()
