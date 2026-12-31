"""Controlled CLI fixture; no model, network or running daemon needed."""

import asyncio
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import smoke

STUB = r'''
import os
from pathlib import Path
import sys

op, directory, *args = sys.argv[1:]
root = Path(directory)
key = sys.stdin.buffer.read()
assert key == (root / 'agent').read_bytes()
assert all(key.strip().decode() not in s for s in sys.argv + list(os.environ.values()))
with (root / 'calls').open('a') as log:
    print(op, *args, file=log)
if (root / 'revoked').exists():
    print('private failure')
    sys.exit(1)
ws, head, rid, checkpoint, child, output = (c * 32 for c in 'abcdef')
counter = root / 'counter'
pending, expired, active = (c * 32 for c in '123')
profile = root / 'profile'
tool = profile.read_text() if profile.exists() else 'edit-note'
if op == 'scope' and not args:
    print('scope', ws, head, tool)
elif op == 'run' and tool == 'edit-version' and args[:3] == [ws, head, '5000'] and args[3:] in (['--version'], ['-V']):
    print('run', rid)
elif op == 'run' and tool == 'edit-comment' and args == [ws, head, '5000', 'Handles command line requests.']:
    print('run', rid)
elif op == 'run' and tool == 'edit-pair' and args == [ws, head, '5000',
        'Handles command line requests.', 'Checks the workspace root.']:
    print('run', rid)
elif op == 'run' and args == [ws, head, '5000']:
    index = int(counter.read_text()) if counter.exists() else 0
    print('run', [rid, pending, active][index])
    counter.write_text(str(index + 1))
elif op == 'run' and args == [ws, head, '50']:
    print('run', expired)
elif op == 'status-run' and args == [rid]:
    print('status', rid, 'completed')
elif op == 'status-run' and args == [expired]:
    print('status', expired, 'timed_out')
elif op == 'status-run' and args in ([pending], [active]):
    stopped = args == [pending] and (root / 'cancelled').exists()
    print('status', args[0], 'cancelled' if stopped else 'running')
elif op == 'result' and args == [rid]:
    print('result', rid, ws, checkpoint, child, output)
    if tool == 'edit-pair':
        print('M src/config.rs')
    print('M note' if tool == 'edit-note' else 'M src/main.rs')
elif op == 'cancel' and args == [pending]:
    (root / 'cancelled').touch()
    print('status', pending, 'stopping')
else:
    print('sensitive CLI diagnostic', file=sys.stderr)
    print('not for agent')
    sys.exit(1)
'''


class Launch(unittest.TestCase):
    def test_missing_native_does_not_run_python(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ):
            os.environ.pop('RAOS_MCP', None)
            root = Path(tmp)
            with self.assertRaises(FileNotFoundError) as error:
                asyncio.run(smoke.exercise(root / 'raosd', root, root / 'grant'))
            self.assertEqual(error.exception.filename, str(root / 'raos-mcp'))


