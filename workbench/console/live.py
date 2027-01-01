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
    def test_owner_reject_is_durable_and_never_promotes(self):
        old, wid, head, agent, original = self.edit_fixture()
        run = self.agent(agent, 'run', wid, head, '5000').split()[1]
        self.wait_run(run, 'completed')
        _, _, _, _, child, output = self.ok('result', run).splitlines()[0].split()
        child_head = self.ok('inspect', child).split()[2]
        paths = [self.root / 'workspaces' / item / 'tree/note' for item in (wid, child)] + [original]
        before = [p.read_bytes() for p in paths]
        code = secrets.token_hex(32)
        with serve.Console(self.root, self.key, code, daemon=self.binary) as gateway:
            worker = threading.Thread(target=gateway.serve_forever, args=(0.01,))
            worker.start()

            def reject(target=head, token=code, origin=f'http://{gateway.host}'):
                conn = http.client.HTTPConnection('127.0.0.1', gateway.server_port, timeout=5)
                try:
                    conn.request('POST', f'/api/runs/{run}/reject/{target}/{output}',
                                 headers={'Authorization': 'Bearer ' + token, 'Origin': origin})
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()

            try:
                self.assertEqual(reject(origin='http://other.invalid')[0], 403)
                self.assertEqual(reject(token='wrong')[0], 401)
                self.agent(agent, 'reject', run, head, output, denied=True)
                self.assertEqual(reject(target=secrets.token_hex(16)), (409, {'error': 'stale_revision'}))
                expected = (200, {'run': run, 'state': 'rejected'})
                self.assertEqual(reject(), expected)
                self.assertEqual(self.ok('inspect', wid).split()[2], head)
                self.assertEqual(self.ok('inspect', child).split()[2], child_head)
                self.ok('stop')
                old.wait(timeout=5)
                self.start()
                self.assertEqual(reject(), expected)
                self.assertEqual(self.ok('inspect', wid).split()[2], head)
                self.assertEqual(self.ok('inspect', child).split()[2], child_head)
                for args in [('accept', run, head, output), ('promote', wid, child, output)]:
                    self.assertIn(b'forbidden', self.command(*args).stderr)
                row, = [row for row in self.events(wid) if row['op'] == 'reject']
                self.assertEqual((row['subject'], row['review_run'], row['input'], row['checkpoint'], row['result']),
                                 ('owner', run, head, output, 'rejected'))
                self.assertEqual(before, [p.read_bytes() for p in paths])
                self.assertEqual(self.ok('inspect', wid).split()[2], head)
            finally:
                gateway.shutdown()
                worker.join(timeout=5)

    def test_owner_accept_promotes_only_the_exact_preview(self):
        old, wid, head, agent, original = self.edit_fixture()
        run = self.agent(agent, 'run', wid, head, '5000').split()[1]
        self.wait_run(run, 'completed')
        _, _, _, _, child, output, target, source_head, _, _ = self.ok('preview', run).splitlines()[0].split()
        self.assertEqual(target, head)
        tree = self.root / 'workspaces'
        parent_note, child_note = (tree / item / 'tree/note' for item in (wid, child))
        before, after = parent_note.read_bytes(), child_note.read_bytes()
        self.assertNotEqual(before, after)
        code = secrets.token_hex(32)
        with serve.Console(self.root, self.key, code, daemon=self.binary) as gateway:
            worker = threading.Thread(target=gateway.serve_forever, args=(0.01,))
            worker.start()

            def accept(target=head, revision=output, *, origin=f'http://{gateway.host}', token=code, body=None):
                conn = http.client.HTTPConnection('127.0.0.1', gateway.server_port, timeout=5)
                try:
                    headers = {'Authorization': 'Bearer ' + token}
                    if origin is not None:
                        headers['Origin'] = origin
                    conn.request('POST', f'/api/runs/{run}/accept/{target}/{revision}', body=body, headers=headers)
                    response = conn.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    conn.close()

            try:
                self.assertEqual(accept(origin='http://other.invalid')[0], 403)
                self.assertEqual(accept(origin=None)[0], 403)
                self.assertEqual(accept(token='wrong')[0], 401)
                self.assertEqual(accept(body=b'{}')[0], 400)
                self.agent(agent, 'accept', run, head, output, denied=True)
                self.assertEqual(accept(target=secrets.token_hex(16)), (409, {'error': 'stale_revision'}))
                self.assertEqual(accept(revision=source_head), (409, {'error': 'stale_revision'}))
                for note, saved in [(parent_note, before), (child_note, after)]:
                    note.write_bytes(b'uncheckpointed fixture change\n')
                    self.assertEqual(accept(), (409, {'error': 'stale_revision'}))
                    self.assertEqual(note.read_bytes(), b'uncheckpointed fixture change\n')
                    self.assertEqual(self.ok('inspect', wid).split()[2], head)
                    note.write_bytes(saved)
                status, result = accept()
                new_head = self.ok('inspect', wid).split()[2]
                self.assertNotEqual(new_head, head)
                self.assertEqual((status, result), (200, dict(run=run, state='accepted', parent=wid, head=new_head)))
                self.assertIn(b'stale_revision', self.command('reject', run, head, output).stderr)
                self.assertEqual((parent_note.read_bytes(), child_note.read_bytes(), original.read_bytes()),
                                 (after, after, before))
                self.ok('stop')
                old.wait(timeout=5)
                self.start()
                self.assertEqual(accept(), (409, {'error': 'stale_revision'}))
                row, = [row for row in self.events(wid) if row['op'] == 'promote']
                self.assertEqual((row['subject'], row['review_run'], row['input'], row['checkpoint'], row['revision']),
                                 ('owner', run, head, output, new_head))
                audit = [set(row.split()) for row in (self.root / 'events.log').read_text(encoding='ascii').splitlines()]
                self.assertTrue(any({'private', 'op=accept', 'subject=owner', f'target={run}',
                                     'result=stale_revision'} <= row for row in audit))
                self.assertTrue(any({'private', 'op=accept', 'result=forbidden'} <= row and
                                    'subject=owner' not in row for row in audit))
            finally:
                gateway.shutdown()
                worker.join(timeout=5)

    def test_owner_previews_saved_result_and_original_target_after_head_changes(self):
        old, wid, head, agent, original = self.edit_fixture()
        code = secrets.token_hex(32)
        with serve.Console(self.root, self.key, code, daemon=self.binary) as gateway:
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
        with serve.Console(self.root, self.key, code, daemon=self.binary) as gateway:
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
        with serve.Console(self.root, self.key, code, daemon=self.binary) as gateway:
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
                               'Live.test_owner_reject_is_durable_and_never_promotes',
                               'Live.test_owner_accept_promotes_only_the_exact_preview',
                               'Live.test_owner_cancel_requires_origin_and_code_and_audits_stop',
                               'Live.test_owner_previews_saved_result_and_original_target_after_head_changes'])
