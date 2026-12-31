"""Private fixtures only. Nothing in a proposal is executed."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/flow'))
from proposal import Inbox
from mcp import ClientSession, StdioServerParameters, stdio_client

TARGET = 'a' * 32
PATH = 'src/main.rs'
EDIT = dict(path=PATH, old='one', new='café')
ARGS = dict(target=TARGET, edits=[EDIT])


@asynccontextmanager
async def client(box):
    exe, *args = box.command
    server = StdioServerParameters(command=exe, args=args)
    async with stdio_client(server) as streams, ClientSession(*streams) as sdk:
        await sdk.initialize()
        yield sdk


async def call(sdk, name, args, denied=False):
    reply = await sdk.call_tool(name, args)
    if getattr(reply, 'is_error', getattr(reply, 'isError', None)) != denied:
        raise AssertionError(name)
    text, = reply.content
    return text.text


class Proposal(unittest.IsolatedAsyncioTestCase):
    python_mcp = True

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / 'base'
        (self.base / 'src').mkdir(parents=True)
        (self.base / PATH).write_bytes(b'one xx aaa\r\n')
        (self.base / 'Cargo.toml').write_bytes(b'private')
        self.session = Path(tmp.name) / 'session'
        self.session.mkdir(0o700)

    def inbox(self, ttl=30, allow=None):
        box = Inbox(baseline=self.base, session=self.session, ttl=ttl,
                    allow=[PATH] if allow is None else allow, target=TARGET, python_mcp=self.python_mcp)
        self.addCleanup(box.close)
        return box

    def test_native_default_never_falls_back(self):
        with unittest.mock.patch.dict(os.environ, PATH=str(self.session)):
            with self.assertRaises(FileNotFoundError):
                Inbox(baseline=self.base, session=self.session, ttl=30,
                      allow=[PATH], target=TARGET)
        self.assertFalse(any(self.session.iterdir()))

    async def test_sdk_to_patchlab(self):
        box = self.inbox()
        if self.python_mcp:
            self.assertEqual(box.command[1], '-ISB')
        else:
            self.assertEqual(Path(box.command[0]).name, 'raos-patch-mcp')
        async with client(box) as sdk:
            self.assertEqual({t.name for t in (await sdk.list_tools()).tools},
                             {'scope', 'read', 'propose'})
            scope = json.loads(await call(sdk, 'scope', {}))
            self.assertEqual((scope['target'], scope['allow']), (TARGET, [PATH]))
            self.assertEqual(await call(sdk, 'read', dict(path=PATH, offset=1, length=2)), 'ne')
            self.assertEqual(await call(sdk, 'propose', ARGS), 'queued for review')
        self.assertEqual(box.receive(1), b'patchlab 1\nreplace src/main.rs 12 14\n'
                         b'one xx aaa\r\ncaf\xc3\xa9 xx aaa\r\n')

    async def test_changed_untargeted_file_is_terminal(self):
        box = self.inbox()
        async with client(box) as sdk:
            await call(sdk, 'propose', ARGS)
        manifest = self.base / 'Cargo.toml'
        manifest.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            box.receive(1)
        manifest.write_bytes(b'private')
        with self.assertRaises(ValueError):
            box.receive(1)

    def test_invalid_grants(self):
        for paths in ([], [PATH, PATH], ['src/../src/main.rs'], ['Cargo.toml'],
                      ['src/tests.rs'], ['/invalid'], ['src/link.rs']):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                self.inbox(allow=paths)
        self.session.chmod(0o755)
        with self.assertRaises(ValueError):
            self.inbox()

    def test_link_refused(self):
        (self.base / 'src/link.rs').symlink_to(self.base / 'Cargo.toml')
        with self.assertRaises(ValueError):
            self.inbox(allow=['src/link.rs'])

    async def test_single_winner_across_processes(self):
        box = self.inbox()
        async with client(box) as a, client(box) as b:
            replies = await asyncio.gather(*(sdk.call_tool('propose', ARGS) for sdk in (a, b)))
            self.assertCountEqual([r.content[0].text for r in replies],
                                  ['queued for review', 'denied or unavailable'])
        async with client(box) as restarted:
            await call(restarted, 'propose', ARGS, denied=True)
        self.assertTrue(box.receive(1).startswith(b'patchlab 1\n'))
        with self.assertRaises(ValueError):
            box.receive(1)

    async def test_revoke_live(self):
        box = self.inbox()
        async with client(box) as sdk:
            await call(sdk, 'read', dict(path=PATH))
            box.close()
            for name, args in [('scope', {}), ('read', dict(path=PATH)), ('propose', ARGS)]:
                await call(sdk, name, args, denied=True)
        with self.assertRaises(ValueError):
            box.receive(1)

    async def test_revoke_before_receive(self):
        box = self.inbox()
        async with client(box) as sdk:
            await call(sdk, 'propose', ARGS)
        box.close()
        with self.assertRaises(ValueError):
            box.receive(1)

    async def test_expired(self):
        box = self.inbox(ttl=1)
        async with client(box) as sdk:
            await call(sdk, 'scope', {})
            await asyncio.sleep(1.05)
            await call(sdk, 'read', dict(path=PATH), denied=True)
            await call(sdk, 'propose', ARGS, denied=True)
        with self.assertRaises(ValueError):
            box.receive(1)

    async def test_fail_closed_without_spending_grant(self):
        box = self.inbox()
        invalid = [('scope', {'extra': 0}), ('run', {}), ('accept', {}),
                   ('propose', dict(ARGS, target='0' * 32)), ('propose', dict(ARGS, extra=0)),
                   ('propose', dict(ARGS, edits=[EDIT, EDIT]))]
        for path in ('Cargo.toml', 'src/../src/main.rs', '/etc/passwd'):
            invalid.append(('read', dict(path=path)))
            invalid.append(('propose', dict(ARGS, edits=[dict(EDIT, path=path)])))
        for extra in [dict(offset=-1), dict(length=True), dict(length=1.0),
                      dict(length=16385), dict(extra=0)]:
            invalid.append(('read', dict(path=PATH, **extra)))
        for extra in [dict(extra=0), dict(old='aa'), dict(new='xx'), dict(old='ONE'),
                      dict(new=''), dict(new='one'), dict(new='a' * 32769), dict(new='\0')]:
            invalid.append(('propose', dict(ARGS, edits=[dict(EDIT, **extra)])))
        async with client(box) as sdk:
            for name, args in invalid:
                self.assertEqual(await call(sdk, name, args, denied=True), 'denied or unavailable')
            with self.assertRaises(TimeoutError):
                box.receive(0)
            await call(sdk, 'propose', ARGS)

    def test_bad_handshake_and_duplicate_edit_never_publish(self):
        box = self.inbox()
        init = dict(protocolVersion='2025-11-25', capabilities={},
                    clientInfo=dict(name='fixture', version='1'))
        def frame(method, params, **extra):
            return json.dumps(dict(jsonrpc='2.0', method=method, params=params, **extra)) + '\n'
        submit = frame('tools/call', dict(name='propose', arguments=ARGS), id=4)
        ready = frame('notifications/initialized', {})
        for data in [frame('initialize', dict(init, extra=True), id=1) + ready + submit,
                     frame('initialize', init, id=1) + frame('notifications/initialized', {'extra': 1}) + submit,
                     frame('initialize', init, id=1) + ready + frame('tools/list', {'extra': 1}, id=2),
                     frame('initialize', init, id=1) + ready + submit.replace('"old":', r'"\u006fld":"bad","old":')]:
            with self.subTest(data=data):
                proc = subprocess.run(box.command, input=data.encode(), capture_output=True, timeout=5, check=True)
                self.assertIn('error', json.loads(proc.stdout.splitlines()[-1]))
                with self.assertRaises(TimeoutError):
                    box.receive(0)

    def test_malformed_and_oversize(self):
        box = self.inbox()
        data = b'{"id":1,"id":2}\n[]\n\xff\n' + b'x' * 262145 + b'\n'
        proc = subprocess.run(box.command, input=data, capture_output=True, timeout=5)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(proc.stderr, b'')
        self.assertEqual([json.loads(line)['error']['code'] for line in proc.stdout.splitlines()],
                         [-32600] * 3 if self.python_mcp else [-32700, -32600, -32700])

    async def test_unicode_and_large_frame(self):
        (self.base / PATH).write_bytes('😃éone'.encode())
        box = self.inbox()
        async with client(box) as sdk:
            self.assertEqual(await call(sdk, 'read', dict(path=PATH, offset=1, length=1)), 'é')
            args = dict(ARGS, edits=[dict(EDIT, new='界' * 32768)])
            await call(sdk, 'propose', args)
            await call(sdk, 'scope', {}, denied=True)
            await call(sdk, 'read', dict(path=PATH), denied=True)
        self.assertTrue(box.receive(1).endswith(('😃é' + '界' * 32768).encode()))

    async def test_two_files(self):
        second = 'src/config.rs'
        (self.base / second).write_bytes(b'abc')
        box = self.inbox(allow=[PATH, second])
        args = dict(ARGS, edits=[EDIT, dict(path=second, old='b', new='x')])
        async with client(box) as sdk:
            await call(sdk, 'propose', args)
        self.assertTrue(box.receive(1).endswith(b'\r\nreplace src/config.rs 3 3\nabcaxc'))

    @unittest.skipUnless(os.getenv('FLOW_TEST_PATCHLAB'), 'set trusted FLOW_TEST_PATCHLAB')
    async def test_rust_reader(self):
        box = self.inbox()
        async with client(box) as sdk:
            await call(sdk, 'propose', ARGS)
        proposal = self.base.parent / 'proposal'
        proposal.write_bytes(box.receive(1))
        output = self.base.parent / 'output'
        subprocess.run([os.environ['FLOW_TEST_PATCHLAB'], self.base, proposal, output, PATH],
                       check=True, timeout=5)
        self.assertEqual((output / 'candidate' / PATH).read_bytes(), b'caf\xc3\xa9 xx aaa\r\n')
        self.assertEqual((self.base / PATH).read_bytes(), b'one xx aaa\r\n')


@unittest.skipUnless(os.getenv('FLOW_TEST_NATIVE'), 'set FLOW_TEST_NATIVE and trusted PATH')
class NativeProposal(Proposal):
    python_mcp = False

    async def test_stalled_bridge_is_bounded(self):
        box = self.inbox()
        slow = self.session / 'slow.py'
        slow.write_text('import time\ntime.sleep(13)\nprint("late")\n')
        box.adapter[2] = str(slow)
        async with client(box) as sdk:
            await asyncio.wait_for(call(sdk, 'scope', {}, denied=True), timeout=12)
            self.assertEqual(len((await sdk.list_tools()).tools), 3)


if __name__ == '__main__':
    unittest.main()
