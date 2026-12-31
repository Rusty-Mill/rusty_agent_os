"""Exercise real run correlation through the daemon and owner HTTP gateway."""
import http.client
import json
from pathlib import Path
import secrets
import sys
import threading
import unittest

import serve

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_service


class Live(test_service.Service):
    def test_run_and_publications_match_cli(self):
        _, wid, head, agent, original = self.edit_fixture()
        code = secrets.token_hex(32)
        with serve.Console(self.root, self.key, code) as gateway:
            worker = threading.Thread(target=gateway.serve_forever, args=(0.05,))
            worker.start()

            def get(path):
                with_connection = http.client.HTTPConnection('127.0.0.1', gateway.server_port, timeout=5)
                try:
                    with_connection.request('GET', path, headers={'Authorization': 'Bearer ' + code})
                    reply = with_connection.getresponse()
                    self.assertEqual(reply.status, 200, path)
                    return json.loads(reply.read())
                finally:
                    with_connection.close()

            try:
                first = get(f'/api/events/{wid}/0')
                run = self.agent(agent, 'run', wid, head, '5000').split()[1]
                self.wait_run(run, 'completed')
                _, cli_run, parent, checkpoint, child, output = self.ok('result', run).splitlines()[0].split()
                self.assertEqual((cli_run, parent), (run, wid))
                page = get(f'/api/events/{wid}/{first["next"]}')
                actual = [row for row in page['events'] if row.get('run') == run]
                expected = [row for row in self.events(wid) if row.get('run') == run]
                self.assertEqual([row['kind'] for row in actual], ['decision', 'lifecycle', 'exit', 'lifecycle'])
                self.assertEqual([row['result'] for row in actual], ['accepted', 'running', 'exited', 'succeeded'])
                self.assertEqual(actual[-1]['output_revision'], output)
                self.assertEqual(actual[-1]['output_revision'], expected[-1]['output_revision'])
                self.assertIn(child, [row['id'] for row in get('/api/workspaces')['workspaces']])
                snapshot, = [row for row in page['events'] if row['op'] == 'snapshot']
                branch, = [row for row in get(f'/api/events/{child}/0')['events'] if row['op'] == 'branch']
                self.assertEqual((snapshot.get('job_id'), snapshot['input'], snapshot['revision']),
                                 (run, head, checkpoint))
                self.assertEqual((branch.get('job_id'), branch['parent'], branch['checkpoint'], branch['output_revision']),
                                 (run, wid, checkpoint, output))
                self.assertEqual(original.read_bytes(), b'private input\n')
            finally:
                gateway.shutdown()
                worker.join(timeout=5)


if __name__ == '__main__':
    unittest.main(defaultTest='Live.test_run_and_publications_match_cli')
