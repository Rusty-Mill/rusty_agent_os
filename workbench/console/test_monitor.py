"""Owner monitor acceptance with a real daemon and a private stdio peer."""
import os
from pathlib import Path
import secrets
import shutil
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import serve
import test_console


class MonitorTest(unittest.TestCase):
    get = test_console.ConsoleTest.get
    cli = test_console.ConsoleTest.cli
    start_daemon = test_console.ConsoleTest.start_daemon
    reap = staticmethod(test_console.ConsoleTest.reap)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.key = secrets.token_hex(32).encode() + b'\n'
        self.browser_code = secrets.token_hex(32)

    def console(self, **kwargs):
        server = serve.Console(self.root, self.key, self.browser_code, daemon=getattr(self, 'binary', None), **kwargs)
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(test_console.ConsoleTest.close_console, server, thread)

    def test_discovery_requires_owner_and_absolute_opt_in(self):
        self.console()
        self.assertEqual(self.get('/api/monitor', auth=False)[0], 401)
        self.assertEqual(self.get('/api/monitor'), (200, {'enabled': False}))
        with self.assertRaises(ValueError):
            self.console(mux=Path('raos-mux'))
        self.console(mux=self.root / 'raos-mux')
        self.assertEqual(self.get('/api/monitor'), (200, {'enabled': True}))

    def failed_run(self):
        # No sibling worker: real durable acceptance followed by failed launch.
        self.binary = Path(shutil.copy(os.environ['RAOSD'], self.root / 'raosd'))
        config = self.root / 'workbench.conf'
        config.write_text('request_timeout_ms=250\n')
        config.chmod(0o600)
        approved = self.root / 'approved'
        approved.mkdir(mode=0o700)
        sample = approved / 'example'
        sample.mkdir(mode=0o700)
        (sample / 'note').write_text('private input')
        self.start_daemon()
        _, wid, head, _ = self.cli('create', 'example').split()
        key = self.cli('grant', wid, '60').encode()
        row, = serve.service(self.root / 'control.sock', key, f'run {wid} {head} 5000', daemon=self.binary)
        run = row.split()[1]
        for _ in range(100):
            if self.cli('status-run', run).strip() == f'status {run} failed':
                return wid, run
            time.sleep(.02)
        self.fail('launch did not settle')

    def post(self, path, **headers):
        headers.setdefault('Origin', f'http://127.0.0.1:{self.port}')
        return self.get('/api/monitor/' + path, method='POST', **headers)

    def companion(self, script):
        path = self.root / 'peer'
        path.write_text('#!/usr/bin/python3 -I\nimport sys, os\n' + script)
        path.chmod(0o700)
        return path

    def test_attach_checks_actual_run_scope_and_only_displays_fixed_metadata(self):
        wid, run = self.failed_run()
        other = self.cli('create', 'example').split()[1]
        path = f'{wid}/{run}/attach'
        self.console()
        self.assertEqual(self.post(path)[0], 503)
        self.console(mux=self.companion(f"""
assert not (os.environ.keys() - {{'LC_CTYPE'}})
assert input() == 'attach {wid} {run}'
print('ok', 'a'*32, 'b'*32, 0, flush=True)
"""))
        self.assertEqual(self.post(path, auth=False)[0], 401)
        self.assertEqual(self.post(path, Origin='null')[0], 403)
        self.assertEqual(self.post(path, **{'Content-Length': '1'})[0], 400)
        self.assertEqual(self.post(path.upper())[0], 405)
        self.assertEqual(self.post(path.replace(wid, other))[0], 409)
        self.assertEqual(self.post(path), (200, dict(client='a' * 32, block='b' * 32,
                         seconds=0, leased=False, state='failed',
                         lines=['#2 decision accepted', '#3 publication committed',
                                '#4 lifecycle failed'])))

    def test_commands_require_peer_lease_and_release_without_daemon(self):
        wid, run = self.failed_run()
        prefix = f'{wid}/{run}/'
        client = 'a' * 32
        path = prefix + client + '/'
        self.console(mux=self.companion(f"""
for action, reply in [('attach', 0), ('status', 'denied'), ('grant', 30), ('poll', 27),
                      ('history', 26), ('status', 25), ('revoke', 0), ('detach', 'detached')]:
    tail = '' if action == 'attach' else ' {client}'
    assert input() == action + ' {wid} {run}' + tail
    if type(reply) is int:
        print('ok', '{client}', 'b'*32, reply, flush=True)
    else:
        print(reply, flush=True)
"""))
        code, attached = self.post(prefix + 'attach')
        self.assertEqual(code, 200)
        self.assertEqual(self.post(path + 'cancel')[0], 405)
        self.assertEqual(self.post(path + 'status')[0], 409)
        for action, seconds in [('grant', 30), ('poll', 27), ('history', 26), ('status', 25)]:
            lines = ['state: failed'] if action == 'status' else attached['lines']
            self.assertEqual(self.post(path + action),
                             (200, dict(attached, seconds=seconds, leased=True, lines=lines)))
        self.cli('stop')
        self.daemon.wait(timeout=5)
        for action in ('poll', 'grant', 'history', 'status'):
            self.assertEqual(self.post(path + action)[0], 503)
        self.assertEqual(self.post(path + 'revoke'), (200, dict(attached, state='unknown', lines=[])))
        self.assertEqual(self.post(path + 'detach'), (200, {'detached': True}))

    def test_pages_reconcile_fresh_state_without_trusting_partial_history(self):
        wid, run = '1' * 32, '2' * 32
        prefix = f'{wid}/{run}/'
        path = prefix + 'a' * 32 + '/'
        self.console(mux=self.companion("""
for line in sys.stdin:
    print('ok', 'a'*32, 'b'*32, 0 if line.startswith('attach ') else 20, flush=True)
"""))
        state = 'unknown'
        calls = []

        def query(_socket, _key, command, *, deadline, daemon):
            calls.append(command)
            if command == f'status-run {run}':
                return [f'status {run} {state}']
            offset = int(command.split()[-1])
            end = min(offset + 64, 71)
            rows = []
            for seq in range(offset + 1, end + 1):
                fact = 'verification result=verified'
                if seq == 1:
                    fact = 'decision result=accepted'
                rows.append(f'workspace={wid} seq={seq} time_ms=1 request_id=x subject=private '
                            f'grant=secret op=start target={wid} run={run} kind={fact}')
            return [*rows, f'next {end}']

        with patch.object(serve, 'service', query):
            with patch.object(serve.monitor, 'MAX_PAGES', 1):
                self.assertEqual(self.post(prefix + 'attach')[0], 503)
            calls.clear()
            for suffix, count in [('attach', 12), ('a' * 32 + '/history', 40), ('a' * 32 + '/poll', 12)]:
                code, view = self.post(prefix + suffix)
                self.assertEqual(code, 200)
                self.assertEqual(view['state'], state)
                self.assertEqual(view['lines'], [f'#{i} verification verified' for i in range(72 - count, 72)])
                state = 'completed'
            self.assertEqual(calls, [f'events {wid} 0', f'events {wid} 64', f'status-run {run}'] * 3)
            state = 'private'
            self.assertEqual(self.post(path + 'poll'), (503, {'error': 'unavailable'}))

    def test_broken_peer_is_retired_without_command_replay(self):
        wid, run = self.failed_run()
        prefix = f'{wid}/{run}/'
        path = prefix + 'a' * 32 + '/'
        for fault in ("sys.exit()", "print('private' * 200, flush=True)",
                      "print('ok', 'b'*32, 'b'*32, 30, flush=True)",
                      "print('ok', 'a'*32, 'b'*32, 31, flush=True)",
                      "import time; time.sleep(20)"):
            with self.subTest(fault=fault):
                peer = self.companion(f"""
assert input() == 'attach {wid} {run}'
print('ok', 'a'*32, 'b'*32, 0, flush=True)
assert input() == 'grant {wid} {run} ' + 'a'*32
{fault}
for line in sys.stdin:
    print('ok', 'a'*32, 'b'*32, 30, flush=True)
""")
                self.console(mux=peer)
                self.assertEqual(self.post(prefix + 'attach')[0], 200)
                self.assertEqual(self.post(path + 'grant'), (503, {'error': 'unavailable'}))
                self.assertEqual(self.post(path + 'poll')[0], 409)
                self.assertEqual(self.post(prefix + 'attach')[1]['leased'], False)

    def test_fragmented_lines_are_framed_and_grant_on_attach_is_rejected(self):
        wid, run = self.failed_run()
        path = f'{wid}/{run}/attach'
        self.console(mux=self.companion("""
import time
input()
print('ok', end=' ', flush=True)
time.sleep(.05)
print('a'*32, 'b'*32, 0, flush=True)
input()
print('ok', 'a'*32, 'b'*32, 30, flush=True)
"""))
        self.assertEqual(self.post(path)[0], 200)
        self.assertEqual(self.post(path)[0], 503)


if __name__ == '__main__':
    unittest.main()
