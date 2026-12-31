"""Integration checks against the pinned Rusty Attest CLI, never a stand-in."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools/flow'))


@unittest.skipUnless(os.environ.get('ATTEST_CLI'), 'set ATTEST_CLI to run Attest integration')
class LedgerTests(unittest.TestCase):
    def setUp(self):
        import ledger
        self.binary = Path(os.environ['ATTEST_CLI'])
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.open = lambda: ledger.Ledger(self.binary, self.directory)

    def test_restart_reads_original_receipt_without_appending(self):
        sink = self.open()
        facts = {'run': 1, 'result': {'checks': [True, None, '✓']}}
        receipt = sink.record('run:1', facts)
        self.assertEqual(receipt, json.loads(json.dumps(receipt)))
        self.assertEqual(receipt['op'], 'write')
        self.assertEqual(len(receipt['ids']), 2)
        sink.record('run:2', facts)
        before = sink.verify()
        self.assertTrue(before['verified'])
        self.assertEqual(self.open().record('run:1', dict(reversed(facts.items()))), receipt)
        self.assertEqual(self.open().verify(), before)

    def test_conflict_never_replaces_evidence(self):
        old = self.open().record('key', {'ok': True})
        with self.assertRaises(ValueError):
            self.open().record('key', {'ok': 1})
        self.assertEqual(old, self.open().record('key', {'ok': True}))

    def test_strict_metadata_and_key_bounds(self):
        sink = self.open()
        for key in ('', 'a' * 257, 'a/b', 'é', 'a\n'):
            with self.subTest(key=key), self.assertRaises(ValueError):
                sink.record(key, {})
        for facts in ([], {'x': {1: True}}, {'x': (1,)}, {'x': float('nan')},
                      {'x': 'é' * 32765}):
            with self.assertRaises(ValueError):
                sink.record('test', facts)
        sink.record('x' * 256, {'x': 'é' * 32764})
        self.assertTrue(sink.verify()['verified'])

    def assert_damaged(self):
        for check in (lambda: self.open().record('key', {}), lambda: self.open().verify()):
            with self.assertRaises((RuntimeError, ValueError, OSError)):
                check()

    def test_missing_receipts_do_not_reinitialize_store(self):
        self.open().record('key', {})
        (self.directory / 'receipts.json').unlink()
        self.assert_damaged()

    def test_changed_receipt_cannot_answer_replay(self):
        self.open().record('key', {})
        path = self.directory / 'receipts.json'
        data = path.read_bytes()
        path.write_bytes(data.replace(b'as_6', b'as_9'))
        self.assert_damaged()

    def test_missing_log_is_not_recreated(self):
        self.open().record('key', {})
        log = next((self.directory / 'store/log').glob('*.seg'))
        log.unlink()
        self.assert_damaged()
        self.assertFalse(log.exists())

    def test_corrupt_evidence_or_assertion(self):
        self.open().record('key', {})
        body = next((self.directory / 'store/bodies').glob('*.seg'))
        data = body.read_bytes()
        for kind in (b'urn:sha256:', b'ev_5'):
            with self.subTest(kind=kind):
                pos = data.index(kind)
                body.write_bytes(data[:pos] + b'X' + data[pos+1:])
                self.assert_damaged()

    def test_serializes_independent_clients(self):
        keys = ['one', 'two', 'one', 'two']
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda k: self.open().record(k, {}), keys))
        self.assertEqual(results[:2], results[2:])
        self.assertNotEqual(results[0], results[1])
        self.assertEqual(self.open().verify()['records'], 10)

    def test_missing_or_relative_binary(self):
        for binary in (Path('attest-cli'), self.directory / 'absent'):
            self.binary = binary
            with self.assertRaises((ValueError, OSError)):
                self.open()

    def test_requires_private_real_directory(self):
        root = self.directory
        private = root / 'data'
        private.mkdir(mode=0o700)
        link = root / 'link'
        link.symlink_to(private)
        for path in (link, root / 'missing'):
            self.directory = path
            with self.assertRaises((ValueError, OSError)):
                self.open()
        self.directory = private
        sink = self.open()
        private.chmod(0o755)
        with self.assertRaises((ValueError, OSError)):
            sink.record('key', {})

    def test_consistent_checksum_does_not_replace_receipt_validation(self):
        self.open().record('key', {})
        path = self.directory / 'receipts.json'
        data = json.loads(path.read_bytes())
        manifest = data['manifest']
        manifest['entries']['key']['receipt']['ok'] = False
        encoded = json.dumps(manifest, sort_keys=True, separators=(',', ':')).encode()
        data['checksum'] = sha256(encoded).hexdigest()
        path.write_text(json.dumps(data, sort_keys=True, separators=(',', ':')))
        self.assert_damaged()
