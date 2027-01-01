"""Exercise the provider boundary with a local recorder, never a model."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import claude_dispatch

RECORDER = '''#!/usr/bin/python3 -IB
import json, os, sys, time
from pathlib import Path
base = Path(__file__).parent
with (base / 'calls').open('a') as f:
    print(json.dumps([sys.argv[1:], sys.stdin.read(), sorted(os.environ), os.getcwd(),
                      os.getpid() == os.getpgrp()]), file=f)
'''


class ClaudeDispatchTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.calls = self.base / 'calls'
        self.session = self.base / 'session'
        self.session.mkdir(mode=0o700)
        key = self.session / 'key'
        key.write_text('fake-grant\n')
        key.chmod(0o600)
        self.paths = [self.base / p for p in ('claude', 'raos-mcp', 'dispatch-bridge')]
        for path in self.paths:
            path.write_text(RECORDER)
            path.chmod(0o700)
        self.stop = threading.Event()
        self.task = 'One approved edit\n"quoted" @/local-file'

    def invoke(self):
        return claude_dispatch.invoke(*self.paths, self.session, 'writer', 'a'*32, 'b'*32,
                                    self.task, self.stop)

    def test_untrusted_launch_inputs_never_start_cli(self):
        for path in self.paths:
            with self.subTest(path=path.name):
                path.chmod(0o722)
                self.assertIs(self.invoke(), False)
                path.chmod(0o700)
        self.base.chmod(0o777)
        self.assertIs(self.invoke(), False)
        self.base.chmod(0o700)
        self.paths[1] = Path('raos-mcp')
        self.assertIs(self.invoke(), False)
        self.paths[1] = self.base / 'missing'
        self.assertIs(self.invoke(), False)
        self.assertFalse(self.calls.exists())

    def test_launch_failure_is_sanitized(self):
        self.paths[0].write_text('not an executable')
        self.assertIs(self.invoke(), False)

    def test_model_output_cannot_turn_failure_into_success(self):
        self.paths[0].write_text(RECORDER + 'print("accepted")\nsys.exit(1)\n')
        self.assertIs(self.invoke(), False)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_refuses_exposed_grant(self):
        (self.session / 'key').chmod(0o644)
        self.assertIs(self.invoke(), False)
        self.assertFalse(self.calls.exists())

    def test_stopped_before_launch(self):
        self.stop.set()
        self.assertIs(self.invoke(), False)
        self.assertFalse(self.calls.exists())

    def test_stop_kills_process_group(self):
        self.paths[0].write_text(RECORDER + """
if os.fork() == 0:
    (base / 'ready').touch()
    time.sleep(0.6)
    (base / 'escaped').touch()
    sys.exit()
time.sleep(2)
""")
        result = []
        thread = threading.Thread(target=lambda: result.append(self.invoke()))
        thread.start()
        self.addCleanup(thread.join, 3)
        ready = self.base / 'ready'
        for _ in range(200):
            if ready.exists():
                break
            time.sleep(0.01)
        self.stop.set()
        self.assertTrue(ready.exists())
        thread.join(1)
        self.assertEqual(result, [False])
        time.sleep(0.7)
        self.assertFalse((self.base / 'escaped').exists())

    def test_timeout_without_retry(self):
        self.paths[0].write_text(RECORDER + 'time.sleep(1)\n')
        with patch.object(claude_dispatch, 'TIMEOUT', 0.3):
            self.assertIs(self.invoke(), False)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)

    def test_restricted_stdin_dispatch(self):
        with patch.dict(os.environ, ANTHROPIC_API_KEY='fake', NODE_OPTIONS='fake'):
            self.assertIs(self.invoke(), True)
        [record] = self.calls.read_text().splitlines()
        args, prompt, env, cwd, leader = json.loads(record)
        self.assertTrue(leader)
        self.assertEqual(cwd, '/')
        self.assertIn('HOME', env)
        self.assertFalse(set(env) - {'HOME', 'PATH', 'LANG', 'LC_CTYPE', 'CLAUDE_CODE_DISABLE_AUTO_MEMORY',
                                     'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC', 'DISABLE_AUTOUPDATER'})
        self.assertNotIn('fake-grant', record)
        self.assertNotIn(str(self.base), prompt)
        self.assertNotIn('approved edit', str(args))
        self.assertNotIn('@/local-file', prompt)
        for word in ('writer', 'a'*32, 'b'*32, 'edit-note', '5000', 'scope', 'exactly once', 'status-run'):
            self.assertIn(word, prompt)
        self.assertEqual(json.loads(prompt.splitlines()[-1])['task'], self.task)
        for flag in ('-p', '--restricted', '--strict-mcp-config', '--disable-slash-commands',
                     '--no-session-persistence', '--no-chrome'):
            self.assertIn(flag, args)
        def value(flag):
            return args[args.index(flag) + 1]
        self.assertEqual(value('--tools'), '')
        self.assertEqual(value('--disallowedTools'), 'mcp__workbench__result,mcp__workbench__cancel')
        self.assertEqual(value('--permission-mode'), 'dontAsk')
        self.assertTrue(json.loads(value('--settings'))['disableAllHooks'])
        self.assertEqual(value('--allowedTools').split(','),
                         ['mcp__workbench__' + n for n in ('scope', 'run', 'status-run')])
        self.assertEqual(json.loads(value('--mcp-config')), {'mcpServers': {'workbench': {
            'command': str(self.paths[1]), 'args': [str(self.paths[2]), str(self.session),
                                                   str(self.session / 'key')]}}})
