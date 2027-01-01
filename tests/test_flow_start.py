import importlib.util
import io
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch


class Start(unittest.TestCase):
    def test_review_requires_exact_owner_consent_and_revoked_inbox(self):
        spec = importlib.util.spec_from_file_location('start', Path(__file__).resolve().parents[1] / 'tools/flow/start.py')
        start = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(start)
        for answer in ('', 'yes\n', 'BUILD\n'):
            with self.subTest(answer=answer), tempfile.TemporaryDirectory() as tmp:
                args = MagicMock(session=Path(tmp), coding=None, ttl=90, allow=['src/main.rs'])
                flow, inbox, web = MagicMock(), MagicMock(), MagicMock()
                inbox.command = ['python3', 'adapter.py']
                inbox.receive.return_value = b'patchlab 1\n'
                flow.prepare.side_effect = lambda patch: inbox.close.assert_called_once()
                terminal = MagicMock()
                terminal.readline.return_value = answer
                start.run(args, terminal, flow, inbox, web)
                inbox.close.assert_called_once()
                flow.ingest.assert_called_once_with(inbox.receive.return_value)
                self.assertEqual(flow.prepare.called, answer == 'BUILD\n')
                self.assertEqual(web.called, answer == 'BUILD\n')
                flow.decide.assert_not_called()

    def test_coding_refuses_missing_kernel_before_owner_input(self):
        script = Path(__file__).resolve().parents[1] / 'tools/flow/start.py'
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cli = home / 'provider'
            cli.write_text('#!/bin/sh\ntouch "${0}.called"\n')
            cli.chmod(0o700)
            for key in ('root', 'baseline', 'assets', 'scratch'):
                (home / key).mkdir(mode=0o700)
            flags = [f'--{key}={home / key}' for key in ('root', 'baseline', 'assets', 'scratch', 'session')]
            for provider in ('codex', 'hermes', 'claude'):
                result = subprocess.run([sys.executable, '-ISB', script, *flags, '--workspace', 'a' * 32,
                                         '--allow', 'src/main.rs', '--raosd', sys.executable,
                                         '--patchlab', sys.executable, '--coding-' + provider, cli],
                                        input=b'', capture_output=True, timeout=5)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b'BuildVM preflight: kernel', result.stderr)
                self.assertFalse((home / 'session').exists())
                self.assertFalse((home / 'provider.called').exists())

    def test_missing_native_is_reported_before_owner_input(self):
        script = Path(__file__).resolve().parents[1] / 'tools/flow/start.py'
        flags = ('raosd', 'root', 'baseline', 'patchlab', 'assets', 'scratch', 'session',
                 'workspace', 'allow')
        cmd = [sys.executable, '-ISB', script, *('--' + key + '=unused' for key in flags)]
        def launch(*args):
            return subprocess.run([*cmd, *args], input=b'', env={'PATH': '/nonexistent'},
                                  capture_output=True, timeout=5).stderr
        for flag in ('--attest-cli', '--attest-dir'):
            self.assertIn(b'--attest-cli and --attest-dir', launch(flag, 'unused'))
        self.assertIn(b'raos-patch-mcp', launch())
        self.assertIn(b'unrecognized arguments', launch('--python'))
        self.assertNotIn(b'raos-patch-mcp', launch('--python-mcp'))

    def test_attest_is_private_and_separate(self):
        spec = importlib.util.spec_from_file_location('start', Path(__file__).resolve().parents[1] / 'tools/flow/start.py')
        start = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(start)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, ledger=MagicMock()) as modules:
            home = Path(tmp)
            paths = [home / name for name in ('root', 'baseline', 'scratch', 'assets', 'session')]
            for path in paths:
                path.mkdir(mode=0o700)
            evidence = home / 'attest'
            evidence.mkdir(mode=0o700)
            binary = home / 'cli'
            binary.touch(mode=0o700)
            alias = home / 'alias'
            alias.symlink_to(evidence)
            for bad in (*paths, alias, home):
                with self.assertRaises(ValueError):
                    start.open_ledger(binary, bad, paths)
            evidence.chmod(0o755)
            with self.assertRaises(ValueError):
                start.open_ledger(binary, evidence, paths)
            evidence.chmod(0o700)
            constructor = modules['ledger'].Ledger
            constructor.assert_not_called()
            self.assertIs(start.open_ledger(binary, evidence, paths), constructor.return_value)
            constructor.assert_called_once_with(binary, evidence)

    def test_timeout_revokes_without_building(self):
        spec = importlib.util.spec_from_file_location('start', Path(__file__).resolve().parents[1] / 'tools/flow/start.py')
        start = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(start)
        flow, inbox, web = MagicMock(), MagicMock(), MagicMock()
        inbox.command = ['python3', 'adapter.py']
        inbox.receive.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            start.run(MagicMock(ttl=60, coding=None), io.StringIO(), flow, inbox, web)
        inbox.close.assert_called_once()
        flow.prepare.assert_not_called()
        web.assert_not_called()


if __name__ == '__main__':
    unittest.main()
