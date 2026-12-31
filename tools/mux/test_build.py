"""Offline release and stdio boundary. Supply the pinned source archive."""
import os
from pathlib import Path
import subprocess as sp
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class Companion(unittest.TestCase):
    def test_invalid_archive(self):
        with tempfile.TemporaryDirectory() as stage:
            dest = Path(stage) / 'bad'
            result = sp.run(['bash', HERE / 'build.sh', __file__, dest], capture_output=True)
            self.assertIn(b'checksum mismatch', result.stderr)
            self.assertFalse((dest / 'bin/raos-mux').exists())

    @unittest.skipUnless(os.environ.get('MUX_ARCHIVE'), 'needs pinned source archive')
    def test_frozen_build_and_restart(self):
        with tempfile.TemporaryDirectory() as stage:
            dest = Path(stage) / 'build'
            sp.run(['bash', HERE / 'build.sh', os.environ['MUX_ARCHIVE'], dest], check=True)
            cmd = [dest / 'bin/raos-mux']
            pair = 'a' * 32 + ' ' + 'b' * 32
            def query(request):
                return sp.check_output(cmd, input=request + '\n', text=True, timeout=5).splitlines()
            first, second = query(f'attach {pair}\nattach {pair}')
            self.assertRegex(first, r'^ok [a-f0-9]{32} [a-f0-9]{32} 0$')
            _, client, block, _ = first.split()
            self.assertEqual(second.split()[2], block)
            self.assertNotEqual(second.split()[1], client)
            self.assertEqual(query(f'grant {pair} {client}'), ['denied'])
            self.assertNotEqual(query(f'attach {pair}')[0].split()[2], block)


if __name__ == '__main__':
    unittest.main()
