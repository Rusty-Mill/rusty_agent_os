import errno
import io
import json
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import test_coding_task as fixture


class Dispatch(unittest.TestCase):

    def setUp(self):
        fixture.CodingTask.setUp(self)
        self.sent = []
        self.tty = io.StringIO()
        self.tty.readline = io.StringIO('SEND codex\nNO\n').readline
        self.patches = []
        self.flow = SimpleNamespace(target=self.box.target, ingest=lambda data, provider: self.patches.append(data),
                                    check_selection=lambda base, path: None)

    def exchange(self, text):
        self.sent.append(text)
        return json.dumps(dict(id=json.loads(text)['id'], replacement=self.new)).encode()

    def dispatch(self, provider='codex', exchange=None):
        import coding_dispatch
        coding_dispatch.dispatch(self.tty, self.flow, self.box, self.box.session.parent,
                                 {provider: exchange or self.exchange}, provider,
                                 'Avoid overflow', 'src/main.rs', self.old)

    def test_competing_open_failure_cannot_revoke_winner(self):
        (self.box.session / 'coding-started').touch()
        with patch.object(Path, 'touch', side_effect=OSError(errno.EMFILE, 'full')) as create:
            with self.assertRaises((ValueError, OSError)):
                self.dispatch()
        self.assertTrue(self.box.grant.exists())
        create.assert_not_called()
        self.assertFalse(self.sent)

    def test_unknown_marker_status_preserves_grant_without_reserving(self):
        with patch.object(Path, 'lstat', side_effect=OSError(errno.EIO, 'unknown')), \
                patch.object(Path, 'touch', side_effect=OSError(errno.EMFILE, 'full')) as create:
            with self.assertRaises(OSError) as failure:
                self.dispatch()
        self.assertTrue(self.box.grant.exists())
        self.assertEqual(failure.exception.errno, errno.EIO)
        create.assert_not_called()
        self.assertFalse(self.sent)

    def test_exclusive_create_conflict_preserves_grant(self):
        with patch.object(Path, 'touch', side_effect=FileExistsError):
            with self.assertRaises(ValueError):
                self.dispatch()
        self.assertTrue(self.box.grant.exists())
        self.assertFalse(self.sent)

    def test_marker_creation_failure_revokes_without_send(self):
        with patch.object(Path, 'touch', side_effect=OSError(errno.ENOSPC, 'full')):
            with self.assertRaises(OSError) as failure:
                self.dispatch()
        self.assertEqual(failure.exception.errno, errno.ENOSPC)
        self.assertFalse(self.box.grant.exists())
        self.assertFalse(self.sent)
        self.assertFalse(self.tty.getvalue())

    def test_capacity_loss_after_consent_revokes_without_send(self):
        import coding_dispatch

        def full():
            raise SystemExit('BuildVM preflight: scratch space need 1422 MiB have 80 MiB')

        with self.assertRaisesRegex(SystemExit, 'scratch space'):
            coding_dispatch.dispatch(self.tty, self.flow, self.box, self.box.session.parent,
                                     {'codex': self.exchange}, 'codex', 'Fix', 'src/main.rs',
                                     self.old, preflight=full)
        self.assertFalse(self.sent)
        self.assertFalse(self.box.grant.exists())
        self.assertFalse(self.patches)

    def test_recheck_before_build_stops_changed_installation(self):
        import coding_dispatch
        checked = []

        def check():
            checked.append(len(self.sent))
            if self.sent:
                raise SystemExit('installation changed')

        self.tty.readline = io.StringIO('SEND codex\nBUILD\n').readline
        self.flow.prepare = lambda patch: self.fail('started build after installation change')
        with self.assertRaisesRegex(SystemExit, 'installation changed'):
            coding_dispatch.dispatch(self.tty, self.flow, self.box, self.box.session.parent,
                                     {'codex': self.exchange}, 'codex', 'Fix', 'src/main.rs',
                                     self.old, preflight=check)
        self.assertEqual(checked, [0, 1])
        self.assertFalse(self.box.grant.exists())

    def test_review_exact_outbound_text_then_stop_before_build(self):
        original = self.path.read_bytes()
        self.dispatch()
        text, = self.sent
        self.assertIn('\n' + text + '\n', self.tty.getvalue())
        self.assertEqual(set(json.loads(text)), {'id', 'instruction', 'source', 'response'})
        self.assertEqual(json.loads(text)['source'], self.old)
        for private in ('private code', 'src/main.rs', str(self.box.grant), self.box.target):
            self.assertNotIn(private, text)
        patch, = self.patches
        self.assertIn(self.new.encode(), patch)
        self.assertEqual(self.path.read_bytes(), original)
        before, _, _ = self.tty.getvalue().partition('Type BUILD')
        self.assertIn('Replace: ' + json.dumps(self.old), before)
        self.assertIn('With: ' + json.dumps(self.new), before)
        self.assertIn('BUILD', self.tty.getvalue())
        self.assertFalse(self.box.grant.exists())

    def test_changed_while_reading_consent_never_sent(self):
        def consent(limit):
            self.path.write_text('changed')
            return 'SEND codex\n'
        self.tty.readline = consent
        with self.assertRaises(ValueError):
            self.dispatch()
        self.assertEqual(self.sent, [])
        self.assertFalse(self.box.grant.exists())

    def test_second_dispatch_cannot_send_or_revoke_first(self):
        def nested(text):
            self.tty.readline = io.StringIO('SEND codex\nNO\n').readline
            with self.assertRaises(ValueError):
                self.dispatch()
            return self.exchange(text)
        self.dispatch(exchange=nested)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.patches), 1)

    def test_wrong_flow_never_sent(self):
        self.flow.target = 'b' * 32
        with self.assertRaises(ValueError):
            self.dispatch()
        self.assertEqual(self.sent, [])

    def test_live_revision_changed_before_send(self):
        def changed(base, path):
            raise ValueError('stale workspace')
        self.flow.check_selection = changed
        with self.assertRaises(ValueError):
            self.dispatch()
        self.assertEqual(self.sent, [])

    def test_wrong_recipient_consent_closes_without_sending(self):
        self.tty.readline = io.StringIO('SEND hermes\n').readline
        self.dispatch()
        self.assertEqual(self.sent, [])
        self.assertFalse(self.box.grant.exists())

    def test_timeout_has_no_retry(self):
        def timeout(text):
            self.sent.append(text)
            raise TimeoutError
        with self.assertRaises(TimeoutError):
            self.dispatch(exchange=timeout)
        with self.assertRaises(ValueError):
            self.dispatch()
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.box.grant.exists())
        self.assertEqual(self.patches, [])

    def test_duplicate_response_closes_without_queue(self):
        with self.assertRaises(ValueError):
            self.dispatch(exchange=lambda text: self.exchange(text) * 2)
        self.assertFalse(self.box.grant.exists())
        self.assertFalse((self.box.session / 'queued').exists())
