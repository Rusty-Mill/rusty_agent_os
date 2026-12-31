import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock


class Start(unittest.TestCase):
    def test_review_requires_exact_owner_consent_and_revoked_inbox(self):
        spec = importlib.util.spec_from_file_location('start', Path(__file__).resolve().parents[1] / 'tools/flow/start.py')
        start = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(start)
        for answer in ('', 'yes\n', 'BUILD\n'):
            with self.subTest(answer=answer), tempfile.TemporaryDirectory() as tmp:
                args = MagicMock(session=Path(tmp), ttl=90, allow=['src/main.rs'])
                flow, inbox, web = MagicMock(), MagicMock(), MagicMock()
                inbox.command = ['python3', 'adapter.py']
                inbox.receive.return_value = b'patchlab 1\n'
                flow.prepare.side_effect = lambda patch: inbox.close.assert_called_once()
                terminal = MagicMock()
                terminal.readline.return_value = answer
                start.run(args, terminal, flow, inbox, web)
                inbox.close.assert_called_once()
                self.assertEqual(flow.prepare.called, answer == 'BUILD\n')
                self.assertEqual(web.called, answer == 'BUILD\n')
                flow.decide.assert_not_called()

    def test_timeout_revokes_without_building(self):
        spec = importlib.util.spec_from_file_location('start', Path(__file__).resolve().parents[1] / 'tools/flow/start.py')
        start = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(start)
        flow, inbox, web = MagicMock(), MagicMock(), MagicMock()
        inbox.command = ['python3', 'adapter.py']
        inbox.receive.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            start.run(MagicMock(ttl=60), io.StringIO(), flow, inbox, web)
        inbox.close.assert_called_once()
        flow.prepare.assert_not_called()
        web.assert_not_called()


if __name__ == '__main__':
    unittest.main()
