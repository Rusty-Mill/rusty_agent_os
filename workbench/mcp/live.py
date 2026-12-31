"""Build the real Workbench fixture and drive it through the MCP SDK."""

import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import smoke

# Reuse the daemon acceptance suite's disposable installation and cleanup.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_service
from console import serve


class Live(test_service.Service):
    def agent_file(self, agent):
        key = self.root / 'agent.key'
        with os.fdopen(os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), 'wb') as f:
            f.write(agent)
        return key

    def check_console(self, run, parent, head, checkpoint, child, output, tool, change):
        rows = serve.service(self.socket, self.key, f'events {parent} 0')
        page = serve.timeline(rows, parent, 0)
        events = [row for row in page['events'] if row.get('run') == run]
        expected = [row for row in self.events(parent) if row.get('run') == run]
        self.assertEqual(events, [{k: v for k, v in row.items() if k in serve.EVENT_FIELDS}
                                  for row in expected])
        self.assertEqual(events[0]['tool'], tool)
        self.assertEqual(events[-1]['output_revision'], output)
        rows = serve.service(self.socket, self.key, f'preview {run}')
        preview = serve.run_preview(rows, run)
        self.assertEqual((preview['parent'], preview['target'], preview['checkpoint'],
                          preview['child'], preview['output'], preview['changes']),
                         (parent, head, checkpoint, child, output, [change]))

    def test_comment(self):
        import http.client
        import json
        import secrets
        import threading

        self.install_worker()
        package = Path(test_service.__file__).resolve().parent
        approved = self.root / 'approved'
        approved.mkdir(mode=0o700)
        source = shutil.copytree(package, approved / 'wb', symlinks=True,
                                 ignore=shutil.ignore_patterns('target', '__pycache__'))
        source.chmod(0o700)
        original = (source / 'src/main.rs').read_bytes()
        self.start()
        _, wid, head, _ = self.ok('create', 'wb').split()
        key = self.agent_file(self.ok('grant-comment', wid, '60').encode())
        code = secrets.token_hex(32)
        with serve.Console(self.root, self.key, code) as gateway:
            thread = threading.Thread(target=gateway.serve_forever, args=(.02,))
            thread.start()

            def request(method, path):
                conn = http.client.HTTPConnection(gateway.host, timeout=5)
                try:
                    conn.request(method, f'/api/runs/{run}/{path}', headers={
                        'Authorization': 'Bearer ' + code, 'Origin': 'http://' + gateway.host})
                    response = conn.getresponse()
                    self.assertEqual(response.status, 200)
                    return json.load(response)
                finally:
                    conn.close()

            try:
                for decision in ['reject', 'accept']:
                    ids = asyncio.run(smoke.exercise(self.binary, self.root, key, profile='edit-comment'))
                    run, parent, checkpoint, child, output = ids
                    preview = request('GET', 'preview')
                    self.assertNotIn('independent', preview)
                    self.assertEqual(preview['added'], '// Workbench: Handles command line requests.')
                    self.check_console(run, parent, head, checkpoint, child, output,
                                       'edit-comment', 'M src/main.rs')
                    result = request('POST', f'{decision}/{head}/{output}')
                    self.assertEqual(result['state'], decision + 'ed')
                    if decision == 'reject':
                        self.assertTrue(request('GET', 'preview')['rejected'])
                    expected = original if decision == 'reject' else original.replace(
                        b'fn main()', preview['added'].encode() + b'\nfn main()')
                    self.assertEqual((self.root / 'workspaces' / wid / 'tree/src/main.rs').read_bytes(), expected)
                    self.assertEqual((source / 'src/main.rs').read_bytes(), original)
            finally:
                gateway.shutdown()
                thread.join()

    def test_usage(self):
        package = Path(test_service.__file__).resolve().parent
        install = self.root / 'bin'
        install.mkdir(mode=0o700)
        self.binary = Path(shutil.copy(self.binary, install))
        subprocess.run(['rustc', '--edition=2024', '-O', '-Cpanic=abort',
                        package / 'src/execution/worker.rs', '-o', install / 'raos-edit'],
                       check=True, timeout=30)
        approved = self.root / 'approved'
        approved.mkdir(mode=0o700)
        source = shutil.copytree(package, approved / 'wb', symlinks=True,
                                 ignore=shutil.ignore_patterns('target', '__pycache__'))
        source.chmod(0o700)
        original = (source / 'src/main.rs').read_bytes()
        usage = b'usage: raosd serve|status|stop|list PRIVATE_DIR'
        self.assertEqual(original.count(usage), 1)
        server = self.start()
        _, wid, head, _ = self.ok('create', 'wb').split()
        key = self.agent_file(self.ok('grant-usage', wid, '60').encode())
        ids = asyncio.run(smoke.exercise(self.binary, self.root, key, profile='edit-usage'))
        run, parent, checkpoint, child, output = ids
        self.assertEqual(parent, wid)
        self.check_console(run, parent, head, checkpoint, child, output,
                           'edit-usage', 'M src/main.rs')
        trees = self.root / 'workspaces'
        self.assertEqual((source / 'src/main.rs').read_bytes(), original)
        self.assertEqual((trees / wid / 'tree/src/main.rs').read_bytes(), original)
        self.assertEqual((trees / child / 'tree/src/main.rs').read_bytes(),
                         original.replace(usage, rb'Rusty Agent OS Workbench\n' + usage))
        self.ok('stop')
        server.wait(timeout=5)

    def test_stdio(self):
        server, workspace, head, agent, source = self.edit_fixture()
        key = self.agent_file(agent)

        def revoke():
            self.ok('revoke', workspace)
            self.assertEqual(self.ok('status'), 'running\n')

        ids = asyncio.run(smoke.exercise(self.binary, self.root, key, revoke))
        run, parent, checkpoint, child, output, cancelled, expired, revoked = ids
        self.assertEqual(parent, workspace)
        self.check_console(run, parent, head, checkpoint, child, output, 'edit-note', 'M note')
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
    unittest.main(defaultTest=['Live.test_stdio', 'Live.test_usage', 'Live.test_comment'], verbosity=2)
