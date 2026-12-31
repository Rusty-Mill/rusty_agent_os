"""Real Workbench and Patchlab; only the trusted VM launcher is substituted."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import selectors
import shutil
import subprocess as sp
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools/flow'))
import controller

VM = r"""
import hashlib, os, sys
from pathlib import Path
assets, scratch, package = map(Path, sys.argv[1:])
assert 'FLOW_TEST_PRIVATE' not in os.environ and not sys.stdin.read()
assert os.environ['TMPDIR'] == str(scratch) and sys.flags.isolated
files = sorted(p for p in package.rglob('*') if p.is_file())
h = hashlib.sha256()
for f in files:
    h.update(str(f.relative_to(package)).encode() + b'\0' + hashlib.sha256(f.read_bytes()).digest())
print('package sha256', h.hexdigest(), 'files', len(files))
print('UNTRUSTED guest output (not a verdict):')
print((assets / 'serial').read_text(), end='')
"""
GOOD = """    Finished `dev` profile [unoptimized] target(s) in 11.83s
cargo test --locked --offline
    Finished `test` profile [unoptimized] target(s) in 9.16s
     Running unittests src/main.rs (/tmp/test)

running 1 test
test example ... ready
ok

test result: ok. 1 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 9.08s

guest process status 0
[   36.709710] reboot: Power down