class Adapter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.key = self.root / 'agent'
        self.key.write_bytes(secrets.token_hex(32).encode() + b'\n')
        self.key.chmod(0o600)
        self.binary = self.root / 'raosd'
        self.binary.write_text(f'#!{sys.executable} -I\n' + STUB)
        self.binary.chmod(0o700)

    def invoke(self, data, code=0):
        result = subprocess.run(smoke.server_argv(self.binary, self.root, self.key),
                                input=data, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, code)
        self.assertNotIn(self.key.read_bytes().strip(), result.stdout + result.stderr)
        if not code:
            self.assertEqual(result.stderr, b'')
        return [json.loads(line) for line in result.stdout.splitlines()]

    @staticmethod
    def request(name, args):
        return json.dumps({'jsonrpc': '2.0', 'id': 'i', 'method': 'tools/call',
                           'params': {'name': name, 'arguments': args}}).encode() + b'\n'

    handshake = (b'{"jsonrpc":"2.0","id":0,"method":"initialize","params":'
                 b'{"protocolVersion":"2025-11-25","capabilities":{},'
                 b'"clientInfo":{"name":"fixture","version":"1"}}}\n'
                 b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')

    def test_closed_schema_and_allowlist(self):
        launch = dict(workspace='a' * 32, head='b' * 32, wall_ms=1)
        requests = [self.request('run', {**launch, 'wall_ms': v})
                    for v in (0, True, 1.0, '1', 5001, None, [], {})]
        requests += [self.request('run', {**launch, 'workspace': v})
                     for v in ('a' * 33, 'A' * 32, 'a' * 32 + '\n', '../', None)]
        requests += [self.request('cancel', {}), self.request('scope', {'root': '/'}),
                     self.request('promote', {}), self.request('run', []),
                     self.request('run', {**launch, 'agent': 'other'})]
        responses = self.invoke(self.handshake + b''.join(requests))[1:]
        self.assertEqual(len(responses), len(requests))
        for response in responses:
            self.assertTrue(response['result']['isError'])
        self.assertFalse((self.root / 'calls').exists())

    def test_framing_and_session_state(self):
        cancel = self.request('cancel', {'run_id': '1' * 32})
        invalid = [b'{\n', b'[]\n', b'\xff\n', cancel.replace(b'"i"', b'"i", "id":1'),
                   cancel.replace(b'"name":', b'"_meta": NaN, "name":')]
        before, init, *rest = self.invoke(cancel + self.handshake + b''.join(invalid) + cancel)
        self.assertIn('error', before)
        self.assertEqual(init['id'], 0)
        self.assertEqual(len(rest), len(invalid) + 1)
        for response in rest[:-1]:
            self.assertIn('error', response)
        self.assertFalse(rest[-1]['result']['isError'])
        self.assertEqual((self.root / 'calls').read_text(), 'scope\ncancel ' + '1' * 32 + '\n')
        self.assertEqual(self.invoke(b' ' * 65536 + cancel, code=1), [])

    def test_key_permissions_format_and_symlink(self):
        self.key.chmod(0o644)
        self.assertEqual(self.invoke(self.handshake, code=1), [])
        self.key.chmod(0o600)
        self.key.write_bytes(b'A' * 64 + b'\n')
        self.assertEqual(self.invoke(self.handshake, code=1), [])
        self.key.write_bytes(b'a' * 64 + b'\n')
        target = self.key.rename(self.root / 'target')
        self.key.symlink_to(target)
        self.assertEqual(self.invoke(self.handshake, code=1), [])

    def test_only_granted_profile_is_advertised(self):
        profile = self.root / 'profile'
        listing = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
        launch = dict(workspace='a' * 32, head='b' * 32, wall_ms=5000)
        for tool in ('edit-usage', 'edit-note', 'edit-other', 'edit-usage edit-note'):
            with self.subTest(tool=tool):
                profile.write_text(tool)
                _, catalog, scope, override = self.invoke(
                    self.handshake + listing + self.request('scope', {})
                    + self.request('run', dict(launch, tool='edit-usage')))
                tools = {item['name']: item for item in catalog['result']['tools']}
                self.assertTrue(override['result']['isError'])
                if tool in ('edit-note', 'edit-usage'):
                    self.assertEqual(set(tools), smoke.TOOLS)
                    self.assertIn(tool, tools['run']['description'])
                    self.assertEqual(scope['result']['content'][0]['text'],
                                     f"scope {launch['workspace']} {launch['head']} {tool}\n")
                else:
                    self.assertFalse(tools)
                    self.assertTrue(scope['result']['isError'])
        self.assertEqual((self.root / 'calls').read_text().splitlines(), ['scope'] * 8)

    def test_version_sdk(self):
        (self.root / 'profile').write_text('edit-version')
        for flag in ('--version', '-V'):
            ids = asyncio.run(smoke.exercise(self.binary, self.root, self.key,
                                             profile='edit-version', flag=flag))
            self.assertEqual(ids, tuple(c * 32 for c in 'cadef'))
        calls = (self.root / 'calls').read_text().splitlines()
        runs = [line for line in calls if line.startswith('run ')]
        self.assertEqual(len(runs), 6)  # foreign, stale and valid for each flag
        self.assertEqual([line.split()[-1] for line in runs], ['--version'] * 3 + ['-V'] * 3)

    def test_comment_sdk(self):
        (self.root / 'profile').write_text('edit-comment')
        ids = asyncio.run(smoke.exercise(self.binary, self.root, self.key, profile='edit-comment'))
        self.assertEqual(ids, tuple(c * 32 for c in 'cadef'))
        calls = (self.root / 'calls').read_text().splitlines()
        self.assertFalse(any('Checks the workspace root.' in line for line in calls))

    def test_pair_sdk(self):
        (self.root / 'profile').write_text('edit-pair')
        ids = asyncio.run(smoke.exercise(self.binary, self.root, self.key, profile='edit-pair'))
        self.assertEqual(ids, tuple(c * 32 for c in 'cadef'))
        calls = (self.root / 'calls').read_text().splitlines()
        # Only the foreign workspace, stale head and valid run may reach the CLI.
        self.assertEqual(sum(line.startswith('run ') for line in calls), 3)

    def test_usage_sdk(self):
        (self.root / 'profile').write_text('edit-usage')
        ids = asyncio.run(smoke.exercise(self.binary, self.root, self.key, profile='edit-usage'))
        self.assertEqual(ids, tuple(c * 32 for c in 'cadef'))
        calls = (self.root / 'calls').read_text().splitlines()
        self.assertEqual(calls.count('run ' + 'a' * 32 + ' ' + 'b' * 32 + ' 5000'), 1)

    def test_sdk(self):
        ids = asyncio.run(smoke.exercise(self.binary, self.root, self.key,
                                         (self.root / 'revoked').touch))
        self.assertEqual(ids, tuple(c * 32 for c in 'cadef123'))
        calls = (self.root / 'calls').read_text().splitlines()
        self.assertIn('run ' + '0' * 32 + ' ' + 'b' * 32 + ' 5000', calls)
        self.assertEqual(calls[-6:], ['scope'] * 6)


if __name__ == '__main__':
    unittest.main()
