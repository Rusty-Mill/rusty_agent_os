"""Run as non-root with a short private TMPDIR and optionally RAOSD=/path/to/raosd."""
import http.client
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest


HERE = Path(__file__).resolve().parent


class Launch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        prefix = Path(tmp.name).resolve()
        bin_dir = prefix / 'bin'
        bin_dir.mkdir()
        if 'RAOSD' in os.environ:
            shutil.copy(os.environ['RAOSD'], bin_dir / 'raosd')
        else:
            subprocess.run(['cargo', 'install', '--offline', '--locked', '--path', HERE,
                            '--root', prefix], check=True, timeout=90)
        cls.launch = bin_dir / 'workbench'
        if (HERE / 'launch.py').exists():
            shutil.copy(HERE / 'launch.py', cls.launch)
        console = prefix / 'console'
        console.mkdir()
        for name in ('monitor.py', 'usage_receipt.py'):
            shutil.copy(HERE / 'console' / name, console / name)
        shutil.copy(HERE / 'console/serve.py', console / 'gateway.py')
        # Exercise the real HTTP gateway and daemon without running any agent.
        (console / 'serve.py').write_text("""import gateway
class Console(gateway.Console):
    def __init__(self, root, owner, code, *, mux, dashboard):
        assert dashboard.paths == (root, owner, root.parent / 'dashboard')
        super().__init__(root, owner, code, mux=mux)
""")
        (console / 'control.py').write_text("""class Dashboard:
    def __init__(self, daemon, root, owner, state, ledger):
        self.paths = root, owner, state
        if (state / 'fail').exists():
            raise ValueError(owner)
        if (state / 'interrupt').exists():
            import os, signal
            os.kill(os.getpid(), signal.SIGINT)
""")
        (console / 'ledger.py').write_text('class Ledger:\n    def __init__(self, binary, directory): pass\n')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve() / 'state'
        self.root = self.state / 'service'

    def spawn(self):
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        with os.fdopen(slave, 'rb') as tty:
            # Give only stdin a controlling terminal. Capture both log streams separately.
            proc = subprocess.Popen([sys.executable, '-I', '-c',
                                     'import os,fcntl,termios,sys; fcntl.ioctl(0,termios.TIOCSCTTY,0); '
                                     'os.execv(sys.argv[1],sys.argv[1:])', self.launch, '--state', self.state],
                                    start_new_session=True, stdin=tty, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT)
        self.addCleanup(proc.stdout.close)
        self.addCleanup(self.reap, proc)
        return proc, master

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.terminate()
            proc.wait(15)

    def start(self):
        self.assertTrue(self.launch.is_file(), 'missing packaged launcher')
        proc, master = self.spawn()
        output = b''
        deadline = time.monotonic() + 10
        while output.count(b'\n') < 2:
            self.assertTrue(select.select([master], [], [], max(0, deadline - time.monotonic()))[0])
            try:
                output += os.read(master, 1024)
            except OSError:
                self.fail('launcher exited before ready')
        match = re.fullmatch(rb'Open http://127\.0\.0\.1:(\d+)/\r?\nBrowser code: ([a-f0-9]{64})\r?\n', output)
        self.assertIsNotNone(match)
        self.port = int(match[1])
        conn = http.client.HTTPConnection('127.0.0.1', int(match[1]), timeout=5)
        try:
            conn.request('GET', '/api/workspaces', headers={'Authorization': 'Bearer ' + match[2].decode()})
            row, = json.load(conn.getresponse())['workspaces']
        finally:
            conn.close()
        self.assertEqual(row['source'], 'starter')
        return proc, row, match[2]

    def stop(self, proc, sig):
        os.killpg(proc.pid, sig)
        self.assertEqual(proc.wait(15), 0)
        self.assertEqual(len(proc.stdout.read()), 0, 'unexpected log output')
        self.assertFalse((self.root / 'control.sock').exists())

    def refused(self):
        proc, terminal = self.spawn()
        if select.select([terminal], [], [], 10)[0]:
            try:
                if os.read(terminal, 1):
                    self.fail('unexpected tty output')
            except OSError:
                pass  # Linux PTY hangup
        self.assertEqual(proc.wait(10), 1)
        logs = proc.stdout.read()
        self.assertEqual(logs.count(b'\n'), 1)
        self.assertFalse(bool(re.search(rb'[a-f0-9]{64}', logs)))

    def test_untrusted_state(self):
        self.state.mkdir(mode=0o700)
        self.state.chmod(0o755)
        self.refused()
        self.assertEqual(list(self.state.iterdir()), [])
        self.state.chmod(0o700)
        other = self.state.parent / 'other'
        other.mkdir(mode=0o700)
        self.root.symlink_to(other)
        self.refused()
        self.assertEqual(list(other.iterdir()), [])

    def test_controller_failure_and_interrupt_after_daemon_ready(self):
        self.state.mkdir(mode=0o700)
        dashboard = self.state / 'dashboard'
        dashboard.mkdir(mode=0o700)
        failure = dashboard / 'fail'
        failure.touch()
        self.refused()
        self.assertFalse((self.root / 'control.sock').exists())
        failure.unlink()
        (dashboard / 'interrupt').touch()
        proc, _ = self.spawn()
        self.assertEqual(proc.wait(10), 0)
        self.assertEqual(len(proc.stdout.read()), 0)
        self.assertFalse((self.root / 'control.sock').exists())

    def test_no_terminal(self):
        result = subprocess.run([self.launch, '--state', self.state], start_new_session=True,
                                capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(len(result.stdout), 0)
        self.assertEqual(result.stderr.count(b'Browser code'), 0)
        self.assertFalse(self.state.exists())

    def test_duplicate_and_interrupted_import(self):
        proc, row, _ = self.start()
        self.refused()
        self.assertIsNone(proc.poll())
        self.stop(proc, signal.SIGHUP)
        # Simulate interruption after daemon publication but before recording completion.
        (self.state / '.initialized').rmdir()
        proc, recovered, _ = self.start()
        self.assertEqual(recovered, row)
        self.stop(proc, signal.SIGTERM)

    def test_partial_setup_does_not_import_unrelated_files(self):
        starter = self.root / 'approved/starter'
        for path in (self.state, self.root, starter.parent, starter):
            path.mkdir(mode=0o700)
        extra = starter / 'unrelated'
        extra.write_bytes(b'leave alone')
        extra.chmod(0o600)
        self.refused()
        self.assertEqual(extra.read_bytes(), b'leave alone')
        self.assertFalse((starter / 'note').exists())
        self.assertFalse((self.root / 'control.sock').exists())

    def test_invalid_completion_marker(self):
        self.state.mkdir(mode=0o700)
        (self.state / '.initialized').symlink_to(self.state)
        self.refused()
        self.assertFalse((self.root / 'control.sock').exists())

    def test_restart(self):
        proc, row, code = self.start()
        self.stop(proc, signal.SIGINT)
        note = self.root / 'approved/starter/note'
        self.assertEqual(note.stat().st_mode & 0o777, 0o600)
        note.write_bytes(b'keep me')
        proc, again, new = self.start()
        self.assertEqual(row, again)
        self.assertTrue(code != new)
        self.assertEqual(note.read_bytes(), b'keep me')
        self.stop(proc, signal.SIGTERM)


@unittest.skipUnless(os.environ.get('RAOS_INSTALLED'), 'needs trusted full runtime prefix')
class InstalledRegistration(unittest.TestCase):
    setUp = Launch.setUp
    spawn = Launch.spawn
    reap = staticmethod(Launch.reap)
    start = Launch.start
    stop = Launch.stop

    def request(self, code, suffix='', expected=200):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request('POST' if suffix else 'GET', '/api/dashboard' + suffix, headers={
                'Authorization': 'Bearer ' + code.decode(), 'Origin': f'http://127.0.0.1:{self.port}'})
            response = conn.getresponse()
            self.assertEqual(response.status, expected)
            return json.load(response)
        finally:
            conn.close()

    def test_external_names_survive_without_authority(self):
        self.launch = Path(os.environ['RAOS_INSTALLED']) / 'bin/workbench'
        proc, row, code = self.start()
        self.request(code, '/external/mcp/Visitor')
        self.request(code, '/grant/Visitor/' + row['id'], 409)
        self.stop(proc, signal.SIGTERM)
        proc, current, fresh = self.start()
        self.assertEqual(current, row)
        self.request(code, expected=401)
        result = self.request(fresh)
        self.assertEqual(result['external'], [{'name': 'Visitor', 'provider': 'mcp'}])
        self.assertEqual(result['agents'], [])
        self.assertEqual(result['recent'], [])
        self.request(fresh, '/forget/mcp/Visitor')
        self.assertFalse(self.request(fresh).get('external'))
        self.stop(proc, signal.SIGTERM)


if __name__ == '__main__':
    unittest.main()
