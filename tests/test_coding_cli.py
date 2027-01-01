"""Exercise the owner route with a recording executable, never live credentials."""
import io
import json
import os
import subprocess
import sys
from pathlib import Path
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_coding_task as fixture
import start


class CodingCLI(unittest.TestCase):
    def setUp(self):
        fixture.CodingTask.setUp(self)
        self.home = self.box.session.parent
        self.binary = self.home / 'codex'
        self.record = self.home / 'record'
        self.args = SimpleNamespace(coding=('codex', self.binary), session=self.home,
                                    allow=['src/main.rs'], ttl=0)
        self.preflight = self.enterContext(patch.object(start, 'check_coding'))
        self.tty = io.StringIO()
        self.flow = SimpleNamespace(target=self.box.target, check_selection=lambda *_: None,
                                    ingest=self.ingest)
        self.patches = []

    def ingest(self, data, *, provider):
        self.assertEqual(provider, self.args.coding[0])
        self.assertFalse(self.box.grant.exists())
        self.patches.append(data)

    def fake(self, body):
        self.binary.write_text("""#!/usr/bin/python3 -IB
import json, os, sys, time
from pathlib import Path
record = Path(__file__).with_name('record')
""" + body)
        self.binary.chmod(0o700)

    def invoke(self, answer='SEND codex', instruction='Fix @overflow'):
        responses = iter([json.dumps(dict(instruction=instruction, source=self.old)), answer, 'NO'])

        def readline(limit):
            line = next(responses)
            if line == answer:
                self.assertFalse(self.record.exists())
                self.preview = self.tty.getvalue()
            return line + '\n'

        self.tty.readline = readline
        with patch.dict(os.environ, OWNER_SECRET='never send this'):
            start.run(self.args, self.tty, self.flow, self.box, None)

    def test_lost_prerequisite_after_send_revokes_without_exchange(self):
        self.fake("""
record.write_text('called')
print(json.dumps(dict(id=json.load(sys.stdin)['id'], replacement='fn next(x: u8) -> u8 { x.saturating_add(1) }')))
""")

        def unavailable(args):
            self.assertIn('Type SEND codex', self.preview)
            raise SystemExit('BuildVM preflight: QEMU')

        self.preflight.side_effect = unavailable
        with self.assertRaisesRegex(SystemExit, 'QEMU'):
            self.invoke()
        self.assertFalse(self.box.grant.exists())
        self.assertFalse(self.record.exists())
        self.assertEqual(self.patches, [])

    def recorded(self, provider):
        self.args.coding = (provider, self.binary)
        self.fake("""
text = sys.stdin.read()
record.write_text(json.dumps([sys.argv[1:], text, dict(os.environ), os.listdir()]))
print(json.dumps(dict(id=json.loads(text)['id'], replacement='fn next(x: u8) -> u8 { x.saturating_add(1) }')))
""")
        self.invoke('SEND ' + provider)
        flags, text, env, files = json.loads(self.record.read_text())
        self.assertIn('\n' + text + '\n', self.preview)
        self.assertNotIn('@', text)
        self.assertEqual(json.loads(text)['instruction'], 'Fix @overflow')
        self.assertNotIn('private code', text)
        self.assertNotIn('OWNER_SECRET', env)
        self.assertIn('Type SEND ' + provider, self.preview)
        self.assertIn(self.new.encode(), self.patches[0])
        self.assertEqual(files, [])
        return flags, env

    def test_exact_prompt_only(self):
        flags, env = self.recorded('codex')
        self.assertEqual(set(env), {'PATH', 'LANG', 'HOME'})
        self.assertEqual((flags[0], flags[-1]), ('exec', '-'))
        for option in ('--ephemeral', '--ignore-rules', '--ignore-user-config', 'read-only',
                       'mcp_servers={}', 'shell_tool', 'web_search="disabled"'):
            self.assertIn(option, flags)
        self.assertIn(self.new.encode(), self.patches[0])
        self.assertIn('Type BUILD', self.tty.getvalue())

    def denied(self):
        with self.assertRaises((ValueError, RuntimeError)):
            self.invoke()
        self.assertEqual(self.patches, [])
        self.assertFalse(self.box.grant.exists())
        self.assertFalse((self.box.session / 'queued').exists())

    def test_refused(self):
        self.fake('record.touch()')
        self.invoke('NO')
        self.assertFalse(self.record.exists())
        self.assertFalse(self.box.grant.exists())

    def test_nonzero_even_with_valid_json(self):
        self.fake("""
print(json.dumps(dict(id=json.load(sys.stdin)['id'], replacement='changed')))
sys.exit(1)
""")
        self.denied()

    def test_oversize_stops_before_exit(self):
        self.fake('sys.stdin.read(); record.touch(); print("x" * 300000, flush=True); time.sleep(6)')
        start_time = time.monotonic()
        self.denied()
        self.assertTrue(self.record.exists())
        self.assertLess(time.monotonic() - start_time, 3)

    def test_stalled_reader(self):
        import coding_cli
        self.old = 'x' * 32000
        self.box.close()
        self.path.write_text(self.old)
        temp = self.home / 'fresh'
        temp.mkdir(mode=0o700)
        self.box = fixture.Inbox(baseline=self.path.parents[1], allow=self.args.allow,
                                 target=self.flow.target, session=temp, ttl=30, python_mcp=True)
        self.fake('record.touch(); time.sleep(6)')
        start_time = time.monotonic()
        with patch.object(coding_cli.decision, 'TIMEOUT', 0.5):
            self.denied()
        self.assertTrue(self.record.exists())
        self.assertLess(time.monotonic() - start_time, 3)

    def test_untrusted_permissions(self):
        self.fake('record.touch()')
        self.binary.chmod(0o777)
        self.denied()
        self.assertFalse(self.record.exists())

    def test_binary_substitution_while_awaiting_owner(self):
        self.fake('record.touch()')
        original = self.tty.getvalue
        def change():
            self.binary.rename(self.home / 'original')
            self.fake('record.touch()')
            return original()
        self.tty.getvalue = change
        self.denied()
        self.assertFalse(self.record.exists())

    def test_review_scope_before_consent(self):
        self.fake('record.touch()')
        self.invoke('NO')
        self.assertIn(self.flow.target, self.preview)
        self.assertIn('src/main.rs', self.preview)
        self.assertIn('not a spending cap', self.preview)

    def test_hermes_recipient_and_upstream(self):
        flags, env = self.recorded('hermes')
        self.assertIn('openai-codex', self.preview)
        self.assertIn('gpt-6.3-astra', self.preview)
        self.assertEqual(flags[0], 'chat')
        self.assertEqual(flags[flags.index('-t') + 1], '')
        self.assertEqual(flags[flags.index('--query-file') + 1], '-')
        self.assertIn('--safe-mode', flags)
        self.assertIn('--oneshot', flags)
        self.assertEqual(set(env), {'HOME', 'LANG', 'PATH'})

    def test_claude_no_tools_or_mcp(self):
        flags, env = self.recorded('claude')
        self.assertEqual(flags[flags.index('--tools') + 1], '')
        self.assertEqual(flags[flags.index('--max-turns') + 1], '1')
        for flag in ('-p', '--safe-mode', '--strict-mcp-config', '--no-session-persistence',
                     '--disable-slash-commands', '--no-chrome'):
            self.assertIn(flag, flags)
        self.assertNotIn('--mcp-config', flags)
        self.assertEqual(env['DISABLE_AUTOUPDATER'], '1')
        self.assertEqual(env['CLAUDE_CODE_DISABLE_AUTO_MEMORY'], '1')

    def test_cannot_consent_to_hermes_with_codex_answer(self):
        self.args.coding = ('hermes', self.binary)
        self.fake('record.touch()')
        self.invoke('SEND codex')
        self.assertFalse(self.record.exists())
        self.assertFalse(self.box.grant.exists())

    def test_duplicate_cli_before_owner_key(self):
        result = subprocess.run([sys.executable, '-ISB', start.__file__,
                                 '--coding-claude', '/one', '--coding-claude', '/two'],
                                input=b'', capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b'only one coding CLI', result.stderr)
