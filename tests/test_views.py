import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / sub) for sub in ('tools/views', 'tools/flow', 'workbench')]


class Views(unittest.TestCase):
    def test_reports_are_ordered_and_complete(self):
        import pilot
        a, b = 'a' * 64, 'b' * 64
        lines = [f'VIEW mounted a {a}', f'VIEW mounted b {b}', 'VIEW revoked a',
                 'VIEW retained b', 'VIEW closed b', 'VIEW complete']
        self.assertTrue(pilot.observed(lines, [a, b]))
        for bad in (lines[:-1], lines[::-1], lines + lines, lines[1:]):
            self.assertFalse(pilot.observed(bad, [a, b]))
        self.assertFalse(pilot.observed(lines, [b, a]))

    @unittest.skipUnless(os.getenv('VIEW_ASSETS'), 'requires disposable guest assets')
    def test_checkpoint_views(self):
        import pilot
        from ledger import Ledger
        import tempfile
        from test_service import Service
        s = Service()
        self.addCleanup(s.doCleanups)
        s.setUp()
        s.binary = Path(os.environ['VIEW_DAEMON'])
        (s.sample() / 'empty').rmdir()
        s.start()
        _, wid, head, _ = s.ok('create', 'sample').split()
        tree = s.root / 'workspaces' / wid / 'tree'
        note = tree / 'note'
        def save(text):
            note.write_bytes(text)
            return s.ok('snapshot', wid, head).split()[2]
        revisions = [save(b'first'), save(b'second')]
        note.write_bytes(b'not in either view')
        with tempfile.TemporaryDirectory() as d:
            audit = Ledger(Path(os.environ['ATTEST_CLI']), Path(d))
            receipts = pilot.run(s.binary, s.root, s.key.strip(), wid, revisions,
                                 Path(os.environ['VIEW_ASSETS']), Path(os.environ['VIEW_BINARY']),
                                 Path(os.environ['TMPDIR']), audit)
            self.assertEqual(len(receipts), 5)
            self.assertTrue(audit.verify()['verified'])
            print('Attest:', audit.verify())
        self.assertEqual(note.read_bytes(), b'not in either view')
        self.assertEqual(s.ok('inspect', wid).split()[2], head)


if __name__ == '__main__':
    unittest.main()
