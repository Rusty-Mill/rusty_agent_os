"""Dashboard acceptance. Set RAOSD and ATTEST_CLI to trusted absolute binaries."""
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / 'tools/flow')]
import test_console
from ledger import Ledger


class DashboardTest(unittest.TestCase):
    cli = test_console.ConsoleTest.cli
    start_daemon = test_console.ConsoleTest.start_daemon
    reap = staticmethod(test_console.ConsoleTest.reap)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root, self.state, evidence = [base / s for s in ('service', 'dashboard', 'evidence')]
        for directory in (self.root, self.state, evidence):
            directory.mkdir(mode=0o700)
        self.binary = Path(os.environ['RAOSD'])
        self.key = secrets.token_hex(32).encode() + b'\n'
        self.ledger = Ledger(Path(os.environ['ATTEST_CLI']), evidence)

    def open(self):
        from control import Dashboard
        return Dashboard(self.binary, self.root, self.key, self.state, self.ledger)

    def test_private_profiles_survive_restart(self):
        dashboard = self.open()
        self.assertEqual(dashboard.action(['register', 'Ada_1']), {'ok': True})
        for name in ('Ada_1', '1a', 'a\n', 'a/b', 'é', 'x'*25, ''):
            with self.assertRaises(ValueError):
                dashboard.action(['register', name])
        self.assertEqual(self.open().snapshot(), dict(enabled=True, recent=[],
                         agents=[dict(name='Ada_1', workspace=None, seconds=0)],
                         evidence=dict(state='empty', records=0)))
        path, = self.state.iterdir()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.key.strip(), path.read_bytes())
        path.write_text('{}')
        with self.assertRaises(ValueError):
            self.open()
        path.unlink()
        path.symlink_to(self.root / 'missing')
        with self.assertRaises((ValueError, OSError)):
            self.open()

    def test_external_labels_are_private_persistent_and_inert(self):
        d = self.open()
        profile = dict(provider='claude', name='Reader_1')
        wid = 'a'*32
        with patch('serve.service', side_effect=AssertionError):
            self.assertEqual(d.action(['external', 'claude', 'Reader_1']), {'ok': True})
            self.assertEqual(d.snapshot()['agents'], [])
            self.assertEqual(d.snapshot()['external'], [profile])
            path, = self.state.iterdir()
            self.assertNotEqual(path.name, 'profiles.json')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(json.loads(path.read_bytes()), [profile])
            d = self.open()
            self.assertEqual(d.snapshot()['external'], [profile])
            for args in (['grant', 'Reader_1', wid], ['run', 'Reader_1', wid, wid],
                         ['forget', 'codex', 'Reader_1'], ['forget', 'claude', 'reader_1']):
                with self.assertRaises(ValueError):
                    d.action(args)
            self.assertEqual(d.action(['forget', 'claude', 'Reader_1']), {'ok': True})
            self.assertEqual(self.open().snapshot().get('external', []), [])

    def test_legacy_case_variants_remain_distinct_on_upgrade(self):
        path = self.state / 'profiles.json'
        path.write_bytes(b'{"names": ["Ada", "ada"], "recent": []}')
        path.chmod(0o600)
        d = self.open()
        for args in (['register', 'ADA'], ['external', 'mcp', 'ADA']):
            with self.assertRaises(ValueError):
                d.action(args)
        d.action(['external', 'mcp', 'Peer'])
        self.assertEqual([x['name'] for x in self.open().snapshot()['agents']], ['Ada', 'ada'])
        path.write_bytes(b'{"names": ["Ada", "Ada"], "recent": []}')
        with self.assertRaises(ValueError):
            self.open()

    def test_external_registry_limits_and_namespace(self):
        d = self.open()
        d.action(['register', 'Ada'])
        for args in (['register', 'ada'], ['external', 'mcp', 'ADA'],
                     ['external', 'MCP', 'A'], ['external', 'custom', 'A'],
                     ['external', 'mcp', '1'], ['external', 'mcp', 'A', 'extra']):
            with self.assertRaises(ValueError, msg=args):
                d.action(args)
        for i in range(32):
            d.action(['external', 'hermes', f'Agent{i}'])
        d = self.open()
        for args in (['register', 'AGENT0'], ['external', 'mcp', 'Extra']):
            with self.assertRaises(ValueError):
                d.action(args)
        d.action(['forget', 'hermes', 'Agent1'])
        with self.assertRaises(ValueError):
            d.action(['external', 'codex', 'agent0'])
        d.action(['register', 'agent1'])
        d.action(['external', 'codex', 'Extra'])
        self.assertEqual(len(self.open().snapshot()['external']), 32)

    def test_invalid_external_file_refused(self):
        self.open().action(['register', 'Ada'])
        path = self.state / 'external.json'
        path.touch(mode=0o600)
        row = dict(name='A', provider='mcp')
        for data in ({}, [None], [dict(row, provider='Mcp')], [dict(row, name='ada')],
                     [dict(row, name='a/b')], [dict(row, command='extra')],
                     [row, dict(row, name='a')], [dict(row, name=f'A{i}') for i in range(33)]):
            path.write_text(json.dumps(data, sort_keys=True))
            with self.assertRaises(ValueError, msg=data):
                self.open()
        path.write_text('[]')
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            self.open()
        path.unlink()
        path.symlink_to(self.root / 'missing')
        with self.assertRaises((ValueError, OSError)):
            self.open()

    def test_failed_external_updates_keep_local_grant_revocable(self):
        d, wid, _ = self.workspace()
        d.action(['grant', 'Ada', wid])
        d.action(['external', 'mcp', 'Peer'])
        with patch('control.os.replace', side_effect=OSError), self.assertRaises(OSError):
            d.action(['forget', 'mcp', 'Peer'])
        expected = [dict(name='Peer', provider='mcp')]
        self.assertEqual(d.snapshot()['external'], expected)
        self.assertEqual(self.open().snapshot()['external'], expected)
        self.assertEqual(len(list(self.state.iterdir())), 2)
        path = self.state / 'external.json'
        path.write_text('{}')
        with self.assertRaises(ValueError):
            d.action(['external', 'codex', 'New'])
        self.assertEqual(path.read_text(), '{}')
        self.assertEqual(d.action(['revoke', 'Ada', wid]), {'ok': True})

    def workspace(self):
        approved = self.root / 'approved'
        approved.mkdir(mode=0o700)
        sample = approved / 'example'
        sample.mkdir(mode=0o700)
        (sample / 'note').write_text('private input')
        config = self.root / 'workbench.conf'
        config.write_text('request_timeout_ms=500\n')
        config.chmod(0o600)
        self.start_daemon()
        _, wid, head, _ = self.cli('create', 'example').split()
        dashboard = self.open()
        dashboard.action(['register', 'Ada'])
        return dashboard, wid, head

    def test_dispatch_routes_only_exact_enabled_pairs(self):
        d, wid, head = self.workspace()
        for provider in ('claude', 'codex', 'hermes', 'mcp'):
            d.action(['external', provider, provider.title()])
        calls = []
        def invoke(path, mcp, bridge, session, name, *args):
            calls.append((path, name))
        with self.assertRaises(ValueError):
            d.enable_dispatch({'mcp': (self.binary, invoke)})
        routes = {'claude': (self.binary, self.fail), 'codex': (self.binary, invoke)}
        d.enable_dispatch(routes)
        self.addCleanup(d.close)
        routes.clear()
        idle = d.snapshot()['dispatch']
        self.assertIsNone(idle['provider'])
        self.assertEqual(idle['providers'], ['claude', 'codex'])
        idle['providers'].append('hermes')
        self.assertEqual(d.snapshot()['dispatch']['providers'], ['claude', 'codex'])
        request = dict(name='Codex', workspace=wid, head=head, task='Edit once')
        with patch('serve.service', side_effect=AssertionError):
            for fields in ({}, dict(provider=None), dict(provider='claude'), dict(provider='Codex'),
                           dict(provider='hermes', name='Hermes'), dict(provider='mcp', name='Mcp')):
                with self.assertRaises(ValueError, msg=fields):
                    d.dispatch(dict(request, nonce=d.snapshot()['dispatch']['nonce'], **fields))
        d.dispatch(dict(request, nonce=d.snapshot()['dispatch']['nonce'], provider='codex'))
        d._worker.join(3)
        self.assertEqual(calls, [(self.binary, 'Codex')])
        self.assertEqual(d.snapshot()['dispatch']['provider'], 'codex')
        self.assertEqual(d.snapshot()['dispatch']['state'], 'failed')

    def test_provider_history_validates_legacy_and_current_records(self):
        path = self.state / 'claude-runs.json'
        path.touch(mode=0o600)
        old = dict(name='Visitor', workspace='b'*32, run='c'*32)
        current = dict(old, provider='claude')
        path.write_text(json.dumps([old], sort_keys=True))
        self.assertEqual(self.open().snapshot()['provider_runs'], [current])
        for rows in ([dict(old, provider=None)], [dict(old, provider='mcp')],
                     [dict(old, provider=[])], [dict(old, extra='x')], [dict(old, run='bad')],
                     [current, dict(current, provider='codex')],
                     [dict(old, run=f'{i:032x}') for i in range(21)]):
            path.write_text(json.dumps(rows, sort_keys=True))
            with self.assertRaises(ValueError, msg=rows):
                self.open()

    def test_provider_exception_keeps_verified_receipt_without_retry(self):
        d, wid, head = self.workspace()
        d.action(['external', 'codex', 'Visitor'])
        ids = []
        def invoke(path, mcp, bridge, session, *args):
            (session / 'claimed').touch()
            key = (session / 'key').read_bytes()
            row, = d._request(key, f'run {wid} {head} 5000')
            ids.append(row.split()[1])
            (session / 'accepted').write_text(ids[0] + '\n')
            raise RuntimeError('provider disconnected')
        d.enable_dispatch({'codex': (self.binary, invoke)})
        self.addCleanup(d.close)
        request = dict(provider='codex', name='Visitor', workspace=wid, head=head, task='Edit once')
        d.dispatch(dict(request, nonce=d.snapshot()['dispatch']['nonce']))
        d._worker.join(3)
        status = d.snapshot()['dispatch']
        self.assertEqual((status['state'], status['provider']), ('unknown', 'codex'))
        with self.assertRaises(ValueError):
            d.dispatch(dict(request, nonce=status['nonce']))
        self.assertEqual(len(ids), 1)
        self.assertEqual(self.open().snapshot().get('provider_runs'),
                         [dict(provider='codex', name='Visitor', workspace=wid, run=ids[0])])

    def test_live_binding_before_provider_returns_and_after_restart(self):
        import threading
        path = self.state / 'claude-runs.json'
        legacy = [dict(name='Visitor', workspace='b'*32, run=f'{i:032x}') for i in range(20)]
        path.touch(mode=0o600)
        path.write_text(json.dumps(legacy, sort_keys=True))
        d, wid, head = self.workspace()
        d.action(['external', 'hermes', 'Visitor'])
        accepted, finish = threading.Event(), threading.Event()
        ids = []
        def invoke(hermes, mcp, bridge, session, name, wid, head, task, stop):
            (session / 'claimed').touch(mode=0o600)
            key = (session / 'key').read_bytes()
            row, = d._request(key, f'run {wid} {head} 5000')
            ids.append(row.split()[1])
            pending = session / 'tmp'
            pending.write_text(ids[0] + '\n')
            pending.chmod(0o600)
            pending.rename(session / 'accepted')
            accepted.set()
            finish.wait(6)
            return True
        d.enable_dispatch({'hermes': (self.binary, invoke)})
        self.addCleanup(d.close)
        self.addCleanup(finish.set)
        d.dispatch(dict(provider='hermes', name='Visitor', nonce=d.snapshot()['dispatch']['nonce'],
                        workspace=wid, head=head, task='private instruction'))
        self.assertTrue(accepted.wait(2))
        for _ in range(60):
            status = d.snapshot()['dispatch']
            if status['run']:
                break
            time.sleep(.03)
        self.assertEqual(status['state'], 'working')
        self.assertEqual(status['provider'], 'hermes')
        self.assertEqual(status['run'], ids[0])
        self.assertIn(status['phase'], ('accepted','running','completed'))
        finish.set()
        d._worker.join(5)
        self.assertEqual(d.snapshot()['dispatch']['state'], 'review')
        d.action(['forget','hermes','Visitor'])
        d.action(['external', 'codex', 'Visitor'])
        self.assertEqual(d.snapshot()['dispatch']['provider'], 'hermes')
        fresh = self.open().snapshot()
        self.assertNotIn('dispatch', fresh)
        expected = [dict(provider='hermes', name='Visitor', workspace=wid, run=ids[0]),
                    *(dict(row, provider='claude') for row in legacy[:19])]
        self.assertNotIn('claude_runs', fresh)
        self.assertEqual(fresh['provider_runs'], expected)
        self.assertEqual(json.loads(path.read_bytes()), expected)
        self.assertNotIn('private instruction', json.dumps(fresh))
        self.assertEqual(len(ids), 1)

    def test_dispatch_confirms_terminal_failure_without_trusting_cli(self):
        d, wid, head = self.workspace()
        d.action(['external', 'codex', 'Visitor'])
        rid = 'a' * 32
        def invoke(codex, mcp, bridge, session, *args):
            (session / 'claimed').touch()
            (session / 'accepted').write_text(rid + '\n')
            return True
        d.enable_dispatch({'codex': (self.binary, invoke)})
        request = d._request
        def query(key, command):
            if command == 'status-run ' + rid:
                return [f'status {rid} timed_out']
            return request(key, command)
        d._request = query
        d.dispatch(dict(provider='codex', name='Visitor', nonce=d.snapshot()['dispatch']['nonce'],
                        workspace=wid, head=head, task='Edit once'))
        d._worker.join(2)
        d.close()
        self.assertEqual(d.snapshot()['dispatch']['state'], 'failed')
        self.assertEqual(d.snapshot()['dispatch']['provider'], 'codex')
        self.assertEqual(self.open().snapshot()['provider_runs'],
                         [dict(provider='codex', name='Visitor', workspace=wid, run=rid)])

    def test_dispatch_one_shot_and_shutdown(self):
        import threading
        d, wid, head = self.workspace()
        d.action(['external', 'claude', 'Visitor'])
        self.assertNotIn('dispatch', d.snapshot())
        with self.assertRaises(ValueError):
            d.dispatch({})
        started = threading.Event()
        def invoke(claude, mcp, bridge, session, name, workspace, revision, task, stop):
            self.assertEqual((workspace, revision, name, task), (wid, head, 'Visitor', 'Do one edit'))
            self.assertNotEqual((session / 'key').read_bytes(), self.key)
            started.set()
            stop.wait(5)
            return False
        d.enable_dispatch({'claude': (self.binary, invoke)})
        self.addCleanup(d.close)
        def payload():
            return dict(provider='claude', nonce=d.snapshot()['dispatch']['nonce'], name='Visitor', workspace=wid,
                        head=head, task='Do one edit')
        old = payload()
        d.action(['forget', 'claude', 'Visitor'])
        d.action(['external', 'claude', 'Visitor'])
        for bad in (old, dict(payload(), name='Ada'), dict(payload(), head='0'*32),
                    dict(payload(), task='a'*64), dict(payload(), task='\x00'),
                    dict(payload(), task='x'*801), dict(payload(), task=' '), dict(payload(), shell='x'),
                    dict(payload(), task='read https://example.invalid')):
            if bad is not old:
                bad['nonce'] = payload()['nonce']
            with self.assertRaises(ValueError):
                d.dispatch(bad)
        accepted = payload()
        self.assertEqual(d.dispatch(accepted), {'ok': True})
        self.assertTrue(started.wait(3))
        self.assertEqual(d.snapshot()['dispatch']['state'], 'working')
        with self.assertRaises(ValueError):
            d.dispatch(payload())
        with self.assertRaises(ValueError):
            d.action(['forget', 'claude', 'Visitor'])
        d.close()
        self.assertEqual(d.snapshot()['dispatch']['state'], 'failed')
        with self.assertRaises(ValueError):
            d.dispatch(accepted)
        d.action(['grant', 'Ada', wid])
        d.action(['revoke', 'Ada', wid])
        self.assertNotIn('Do one edit', json.dumps(d.snapshot()))

    def test_grant_is_explicit_scoped_and_volatile(self):
        d, wid, head = self.workspace()
        for args in (['grant', 'Bob', wid], ['grant', 'Ada', '0'*32],
                     ['grant', 'Ada', wid, '300'], ['grant', 'Ada', wid+' '],
                     ['run', 'Ada', wid, head], ['revoke', 'Ada', wid]):
            with self.assertRaises(ValueError):
                d.action(args)
        self.assertEqual(d.action(['grant', 'Ada', wid]), {'ok': True})
        agent, = d.snapshot()['agents']
        self.assertEqual(agent['workspace'], wid)
        self.assertTrue(0 < agent['seconds'] <= 300)
        self.assertIsNone(self.open().snapshot()['agents'][0]['workspace'])
        with self.assertRaises(ValueError):
            d.action(['grant', 'Ada', wid])
        self.assertEqual(d.action(['revoke', 'Ada', wid]), {'ok': True})
        self.assertIsNone(d.snapshot()['agents'][0]['workspace'])
        d.action(['grant', 'Ada', wid])
        with patch('control.monotonic', return_value=time.monotonic()+301):
            self.assertIsNone(d.snapshot()['agents'][0]['workspace'])
            with self.assertRaises(ValueError):
                d.action(['run', 'Ada', wid, head])

    def test_run_scoped_to_explicit_head_and_bound_after_restart(self):
        d, wid, head = self.workspace()
        d.action(['grant', 'Ada', wid])
        for args in (['run', 'Ada', wid, '0'*32], ['run', 'Ada', wid, head+' '],
                     ['run', 'Ada', '0'*32, head], ['run', 'Ada', wid, head, 'text']):
            with self.assertRaises(ValueError):
                d.action(args)
        reply = d.action(['run', 'Ada', wid, head])
        run = reply['run']
        self.assertEqual(reply, dict(ok=True, run=run))
        self.assertRegex(run, r'^[0-9a-f]{32}$')
        events = self.cli('events', wid, '0').splitlines()
        decision, = [e for e in events if 'op=start' in e and 'kind=decision' in e and run in e]
        self.assertNotIn('subject=owner', decision)
        self.assertIn('tool=edit-note', decision)
        self.assertIn('wall_ms=5000', decision)
        for _ in range(100):
            status = self.cli('status-run', run).strip()
            if status == f'status {run} completed':
                break
            time.sleep(.03)
        self.assertEqual(status, f'status {run} completed')
        d.action(['sync', wid])
        self.assertEqual(d.snapshot()['evidence']['records'], self.ledger.verify()['records'])
        fresh = self.open()
        self.assertEqual(fresh.snapshot()['recent'], [dict(name='Ada', workspace=wid, run=run)])
        with self.assertRaises(ValueError):
            fresh.action(['run', 'Ada', wid, head])
        d.action(['revoke', 'Ada', wid])

    def test_ambiguous_run_discards_authority_without_retry(self):
        import serve
        d, wid, head = self.workspace()
        d.action(['grant', 'Ada', wid])
        service = serve.service
        starts = []

        def ambiguous(path, key, command, *, daemon):
            if command.startswith('run '):
                starts.append(command)
                self.assertTrue(key != self.key)
                return ['run ' + 'a'*32, 'unexpected']
            return service(path, key, command, daemon=daemon)

        with patch('serve.service', ambiguous):
            with self.assertRaises(RuntimeError):
                d.action(['run', 'Ada', wid, head])
        self.assertEqual(starts, [f'run {wid} {head} 5000'])
        self.assertEqual(d.snapshot()['recent'], [])
        self.assertIsNone(d.snapshot()['agents'][0]['workspace'])

    def test_explicit_sync_verifies_replay_and_detects_corruption(self):
        d, wid, _ = self.workspace()
        with self.assertRaises(ValueError):
            d.action(['sync', '0'*32])
        self.assertFalse(list(self.ledger.directory.iterdir()))
        self.assertEqual(d.action(['sync', wid]), {'ok': True})
        report = self.ledger.verify()
        expected = dict(state='verified', records=report['records'])
        self.assertEqual(d.snapshot()['evidence'], expected)
        d.action(['sync', wid])
        self.assertEqual(self.open().snapshot()['evidence'], expected)
        self.ledger.index.write_text('{}')
        with self.assertRaises(RuntimeError):
            d.action(['sync', wid])
        for controller in (d, self.open()):
            self.assertEqual(controller.snapshot()['evidence'], dict(state='error', records=0))

    def test_stale_profile_cannot_revoke_a_replacement_grant(self):
        d, wid, _ = self.workspace()
        d.action(['grant', 'Ada', wid])
        self.cli('revoke', wid)
        d.action(['register', 'Bob'])
        d.action(['grant', 'Bob', wid])
        with self.assertRaises((ValueError, RuntimeError)):
            d.action(['revoke', 'Ada', wid])
        self.assertIsNone(d.snapshot()['agents'][0]['workspace'])
        self.assertEqual(d.action(['revoke', 'Bob', wid]), {'ok': True})

    def test_untrusted_export_binary_rejected(self):
        self.binary = self.root / 'untrusted'
        self.binary.touch(mode=0o700)
        self.binary.chmod(0o777)
        with self.assertRaises(ValueError):
            self.open()

    def test_atomic_replace_failure_keeps_old_registry(self):
        d = self.open()
        d.action(['register', 'Ada'])
        before = d.snapshot()
        with patch('control.os.replace', side_effect=OSError):
            with self.assertRaises(OSError):
                d.action(['register', 'Bob'])
        self.assertEqual(d.snapshot(), before)
        self.assertEqual(self.open().snapshot(), before)
        self.assertEqual(len(list(self.state.iterdir())), 1)

    def test_definite_busy_preserves_revocation(self):
        import serve
        d, wid, head = self.workspace()
        d.action(['grant', 'Ada', wid])
        service = serve.service

        def busy(path, key, command, *, daemon):
            if command.startswith(('run ', 'revoke ')):
                raise serve.Denied(409, 'busy')
            return service(path, key, command, daemon=daemon)

        with patch('serve.service', busy), self.assertRaises(ValueError):
            d.action(['run', 'Ada', wid, head])
        with patch('serve.service', busy), self.assertRaises(ValueError):
            d.action(['revoke', 'Ada', wid])
        self.assertEqual(d.action(['revoke', 'Ada', wid]), {'ok': True})

    def test_private_directories_required(self):
        for path in (self.root, self.state):
            path.chmod(0o750)
            with self.assertRaises(ValueError):
                self.open()
            path.chmod(0o700)


if __name__ == '__main__':
    unittest.main()