QEMU exit 0 elapsed seconds 37.84
"""


class RecordingLedger:
    def __init__(self, fail=None):
        self.events = []
        self.fail = fail

    def record(self, key, facts):
        self.events.append((key, facts))
        if facts['event'] == self.fail:
            raise RuntimeError('private ledger error')
        return {'receipt': 'private'}


class Controller(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.bin = Path(tmp.name)
        cls.daemon = cls.bin / 'debug/raosd'
        cls.lab = cls.bin / 'patchlab'
        sp.run(['cargo', 'build', '--locked', '--offline', '--manifest-path',
                ROOT / 'workbench/Cargo.toml', '--target-dir', cls.bin], check=True)
        sp.run(['rustc', '--edition=2021', ROOT / 'tools/patchlab/main.rs', '-o', cls.lab], check=True)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.root = home / 'd'
        self.base = home / 'source'
        self.session = home / 'review'
        self.assets = home / 'assets'
        scratch = home / 'scratch'
        for directory in (self.root, self.root / 'approved', self.base, self.session,
                          self.assets, scratch, self.base / 'src'):
            directory.mkdir(mode=0o700)
        for name in ('Cargo.toml', 'Cargo.lock', 'src/main.rs', 'src/config.rs'):
            (self.base / name).write_bytes(b'old')
        shutil.copytree(self.base, self.root / 'approved/demo')
        self.serial = self.assets / 'serial'
        self.serial.write_text(GOOD)
        runner = home / 'vm.py'
        runner.write_text(VM)
        self.enterContext(patch.object(controller, '_RUNNER', runner))
        self.enterContext(patch.dict(os.environ, FLOW_TEST_PRIVATE='not for VM'))
        config = self.root / 'workbench.conf'
        config.write_bytes(b'request_timeout_ms=3000\n')
        config.chmod(0o600)
        self.owner = secrets.token_hex(32).upper().encode()
        self.proc = sp.Popen([self.daemon, 'serve', self.root], stdin=sp.PIPE, stdout=sp.PIPE)
        self.addCleanup(self.stop)
        self.proc.stdin.write(self.owner + b'\n')
        self.proc.stdin.close()
        with selectors.DefaultSelector() as poll:
            poll.register(self.proc.stdout, selectors.EVENT_READ)
            self.assertTrue(poll.select(5))
            self.assertEqual(self.proc.stdout.readline(), b'ready\n')
        _, self.wid, self.head, _ = self.cli('create', 'demo').split()
        self.live = self.root / 'workspaces' / self.wid / 'tree'
        self.args = dict(raosd=self.daemon, root=self.root, owner=self.owner, workspace=self.wid,
                         baseline=self.base, allow=['src/main.rs', 'src/config.rs'], patchlab=self.lab,
                         assets=self.assets, scratch=scratch, session=self.session)
        self.proposal = b'patchlab 1\nreplace src/main.rs 3 3\noldnew'

    def stop(self):
        self.proc.kill()
        self.proc.wait(timeout=5)
        self.proc.stdout.close()

    def cli(self, op, *args):
        return sp.check_output([self.daemon, op, self.root, *args], input=self.owner + b'\n',
                               timeout=5).decode()

    def test_ingest_before_build(self):
        ledger = RecordingLedger()
        flow = controller.Flow(**self.args, ledger=ledger)
        flow.ingest(self.proposal)
        self.assertEqual(len(ledger.events), 1)
        key, facts = ledger.events[0]
        self.assertEqual(facts['event'], 'proposal')
        self.assertEqual(facts['proposal_sha256'], hashlib.sha256(self.proposal).hexdigest())
        self.assertFalse((self.session / 'output').exists())
        with self.assertRaises(ValueError):
            flow.prepare(self.proposal + b'other')
        flow.prepare(self.proposal)
        self.assertEqual([f['event'] for _, f in ledger.events].count('proposal'), 1)

    def test_failed_observation_is_bound_not_disclosed(self):
        ledger = self.args['ledger'] = RecordingLedger()
        self.serial.write_text('private guest text')
        review = self.prepare()
        self.assertEqual([f['event'] for _, f in ledger.events], ['proposal', 'build_test'])
        facts = ledger.events[-1][1]
        self.assertFalse(facts['observed'])
        self.assertEqual(facts['candidate'], review['candidate'])
        self.assertEqual(facts['review_sha256'], hashlib.sha256(
            (self.session / 'review.json').read_bytes()).hexdigest())
        for text in ('private guest text', 'src/main.rs', 'old', 'new', self.owner.decode()):
            self.assertNotIn(text, json.dumps(ledger.events))

    def test_runner_exception_recorded(self):
        ledger = self.args['ledger'] = RecordingLedger()
        with patch.object(controller.Flow, '_build', side_effect=OSError('private')):
            with self.assertRaises(RuntimeError):
                self.prepare()
        facts = ledger.events[-1][1]
        self.assertEqual(facts['event'], 'build_test')
        self.assertRegex(facts['candidate'], '^[a-f0-9]{64}$')
        self.assertFalse(facts['observed'])
        self.assertNotIn('private', json.dumps(facts))

    def test_attested_accept(self):
        ledger = self.args['ledger'] = RecordingLedger()
        review = self.prepare()
        self.assertEqual(self.flow.decide('accept', *self.ids)['state'], 'accepted')
        self.assertEqual([f['event'] for _, f in ledger.events],
                         ['proposal', 'build_test', 'decision', 'outcome'])
        self.assertEqual(len(set(key for key, _ in ledger.events)), 4)
        for key, facts in ledger.events:
            self.assertRegex(key, r'^[a-zA-Z0-9:._-]{1,256}$')
            self.assertLess(len(json.dumps(facts)), 65536)
            self.assertEqual(facts['run'], review['run'])
            self.assertEqual(facts['target'], self.head)
            self.assertEqual(facts['workspace'], self.wid)
        for _, facts in ledger.events[2:]:
            self.assertEqual(facts['candidate'], review['candidate'])
            self.assertEqual(facts['review_sha256'], ledger.events[1][1]['review_sha256'])
            self.assertEqual(facts['action'], 'accept')
        self.assertEqual(ledger.events[-1][1]['state'], 'accepted')

    def test_ledger_fault_before_review_stops_flow(self):
        for event in ('proposal', 'build_test'):
            with self.subTest(event=event):
                folder = self.session / event
                folder.mkdir(mode=0o700)
                self.args.update(session=folder, ledger=RecordingLedger(event))
                with self.assertRaisesRegex(RuntimeError, '^evidence unavailable$'):
                    self.prepare()
                with self.assertRaises(RuntimeError):
                    self.flow.preview()
                with self.assertRaises((RuntimeError, ValueError)):
                    self.flow.prepare(self.proposal)
                self.assertEqual((folder / 'output').exists(), event == 'build_test')

    def test_decision_fault_blocks_all_mutations(self):
        self.args['ledger'] = RecordingLedger('decision')
        self.prepare()
        self.assertEqual(self.flow.decide('accept', *self.ids)['state'], 'unknown')
        self.assertEqual(self.cli('history', self.wid), '')
        self.assertEqual(self.cli('list'), self.cli('inspect', self.wid))
        with self.assertRaises(RuntimeError):
            self.flow.decide('accept', *self.ids)

    def test_outcome_fault_does_not_repeat_promotion(self):
        ledger = self.args['ledger'] = RecordingLedger('outcome')
        self.prepare()
        self.assertEqual(self.flow.decide('accept', *self.ids)['state'], 'unknown')
        self.assertEqual((self.live / 'src/main.rs').read_bytes(), b'new')
        self.assertEqual(ledger.events[-1][1]['state'], 'accepted')
        self.assertEqual(len(ledger.events), 4)
        ledger.fail = None
        history = self.cli('history', self.wid)
        with patch.object(controller.sp, 'run', side_effect=AssertionError('no commands')):
            controller.reconcile_outcome(self.session, ledger)
        self.assertEqual(ledger.events[-1], ledger.events[-2])
        self.assertEqual(self.cli('history', self.wid), history)
        self.assertEqual(self.flow.preview()['state'], 'unknown')
        for name, replacement in [('outcome', b'stale'), ('proposal', b'other'),
                                  ('review.json', b'{}'), ('decision.json', b'{}')]:
            path = self.session / name
            original = path.read_bytes()
            path.write_bytes(replacement)
            with self.assertRaises(ValueError):
                controller.reconcile_outcome(self.session, ledger)
            path.write_bytes(original)
        self.assertEqual(len(ledger.events), 5)
        with self.assertRaises(RuntimeError):
            self.flow.decide('accept', *self.ids)

    def test_local_outcome_failure_is_unknown(self):
        ledger = self.args['ledger'] = RecordingLedger()
        self.prepare()
        (self.session / 'outcome').touch(mode=0o600)
        self.assertEqual(self.flow.decide('accept', *self.ids)['state'], 'unknown')
        self.assertEqual((self.live / 'src/main.rs').read_bytes(), b'new')
        self.assertEqual(ledger.events[-1][1]['event'], 'outcome')
        self.assertEqual(ledger.events[-1][1]['state'], 'unknown')
        with self.assertRaises(RuntimeError):
            self.flow.decide('accept', *self.ids)

    def test_capture_only_matching_parent(self):
        (self.live / 'Cargo.lock').write_bytes(b'bad')
        with self.assertRaises((ValueError, RuntimeError)):
            controller.Flow(**self.args)
        (self.live / 'Cargo.lock').write_bytes(b'old')
        self.session = self.session.with_name('fresh')
        self.session.mkdir(mode=0o700)
        self.args['session'] = self.session
        flow = controller.Flow(**self.args)
        self.assertEqual(flow.target, self.head)
        with self.assertRaises(RuntimeError):
            flow.preview()

    def prepare(self):
        self.flow = controller.Flow(**self.args)
        self.flow.prepare(self.proposal)
        review = self.flow.preview()
        self.ids = [review[k] for k in ('run', 'target', 'candidate')]
        return review

    def test_exact_review(self):
        self.serial.write_text('\x1b[0m\u202e\n' + GOOD)
        review = self.prepare()
        self.assertEqual(set(review), {'run', 'target', 'candidate', 'workspace', 'state',
                                       'files', 'diagnostics', 'diff', 'observed'})
        self.assertTrue(review['observed'], review['diagnostics'])
        self.assertEqual(review['state'], 'pending')
        self.assertEqual(review['workspace'], self.wid)
        self.assertEqual(review['target'], self.head)
        self.assertRegex(review['run'], '^[0-9a-f]{32}$')
        self.assertRegex(review['candidate'], '^[0-9a-f]{64}$')
        self.assertIn(review['candidate'], review['diagnostics'])
        self.assertNotIn('\x1b', review['diagnostics'])
        self.assertNotIn('\u202e', review['diagnostics'])
        self.assertIn('-old\n', review['diff'])
        self.assertIn('+new\n', review['diff'])
        self.assertEqual(review['files'], ['src/main.rs'])
        review['files'].clear()
        self.assertEqual(self.flow.preview()['files'], ['src/main.rs'])
        self.assertEqual((self.live / 'src/main.rs').read_bytes(), b'old')
        with self.assertRaises(RuntimeError):
            self.flow.prepare(self.proposal)

    def test_stale_patch_refused(self):
        flow = controller.Flow(**self.args)
        with self.assertRaises((ValueError, RuntimeError)):
            flow.prepare(self.proposal.replace(b'old', b'bad'))
        with self.assertRaises(RuntimeError):
            flow.preview()

    def test_unconvincing_output(self):
        for i, text in enumerate(('', GOOD.replace('`dev`', 'other'), GOOD.replace('1 passed', '0 passed'),
                                  GOOD.replace('0 failed', '1 failed'), GOOD.replace('status 0', 'status 1'),
                                  GOOD.split('QEMU')[0], 'error[E001]: bad\n' + GOOD,
                                  'thread panicked at main\n' + GOOD, GOOD * 2,
                                  GOOD.replace('ready\nok', 'ready'), GOOD.replace('9.16s', ''),
                                  GOOD.replace('test example', 'missing example'), 'x' * 300000 + GOOD)):
            with self.subTest(case=i):
                self.args['session'] = self.session.with_name(str(i))
                self.args['session'].mkdir(mode=0o700)
                self.serial.write_text(text)
                review = self.prepare()
                self.assertFalse(review['observed'])
                self.assertLessEqual(len(review['diagnostics']), 270000)

    def test_accept_exact_child_once(self):
        self.proposal += b'replace src/config.rs 3 4\noldmore'
        review = self.prepare()
        self.assertEqual(review['files'], ['src/config.rs', 'src/main.rs'])
        for i in range(3):
            wrong = self.ids.copy()
            wrong[i] = 'bad'
            with self.assertRaises(ValueError):
                self.flow.decide('accept', *wrong)
        answer = self.flow.decide('accept', *self.ids)
        self.assertEqual(answer, dict(review, state='accepted'))
        self.assertEqual(self.flow.preview(), answer)
        decision = json.loads((self.session / 'decision.json').read_bytes())
        self.assertEqual(decision['review_sha256'],
                         hashlib.sha256((self.session / 'review.json').read_bytes()).hexdigest())
        self.assertNotEqual(self.cli('inspect', self.wid).split()[2], self.head)
        self.assertEqual((self.live / 'src/main.rs').read_bytes(), b'new')
        self.assertEqual((self.live / 'src/config.rs').read_bytes(), b'more')
        self.assertEqual((self.base / 'src/main.rs').read_bytes(), b'old')
        self.assertEqual((self.live / 'Cargo.lock').read_bytes(), b'old')
        self.assertEqual(len(self.cli('list').splitlines()), 2)
        with self.assertRaises(RuntimeError):
            self.flow.decide('reject', *self.ids)
        for path in self.session.rglob('*'):
            self.assertFalse(path.stat().st_mode & 0o077)
            if path.is_file():
                self.assertNotIn(self.owner, path.read_bytes())

    def test_failed_build_can_only_reject(self):
        ledger = self.args['ledger'] = RecordingLedger()
        self.serial.write_text(GOOD.replace('ok.', 'FAILED.'))
        self.prepare()
        with self.assertRaises((ValueError, RuntimeError)):
            self.flow.decide('accept', *self.ids)
        self.assertEqual(self.flow.decide('reject', *self.ids)['state'], 'rejected')
        self.assertEqual(ledger.events[-2][1]['action'], 'reject')
        self.assertEqual(ledger.events[-1][1]['state'], 'rejected')
        self.assertEqual(self.cli('list'), self.cli('inspect', self.wid))
        self.assertEqual(self.cli('history', self.wid), '')
        with self.assertRaises((ValueError, RuntimeError)):
            controller.Flow(**self.args)

    def test_review_or_inputs_changed(self):
        for i, path in enumerate((self.live / 'Cargo.lock', self.base / 'Cargo.lock',
                                  'output/candidate/Cargo.lock', 'output/review.diff', 'review.json')):
            with self.subTest(path=path):
                folder = self.session.with_name(str(i))
                folder.mkdir(mode=0o700)
                self.args['session'] = folder
                self.prepare()
                file = folder / path
                old = file.read_bytes()
                file.write_bytes(old.replace(b'guest process', b'guest changed') if path == 'review.json' else b'bad')
                self.assertEqual(self.flow.decide('accept', *self.ids)['state'], 'stale')
                file.write_bytes(old)
                with self.assertRaises(RuntimeError):
                    self.flow.decide('accept', *self.ids)
        self.assertEqual(self.cli('history', self.wid), '')

    def test_changed_head_same_bytes(self):
        self.prepare()
        rev = self.cli('snapshot', self.wid, self.head).split()[2]
        self.cli('restore', self.wid, self.head, rev)
        self.assertEqual(self.flow.decide('accept', *self.ids)['state'], 'stale')
        self.assertEqual(len(self.cli('list').splitlines()), 1)

    def test_lost_promotion_response_never_retries(self):
        ledger = self.args['ledger'] = RecordingLedger()
        self.prepare()
        cli = self.flow._cli

        def lose_reply(op, *args):
            reply = cli(op, *args)
            if op == 'promote':
                raise sp.TimeoutExpired('promote', 15)
            return reply

        with patch.object(self.flow, '_cli', lose_reply):
            self.assertEqual(self.flow.decide('accept', *self.ids)['state'], 'unknown')
        self.assertEqual(ledger.events[-1][1]['event'], 'outcome')
        self.assertEqual(ledger.events[-1][1]['state'], 'unknown')
        self.assertEqual((self.live / 'src/main.rs').read_bytes(), b'new')
        with self.assertRaises(RuntimeError):
            self.flow.decide('accept', *self.ids)

    def test_session_replacement_blocks_writes(self):
        self.prepare()
        private = self.session.with_name('moved')
        self.session.rename(private)
        self.session.symlink_to(private)
        self.assertEqual(self.flow.decide('accept', *self.ids)['state'], 'unknown')
        self.assertFalse((private / 'decision.json').exists())
        self.assertEqual(self.cli('history', self.wid), '')

    def test_child_drift_after_snapshot(self):
        self.prepare()
        cli = self.flow._cli

        def drift(op, *args):
            reply = cli(op, *args)
            if op == 'snapshot' and args[0] != self.wid:
                (self.live.parent.parent / args[0] / 'tree/Cargo.lock').write_bytes(b'bad')
            return reply

        with patch.object(self.flow, '_cli', drift):
            self.assertEqual(self.flow.decide('accept', *self.ids)['state'], 'stale')
        self.assertEqual((self.live / 'src/main.rs').read_bytes(), b'old')

    def test_scratch_cannot_be_managed_tree(self):
        self.args['scratch'] = self.live
        with self.assertRaises(ValueError):
            controller.Flow(**self.args)

    def test_runner_failure_or_mismatched_envelope(self):
        for case, script in enumerate((VM + '\nsys.exit(1)', VM.replace('h.hexdigest()', "'bad'"))):
            with self.subTest(case=case):
                controller._RUNNER.write_text(script)
                self.args['session'] = self.session.with_name(str(case))
                self.args['session'].mkdir(mode=0o700)
                self.assertFalse(self.prepare()['observed'])
                with self.assertRaises(ValueError):
                    self.flow.decide('accept', *self.ids)


if __name__ == '__main__':
    unittest.main()
