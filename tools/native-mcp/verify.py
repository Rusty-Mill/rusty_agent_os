"""Run the existing adapter contracts against a supplied native binary."""
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'workbench/mcp'))
import adapter as reference
import live
import smoke
import test_adapter


class Native(test_adapter.Adapter):
    def invoke(self, data, code=0):
        proc = subprocess.run([adapter, self.binary, self.root, self.key], input=data,
                              capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, code)
        self.assertFalse(self.key.read_bytes().strip() in proc.stdout + proc.stderr)
        self.assertFalse(proc.stderr)
        return [json.loads(line) for line in proc.stdout.splitlines()]

    def test_escaped_duplicates(self):
        cancel = self.request('cancel', {'run_id': '1' * 32})
        invalid = [cancel.replace(b'"run_id":', br'"run\u005fid":0,"run_id":'),
                   cancel.replace(b'"name":', br'"_meta":{"a":[{"b":0,"\u0062":1}]},"name":')]
        valid = cancel.replace(b'"name":', br'"_meta":{"a":"\\\":","b":{"a":1}},"name":')
        replies = self.invoke(self.handshake + b''.join(invalid) + valid)
        self.assertEqual(len(replies), 4)
        for reply in replies[1:3]:
            self.assertEqual(reply['error']['code'], -32700)
        self.assertFalse(replies[-1]['result']['isError'])
        self.assertEqual((self.root / 'calls').read_text().splitlines(), ['scope', 'cancel ' + '1' * 32])

    def test_exact_frame_limit_and_partial_eof(self):
        ping = b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
        self.assertEqual(self.invoke(ping.rjust(65536))[0]['id'], 2)
        self.assertEqual(self.invoke(ping.rjust(65537), code=1), [])
        self.assertEqual(self.invoke(ping.rstrip(), code=1), [])

    def test_closed_envelopes_and_startup(self):
        call = self.request('scope', {})
        init, ready = self.handshake.splitlines(keepends=True)
        extra = call.replace(b'"name":', b'"task":{},"name":')
        invalid = [call.replace(b'"arguments": {}', b'"arguments": null'), extra]
        replies = self.invoke(init + call + ready + b''.join(invalid))
        self.assertIn('error', replies[1])
        for response in replies[2:]:
            self.assertTrue(response['result']['isError'])
        self.assertFalse((self.root / 'calls').exists())

    def test_identity_pinned_and_output_filtered(self):
        # A synthetic CLI replaces the key file on the first scope lookup.
        # Subsequent commands must still receive the original bytes.
        self.key.rename(self.root / 'original')
        self.key.write_bytes((self.root / 'original').read_bytes())
        self.key.chmod(0o600)
        self.binary.write_text(f'#!{sys.executable} -I\n' + r"""
import sys
from pathlib import Path
root = Path(sys.argv[2])
key = sys.stdin.buffer.read()
assert key == (root / 'original').read_bytes()
if sys.argv[1] == 'scope':
    (root / 'agent').write_bytes(b'0' * 64 + b'\n')
    print('scope', 'a' * 32, 'b' * 32, 'edit-note')
else:
    sys.stdout.buffer.write(key)
""")
        scope = self.request('scope', {})
        result = self.request('result', {'run_id': '1' * 32})
        _, first, second, reply = self.invoke(self.handshake + scope * 2 + result)
        for response in (first, second):
            self.assertFalse(response['result']['isError'])
        self.assertTrue(reply['result']['isError'])
        self.assertTrue(reply['result']['content'][0]['text'] == 'denied or unavailable')

    def test_catalog(self):
        listing = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
        for profile in ('edit-note', 'edit-usage', *reference.RUN_FIELDS):
            (self.root / 'profile').write_text(profile)
            _, reply = self.invoke(self.handshake + listing)
            self.assertEqual(reply['result']['tools'], reference.catalog(profile))


class Daemon(live.Live):
    @classmethod
    def setUpClass(cls):
        # Use an existing release build; never install on the host.
        if os.getuid() == 0:
            raise RuntimeError('Run acceptance as a non-root user')
        cls.binary = daemon

    def test_no_owner_fallback(self):
        self.start()
        # Disposable fixture owner, not a user credential.
        path = self.agent_file(self.key)
        listing = b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}\n'
        data = Native.handshake + listing + Native.request('scope', {})
        proc = subprocess.run([adapter, self.binary, self.root, path], input=data,
                              capture_output=True, timeout=10, check=True)
        self.assertFalse(self.key.strip() in proc.stdout + proc.stderr)
        _, catalog, scope = map(json.loads, proc.stdout.splitlines())
        self.assertEqual(catalog['result']['tools'], [])
        self.assertTrue(scope['result']['isError'])


if __name__ == '__main__':
    adapter = Path(sys.argv.pop(1)).resolve(strict=True)
    daemon = Path(sys.argv.pop(1)).resolve(strict=True)
    parameters = smoke.StdioServerParameters

    def native_parameters(*, command, args):
        assert args[:3] == ['-I', '-S', str(smoke.ADAPTER)]
        return parameters(command=str(adapter), args=args[3:])

    # Only replace the launch argv. Keep the SDK, pipes and all checks real.
    with patch.object(smoke, 'StdioServerParameters', native_parameters):
        cases = ('no_owner_fallback', 'stdio', 'usage', 'comment', 'pair', 'version')
        unittest.main(defaultTest=['Native', *('Daemon.test_' + c for c in cases)], verbosity=2)