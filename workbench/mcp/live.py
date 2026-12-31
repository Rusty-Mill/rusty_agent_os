"""Build the real Workbench fixture and drive it through the MCP SDK."""

import asyncio
import os
from pathlib import Path
import sys
import unittest

import smoke

# Reuse the daemon acceptance suite's disposable installation and cleanup.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_service


class Live(test_service.Service):
    def test_stdio(self):
        server, workspace, head, agent, source = self.edit_fixture()
        key = self.root / 'agent.key'
        with os.fdopen(os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as f:
            f.write(agent)

        def revoke():
            self.ok('revoke', workspace)
            self.assertEqual(self.ok('status'), 'running\n')

        ids = asyncio.run(smoke.exercise(self.binary, self.root, key, revoke))
        run, parent, checkpoint, child, output, cancelled, expired, revoked = ids
        self.assertEqual(parent, workspace)
        self.wait_run(revoked, 'denied')
        self.agent(agent, 'scope', denied=True)
        self.assertIn(checkpoint, self.ok('history', parent).split())
        self.assertIn(output, self.ok('history', child).split())
        self.assertEqual(self.ok('result', run),
                         f'result {run} {parent} {checkpoint} {child} {output}\nM note\n')

        # No promotion: only one child was published, even after the stopped jobs.
        self.assertEqual(len(self.ok('list').splitlines()), 2)
        trees = self.root / 'workspaces'
        self.assertEqual(source.read_bytes(), b'private input\n')
        self.assertEqual((trees / parent / 'tree/note').read_bytes(), source.read_bytes())
        self.assertEqual((trees / child / 'tree/note').read_bytes(),
                         source.read_bytes() + b'edited by Workbench\n')
        self.assertEqual((trees / child / 'tree/src/data').read_bytes(), b'original\x00')

        events = self.events(parent)
        for rid, outcome in [(run, 'succeeded'), (cancelled, 'cancelled'),
                             (expired, 'timed_out'), (revoked, 'revoked')]:
            rows = [e for e in events if e.get('run') == rid]
            self.assertTrue(rows)
            self.assertEqual(rows[0]['result'], 'accepted')
            self.assertNotEqual(rows[0]['subject'], 'owner')
            self.assertEqual(rows[-1]['result'], outcome)
            if rid == run:
                self.assertEqual([e['result'] for e in rows],
                                 ['accepted', 'running', 'exited', 'succeeded'])
                self.assertEqual(rows[-1]['checkpoint'], checkpoint)
                self.assertEqual(rows[-1]['child'], child)
                self.assertEqual(rows[-1]['output_revision'], output)
            else:
                self.assertNotEqual(self.command('result', rid).returncode, 0)
            print(f'CLI events: {rid} {outcome}')
        snapshot, = [e for e in events if e.get('job_id') == run and e['op'] == 'snapshot']
        self.assertEqual((snapshot['input'], snapshot['revision']), (head, checkpoint))
        branch, = [e for e in self.events(child) if e.get('job_id') == run and e['op'] == 'branch']
        self.assertEqual((branch['parent'], branch['checkpoint'], branch['output_revision']),
                         (parent, checkpoint, output))
        self.ok('stop')
        server.wait(timeout=5)


if __name__ == '__main__':
    unittest.main(defaultTest='Live.test_stdio', verbosity=2)
