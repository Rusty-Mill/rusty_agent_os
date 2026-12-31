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
    def test_owner_previews_saved_result_and_original_target_after_head_changes(self):
        old, wid, head, agent, original = self.edit_fixture()
        code = secrets.token_hex(32)
        with serve.Console(self.root, self.key, code) as gateway:
            worker = threading.Thread(target=gateway.serve_forever, args=(0.01,))
            worker.start()

            def preview(run, token=code):
                conn = http.client.HTTPConnection('127.0.0.1', gateway.server_port, timeout=5)
                try:
                    conn.request('GET', f'/api/runs/{run}/preview',
                                 headers={'Authorization': 'Bearer ' + token})
                    response = conn.getresponse()
                    body = response.read()
                    self.assertNotIn(b'private input', body)
                    return response.status, json.loads(body)
                finally:
                    conn.close()

            try:
                unknown = 'a' * 32
                self.assertEqual(preview(unknown, 'wrong'), (401, {'error': 'unauthenticated'}))
                self.assertEqual(preview(unknown), (403, {'error': 'forbidden'}))
                run = self.agent(agent, 'run', wid, head, '5000').split()[1]
                self.wait_run(run, 'completed')
                cli = self.ok('result', run).splitlines()
                _, cli_run, parent, checkpoint, child, output = cli[0].split()
                self.assertEqual((cli_run, parent), (run, wid))
                self.agent(agent, 'preview', run, denied=True)
                child_head = self.ok('inspect', child).split()[2]
                self.assertNotEqual(child_head, output)
                expected = dict(run=run, parent=wid, target=head, checkpoint=checkpoint,
                                child=child, output=output, source_head=child_head,
                                parent_head=head, child_head=child_head, changes=cli[1:])
                self.assertEqual(preview(run), (200, expected))
                self.assertEqual(self.ok('preview', run).splitlines(), [
                    f'preview {run} {wid} {checkpoint} {child} {output} {head} {child_head} {head} {child_head}',
                    *cli[1:],
                ])
                tree = self.root / 'workspaces'
                (tree / child / 'tree/note').write_bytes(b'live child change\n')
                self.assertEqual(preview(run), (200, expected))
                self.assertEqual((tree / wid / 'tree/note').read_bytes(), original.read_bytes())
                self.ok('restore', wid, head, checkpoint)
                current = self.ok('inspect', wid).split()[2]
                self.assertNotEqual(current, head)
                self.ok('restore', child, child_head, output)
                current_child = self.ok('inspect', child).split()[2]
                self.assertNotEqual(current_child, child_head)
                self.ok('stop')
                old.wait(timeout=5)
                self.start()
                self.assertEqual(preview(run), (200, expected | {
                    'parent_head': current, 'child_head': current_child,
                }))
                self.assertEqual(original.read_bytes(), b'private input\n')
                self.assertTrue(any(
                    {'private', 'op=preview', 'subject=owner', 'result=forbidden'} <= set(row.split())
                    for row in (self.root / 'events.log').read_text(encoding='ascii').splitlines()
                ))
            finally:
                gateway.shutdown()
                worker.join(timeout=5)

    def test_owner_cancel_requires_origin_and_code_and_audits_stop(self):
        _, wid, head, agent, original = self.edit_fixture()
        code = secrets.token_hex(32)
        with serve.Console(self.root, self.key, code) as gateway:
            worker = threading.Thread(target=gateway.serve_forever, args=(0.01,))
            worker.start()

            def cancel(run, *, token=code, origin=f'http://{gateway.host}', body=None):
                conn = http.client.HTTPConnection('127.0.0.1', gateway.server_port, timeout=5)
                try:
                    headers = {'Authorization': 'Bearer ' + token}
                    if origin is not None:
                        headers['Origin'] = origin
                    conn.request('POST', f'/api/runs/{run}/cancel', body=body, headers=headers)
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()

            try:
                unknown = 'a' * 32
                self.assertEqual(cancel(unknown, origin='http://other.invalid')[0], 403)
                self.assertEqual(cancel(unknown, origin=None)[0], 403)
                self.assertEqual(cancel(unknown, token='wrong')[0], 401)
                self.assertEqual(cancel(unknown, body=b'{}')[0], 400)
                self.assertEqual(cancel(unknown), (403, {'error': 'forbidden'}))
                run = self.agent(agent, 'run', wid, head, '5000').split()[1]
                self.assertEqual(cancel(run), (200, {'run': run, 'state': 'stopping'}))
                self.wait_run(run, 'cancelled')
                self.assertEqual(cancel(run), (200, {'run': run, 'state': 'cancelled'}))
                rows = [row for row in self.events(wid) if row.get('run') == run]
                stopping, = [row for row in rows if row['op'] == 'cancel']
                self.assertEqual((stopping['subject'], stopping['result']), ('owner', 'stopping'))
                self.assertEqual(rows[-1]['result'], 'cancelled')
                audit = self.root / 'events.log'
                self.assertEqual(audit.stat().st_mode & 0o777, 0o600)
                self.assertTrue(any(
                    {'private', 'op=cancel', 'subject=owner', 'result=forbidden'} <= set(row.split())
                    for row in audit.read_text(encoding='ascii').splitlines()
                ))
                self.assertEqual(len(self.ok('list').splitlines()), 1)
                self.assertEqual(original.read_bytes(), b'private input\n')
            finally:
                gateway.shutdown()
                worker.join(timeout=5)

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
    unittest.main(defaultTest=['Live.test_run_and_publications_match_cli',
                               'Live.test_owner_cancel_requires_origin_and_code_and_audits_stop',
                               'Live.test_owner_previews_saved_result_and_original_target_after_head_changes'])
