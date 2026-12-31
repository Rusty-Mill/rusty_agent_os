"""Black-box checks from the trusted checkout, using real Cargo and raosd."""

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
ANCHOR = b'    let op = args.next().ok_or_else(usage)?;\n'
PATCH = b'''    if op == "FLAG" && args.len() == 0 {
        println!("raosd {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
'''


def fingerprint(root):
    records = []
    for path in root.rglob('*'):
        name = bytes(path.relative_to(root)) + b'\0'
        record = b'D' + name
        if path.is_file():
            data = path.read_bytes()
            record = b'F' + name + len(data).to_bytes(8, 'big') + data
        records.append((name, record))
    return hashlib.sha256(b''.join(data for _, data in sorted(records))).hexdigest()


class Verification(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        tracked = subprocess.check_output(['git', 'ls-files', '-z', '.'], cwd=HERE)
        for name in tracked.rstrip(b'\0').split(b'\0'):
            path = Path(os.fsdecode(name))
            (self.source / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HERE / path, self.source / path)
        self.child = self.root / 'child'
        shutil.copytree(self.source, self.child)
        self.main = self.child / 'src/main.rs'
        self.original = self.main.read_bytes()
        self.propose('--version')

    def propose(self, flag):
        patch = PATCH.replace(b'FLAG', flag.encode())
        self.main.write_bytes(self.original.replace(ANCHOR, ANCHOR + patch))

    def verify(self, *args, success=False, **env):
        environment = dict(os.environ, RUSTC_WRAPPER='/missing/secret', TMPDIR=str(self.root))
        environment.update(env)
        result = subprocess.run(
            [sys.executable, '-IB', HERE / 'verify_version.py', self.source, self.child, *args],
            cwd=self.root, input=b'', capture_output=True, timeout=300, env=environment,
        )
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr or result.stdout)
        self.assertEqual(result.stderr, b'')
        self.assertLess(len(result.stdout), 1024)
        self.assertEqual(result.stdout.count(b'\n'), 1)
        self.assertNotIn(b'secret', result.stdout)
        receipt = json.loads(result.stdout)
        self.assertIs(receipt['verified'], success)
        return receipt

    def test_real_binaries_for_each_choice(self):
        for flag in ('--version', '-V'):
            with self.subTest(flag=flag):
                self.propose(flag)
                expected = dict(baseline_sha256=fingerprint(self.source),
                                candidate_sha256=fingerprint(self.child))
                receipt = self.verify(flag, success=True)
                self.assertEqual(receipt, dict(expected, flag=flag, verified=True, checks={
                    'before_build': 0, 'before_selected': 1, 'before_other': 1,
                    'before_extra': 1, 'before_usage': 1, 'before_matches': True,
                    'after_build': 0, 'after_selected': 0, 'after_other': 1,
                    'after_extra': 1, 'after_usage': 1, 'after_matches': True,
                }))
                self.assertEqual(fingerprint(self.source), expected['baseline_sha256'])
                self.assertEqual(fingerprint(self.child), expected['candidate_sha256'])
                self.assertEqual(set(self.root.iterdir()), {self.source, self.child})
    def reject(self, *args, **env):
        receipt = self.verify(*args, **env)
        self.assertEqual(receipt, {'verified': False, 'checks': {}})

    def test_exact_arguments_and_patch(self):
        for args in ((), ('-V',), ('--version', 'extra'), ('--review',), ('secret',)):
            self.reject(*args)
        for flag in ('-v', '--VERSION', '--version ', '--version\n', 'secret'):
            self.propose(flag)
            self.reject(flag)
        self.propose('--version')
        good = self.main.read_bytes()
        for bad in (self.original, good.replace(b'args.len()', b'argv.len()'),
                    good.replace(b'\n', b'\r\n'), good + b'// secret'):
            self.main.write_bytes(bad)
            self.reject('--version')

    def test_reject_other_tree_changes(self):
        extra = self.child / '.cargo'
        extra.mkdir()
        self.reject('--version')
        (extra / 'config.toml').write_text('secret')
        self.reject('--version')
        shutil.rmtree(extra)
        lock = self.child / 'Cargo.lock'
        lock.write_bytes(b'x' * lock.stat().st_size)
        self.reject('--version')
        lock.unlink()
        self.reject('--version')

    def test_malformed_entries(self):
        manifest = self.child / 'Cargo.toml'
        saved = self.root / 'saved'
        manifest.rename(saved)
        manifest.symlink_to(saved)
        self.reject('--version')
        manifest.unlink()
        os.link(saved, manifest)
        self.reject('--version')
        manifest.unlink()
        os.mkfifo(manifest)
        self.reject('--version')
        manifest.unlink()
        saved.rename(manifest)
        real = self.root / 'real'
        self.child.rename(real)
        self.child.symlink_to(real)
        self.reject('--version')

    def test_unpinned_main(self):
        for tree in (self.source, self.child):
            with (tree / 'src/main.rs').open('ab') as stream:
                stream.write(b'// secret')
        self.reject('--version')

    def test_malformed_package_even_if_trees_match(self):
        for path in ('build.rs', 'src/extra.rs', 'Cargo.toml', 'Cargo.lock', 'src/config.rs'):
            for tree in (self.source, self.child):
                (tree / path).write_text('secret')
            self.reject('--version', PATH='')
            for tree in (self.source, self.child):
                (tree / path).unlink()
                if (HERE / path).exists():
                    shutil.copyfile(HERE / path, tree / path)
        for tree in (self.source, self.child):
            (tree / '.cargo').mkdir()
            (tree / '.cargo/config.toml').write_text('# secret')
        self.reject('--version', PATH='')

    def test_private_build_location(self):
        for tree in (self.source, self.child):
            self.reject('--version', TMPDIR=str(tree / 'src'))
        (self.root / '.cargo').mkdir()
        for path in ('.cargo/config', '.cargo/config.toml', 'Cargo.toml'):
            config = self.root / path
            config.write_text('secret')
            self.assertEqual(self.verify('--version')['checks'], {})
            config.unlink()


if __name__ == '__main__':
    unittest.main()
