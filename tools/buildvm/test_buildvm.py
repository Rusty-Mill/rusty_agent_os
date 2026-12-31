"""Opt-in integration test: only use the pinned, clean Workbench fixture."""
import os
from pathlib import Path
import subprocess
import sys
import unittest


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
                     'test result: ok.', 'guest process status 0']:
            self.assertIn(line, p.stdout)


if __name__ == '__main__':
    unittest.main()
