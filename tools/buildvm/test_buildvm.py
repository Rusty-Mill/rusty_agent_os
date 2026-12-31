"""Opt-in integration test: only use the pinned, clean Workbench fixture."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
import hashlib
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run


class SandboxAsset(unittest.TestCase):
    def test_missing_or_changed_helper_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with self.assertRaises(FileNotFoundError):
                run.sandbox_asset(root)
            binary = root / 'raos-sandbox'
            binary.write_bytes(b'fixture')
            pin = root / 'raos-sandbox.sha256'
            pin.write_text(hashlib.sha256(b'fixture').hexdigest() + '\n')
            self.assertEqual(run.sandbox_asset(root), b'fixture')
            binary.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                run.sandbox_asset(root)


class Pilot(unittest.TestCase):
    @unittest.skipUnless(os.getenv('BUILDVM_ASSETS'), 'requires private VM assets')
    def test_disposable_build(self):
        runner = Path(__file__).with_name('run.py')
        self.assertTrue(runner.is_file(), 'no build VM runner')
        p = subprocess.run([sys.executable, '-I', runner, os.environ['BUILDVM_ASSETS'],
                            os.environ['BUILDVM_SCRATCH'], os.environ['BUILDVM_FIXTURE'], '--pilot'],
                           stdout=subprocess.PIPE, text=True, timeout=950)
        print(p.stdout)
        self.assertEqual(p.returncode, 0)
        for line in ['CapBnd: 0000000000000000', 'baseline rejected --version',
                     'proposal: raosd 0.1.0-dev', 'negative compile rejected',
                     'rusty_sandbox build NoEndpoints', 'rusty_sandbox test NoInternet',
                     'test result: ok.', 'guest process status 0']:
            self.assertIn(line, p.stdout)


if __name__ == '__main__':
    unittest.main()
