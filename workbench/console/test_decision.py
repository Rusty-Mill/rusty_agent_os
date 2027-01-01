"""Local fake CLIs only: verify the boundary, not model behavior."""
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
import decision


class DecisionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        root = patch.object(decision, '_TEMP_ROOT', self.base.parent)
        root.start()
        self.addCleanup(root.stop)
        self.binary = self.base / 'fake'
        self.calls = self.base / 'calls'
        self.stop = threading.Event()
        self.task = 'Edit note: "π" @/private $(id)\n--dangerous'

    def fake(self, body):
        self.binary.write_text("""#!/usr/bin/python3 -IB
import json, os, sys, time
from pathlib import Path
base = Path(__file__).parent
with (base / 'calls').open('a') as out:
    print(json.dumps([sys.argv[1:], sys.stdin.read(), dict(os.environ), os.getcwd(),
                      os.listdir(), os.getpid() == os.getpgrp()]), file=out)
""" + body)
        self.binary.chmod(0o700)

    def decide(self, provider='codex'):
        return decision.decide(provider, self.binary, self.task, self.stop)

    def test_codex_text_only(self):
        self.fake('print("EDIT_NOTE")')
        with patch.dict(os.environ, RUSTY_SESSION='private-session', GRANT='private-grant'):
            self.assertTrue(self.decide())
        args, prompt, env, cwd, files, group = json.loads(self.calls.read_text())
        self.assertEqual((args[0], args[-1]), ('exec', '-'))
        for flag in ('--ephemeral', '--ignore-user-config', '--skip-git-repo-check', '--ignore-rules'):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index('--sandbox') + 1], 'read-only')
        for feature in ('shell_tool', 'unified_exec', 'plugins', 'hooks', 'multi_agent'):
            self.assertIn(('--disable', feature), list(zip(args, args[1:])))
        self.assertIn('web_search="disabled"', args)
        self.assertNotIn('private-', self.calls.read_text())
        self.assertNotIn('$(id)', str(args))
        self.assertNotIn('@', prompt)
        self.assertIn('EDIT_NOTE', prompt)
        self.assertIn('DECLINE', prompt)
        self.assertEqual(json.loads(prompt.splitlines()[-1]), self.task)
        self.assertEqual(set(env), {'HOME', 'LANG', 'PATH'})
        self.assertEqual(env['PATH'], '/usr/bin:/bin')
        self.assertTrue(group)
        self.assertEqual(files, [])
        self.assertFalse(Path(cwd).exists())

    def test_ignore_dashboard_temp_override(self):
        self.fake('print("EDIT_NOTE")')
        with patch.object(tempfile, 'tempdir', str(self.base)):
            self.assertTrue(self.decide())
        cwd = Path(json.loads(self.calls.read_text())[3])
        self.assertNotIn(self.base, cwd.parents)

    def test_hermes_explicit_empty_toolsets(self):
        self.fake('print("EDIT_NOTE", end="")')
        self.assertTrue(self.decide('hermes'))
        args, prompt, env, cwd, files, group = json.loads(self.calls.read_text())
        self.assertEqual(args[0], 'chat')
        for flag in ('--safe-mode', '--ignore-rules', '--oneshot', '--quiet'):
            self.assertIn(flag, args)
        for flag, value in (('-t', ''), ('--query-file', '-'), ('--source', 'tool'),
                            ('--provider', 'openai-codex'), ('--max-turns', '1')):
            self.assertEqual(args[args.index(flag) + 1], value)
        self.assertIn('--model', args)
        self.assertEqual(json.loads(prompt.splitlines()[-1]), self.task)
        self.assertNotIn('$(id)', str(args))
        self.assertEqual(set(env), {'HOME', 'LANG', 'PATH'})
        self.assertTrue(group)
        self.assertEqual(files, [])
        self.assertFalse(Path(cwd).exists())

    def test_only_exact_success_no_retries(self):
        for output, code in ((b'', 0), (b'DECLINE', 0), (b' EDIT_NOTE', 0),
                             (b'EDIT_NOTE\n\n', 0), (b'EDIT_NOTE\xff', 0),
                             (b'EDIT_NOTE\nDECLINE', 0), (b'EDIT_NOTE', 1)):
            with self.subTest(output=output, code=code):
                self.fake(f'os.write(1, {output!r}); sys.exit({code})')
                self.assertFalse(self.decide())
                self.assertEqual(len(self.calls.read_text().splitlines()), 1)
                self.calls.unlink()

    def test_refuse_before_spawn(self):
        self.fake('print("EDIT_NOTE")')
        self.assertFalse(self.decide('claude'))
        self.binary.chmod(0o777)
        self.assertFalse(self.decide())
        self.binary.chmod(0o700)
        self.stop.set()
        self.assertFalse(self.decide('hermes'))
        self.assertFalse(self.calls.exists())

    def test_reject_excess_without_waiting_for_eof(self):
        self.fake('os.write(1, b"EDIT_NOTE\\n" + b"x" * 1000000); time.sleep(5)')
        start = time.monotonic()
        with patch.object(decision, 'TIMEOUT', 3):
            self.assertFalse(self.decide())
        self.assertLess(time.monotonic() - start, 2)

    def test_timeout_kills_child_holding_pipe_after_leader_exit(self):
        self.fake("""if os.fork() == 0:
    time.sleep(0.8)
    (base / 'survived').touch()
""")
        with patch.object(decision, 'TIMEOUT', 0.4):
            self.assertFalse(self.decide())
        self.assertTrue(self.calls.exists())
        time.sleep(0.6)
        self.assertFalse((self.base / 'survived').exists())

    def test_stop_after_stdout_closed(self):
        self.fake('os.write(1, b"EDIT_NOTE"); os.close(1); time.sleep(4)')
        timer = threading.Timer(0.3, self.stop.set)
        self.addCleanup(timer.cancel)
        start = time.monotonic()
        timer.start()
        self.assertFalse(self.decide('hermes'))
        self.assertTrue(self.calls.exists())
        self.assertLess(time.monotonic() - start, 2)


if __name__ == '__main__':
    unittest.main()
