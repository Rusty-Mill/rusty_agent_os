import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/flow'))
from proposal import Inbox


class CodingTask(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        base, session = root / 'base', root / 'session'
        session.mkdir(mode=0o700)
        (base / 'src').mkdir(parents=True)
        self.old = 'fn next(x: u8) -> u8 { x + 1 }'
        self.new = self.old.replace('x + 1', 'x.saturating_add(1)')
        self.path = base / 'src/main.rs'
        self.path.write_text('// unrelated private code\n' + self.old + '\n')
        self.box = Inbox(baseline=base, allow=['src/main.rs'], target='a'*32,
                         session=session, ttl=30, python_mcp=True)
        self.addCleanup(self.box.close)

    def task(self, provider='codex', old=None):
        from coding_task import CodingTask
        return CodingTask(self.box, provider, 'Avoid overflow', 'src/main.rs', old or self.old)

    def test_three_routes_expose_only_selection(self):
        for provider in ('claude','codex','hermes'):
            task = self.task(provider)
            self.assertEqual(json.loads(task.prompt)['source'], self.old)
            for forbidden in ('private code','src/main.rs',str(self.box.grant), self.box.target):
                self.assertNotIn(forbidden, task.prompt)

    def test_patch_only_no_execution_or_replay(self):
        task = self.task()
        reply = json.dumps(dict(id=json.loads(task.prompt)['id'], replacement=self.new)).encode()
        self.assertEqual(task.submit('codex', reply), 'queued for review')
        patch = self.box.receive(1)
        self.assertIn(self.new.encode(), patch)
        self.assertIn(self.old, self.path.read_text())
        with self.assertRaises(ValueError):
            task.submit('codex', reply)

    def test_untrusted_reply(self):
        task = self.task()
        valid = json.dumps(dict(id=json.loads(task.prompt)['id'], replacement=self.new)).encode()
        for provider, reply in [('hermes',valid),('codex',valid.replace(b'"id"', b'"path":"x","id"')),
                                ('codex',valid.replace(b'"id"', b'"id":"bad","id"')),
                                ('codex',b'{}'), ('codex',b' ' * 300000 + valid)]:
            with self.assertRaises(ValueError):
                task.submit(provider, reply)
        self.assertFalse((self.box.session / 'queued').exists())

    def test_stale_selection_and_response(self):
        with self.assertRaises(ValueError):
            self.task(old='missing')
        task = self.task()
        response = json.dumps(dict(id=json.loads(task.prompt)['id'], replacement=self.new)).encode()
        with self.assertRaises(ValueError):
            self.task().submit('codex', response)
        self.path.write_text('changed')
        with self.assertRaises(ValueError):
            task.submit('codex', response)
