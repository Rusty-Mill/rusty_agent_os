"""HTTP acceptance against the real local daemon and disposable workspaces."""
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import selectors
import subprocess
import sys
import tempfile
import threading
import time
import unittest


class PreviewTest(unittest.TestCase):
    def test_version_requires_exact_flag_after_main_only(self):
        import serve
        run = 'a' * 32
        header = f'preview {run}' + (' ' + 'b' * 32) * 8
        main = 'M src/main.rs'
        for flag in ('--version', '-V'):
            rows = [header, main, 'version ' + flag]
            preview = serve.run_preview(rows, run)
            self.assertEqual(preview['flag'], flag)
            self.assertEqual(preview['changes'], [main])
            self.assertNotIn('independent', preview)
            self.assertEqual(serve.run_preview(rows + ['review rejected'], run), dict(preview, rejected=True))
        version = 'version -V'
        for tail in [['M note', version], ['M src/config.rs', main, version], [main, version, version],
                     [main, 'review rejected', version], [main, version, 'review accepted'],
                     [main, version, '+// Workbench: Handles requests.'], [main, version, 'verified']]:
            with self.assertRaises(serve.Unavailable):
                serve.run_preview([header, *tail], run)
        for bad in ['version', 'version -v', 'version --version\r', 'version  -V', 'version -V extra']:
            with self.assertRaises(serve.Unavailable):
                serve.run_preview([header, main, bad], run)

    def test_pair_requires_both_paths_and_both_sentences_in_wire_order(self):
        import serve
        run = 'a' * 32
        header = f'preview {run}' + (' ' + 'b' * 32) * 8
        paths = ['M src/config.rs', 'M src/main.rs']
        lines = ['+// Workbench: Checks the root.', '+// Workbench: Handles requests.']
        rows = [header, *paths, *lines]
        preview = serve.run_preview(rows, run)
        self.assertEqual(preview['changes'], paths)
        self.assertEqual(preview['pair'], {'config': lines[0][1:], 'main': lines[1][1:]})
        self.assertEqual(serve.run_preview(rows + ['review rejected'], run), dict(preview, rejected=True))
        for tail in [paths, paths + lines[:1], paths[::-1] + lines, paths[:1] + lines,
                     paths + lines * 2, paths + lines + ['review accepted']]:
            with self.assertRaises(serve.Unavailable):
                serve.run_preview([header, *tail], run)
        for i in (3, 4):
            for bad in ['Bad prefix.', '+// Workbench: One.', '+// Workbench: Bad  space.',
                        '+// Workbench: A ' + 'x' * 46 + '.', '+// Workbench: Bad é.']:
                with self.assertRaises(serve.Unavailable):
                    serve.run_preview(rows[:i] + [bad] + rows[i+1:], run)

    def test_only_known_single_file_changes_with_optional_rejection(self):
        import serve
        run = 'a' * 32
        header = f'preview {run}' + (' ' + 'b' * 32) * 8
        for change in ('M note', 'M src/main.rs'):
            preview = serve.run_preview([header, change], run)
            self.assertEqual(preview['changes'], [change])
            self.assertNotIn('rejected', preview)
            self.assertEqual(serve.run_preview([header, change, 'review rejected'], run),
                             dict(preview, rejected=True))
        for rows in ([], ['M src/lib.rs'], ['A src/main.rs'], ['M note', 'M src/main.rs'],
                     ['M src/main.rs', 'review accepted']):
            with self.assertRaises(serve.Unavailable):
                serve.run_preview([header, *rows], run)


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        config = self.root / 'workbench.conf'
        config.write_text('request_timeout_ms=250\n')
        config.chmod(0o600)
        sample = self.root / 'approved' / 'example'
        sample.mkdir(parents=True, mode=0o700)
        sample.parent.chmod(0o700)
        (sample / 'note').write_text('fixture\n')
        self.key = secrets.token_hex(32).encode() + b'\n'
        self.browser_code = secrets.token_hex(32)
        self.binary = Path(os.environ['RAOSD']).resolve()
        self.start_daemon()
        self.assertTrue(Path(__file__).with_name('serve.py').is_file(),
                        'owner console entry point is not implemented')
        import serve
        server = serve.Console(self.root, self.key, self.browser_code, daemon=self.binary)
        self.assertEqual(server.socket.getsockname()[0], '127.0.0.1')
        self.port = server.server_port
        thread = threading.Thread(target=server.serve_forever, args=(0.05,))
        thread.start()
        self.addCleanup(self.close_console, server, thread)

    def test_cli_checks_source_and_packaged_daemon(self):
        source = Path(__file__).with_name('serve.py')
        app = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (app / 'bin').mkdir()
        (app / 'bin/raosd').symlink_to(self.binary)
        (app / 'console').mkdir()
        for name in ('serve.py', 'monitor.py', 'usage_receipt.py'):
            (app / 'console' / name).write_bytes(source.with_name(name).read_bytes())
        packaged = app / 'console/serve.py'
        override = subprocess.run([sys.executable, '-ISB', packaged, self.root, '--daemon', self.binary],
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
        self.assertEqual(override.returncode, 2)
        for script, args, expected in ((source, ['--daemon', self.binary], 200),
                                       (source, ['--daemon', sys.executable], 503),
                                       (packaged, [], 200)):
            with self.subTest(script=script, args=args):
                master, slave = os.openpty()
                self.addCleanup(os.close, master)
                with os.fdopen(slave, 'rb') as tty:
                    proc = subprocess.Popen([
                        sys.executable, '-ISB', '-c',
                        'import os,fcntl,termios,sys; fcntl.ioctl(int(sys.argv[1]),termios.TIOCSCTTY,0); '
                        'os.execv(sys.argv[2],sys.argv[2:])', str(slave), sys.executable, '-ISB',
                        script, self.root, *args],
                        start_new_session=True, pass_fds=(tty.fileno(),), stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.addCleanup(self.reap, proc)
                proc.stdin.write(self.key)
                proc.stdin.close()
                banner = b''
                with selectors.DefaultSelector() as selector:
                    selector.register(master, selectors.EVENT_READ)
                    while banner.count(b'\n') < 2:
                        self.assertTrue(selector.select(5), 'missing console banner')
                        chunk = os.read(master, 512)
                        self.assertTrue(chunk, 'console closed before banner')
                        banner += chunk
                address, code = banner.decode().splitlines()
                self.port = int(address.removeprefix('Open http://127.0.0.1:').rstrip('/'))
                self.browser_code = code.removeprefix('Browser code: ')
                self.assertEqual(self.get('/api/workspaces')[0], expected)

    def test_console_rejects_same_user_listener_before_request(self):
        import serve
        path = self.root / 'replacement.sock'
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
            path.chmod(0o600)
            listener.listen()
            listener.settimeout(2)
            with self.assertRaises(serve.Unavailable):
                serve.service(path, self.key, 'list', daemon=self.binary, deadline=time.monotonic() + 1)
            with listener.accept()[0] as conn:
                self.assertEqual(len(conn.recv(256)), 0)

    def start_daemon(self):
        proc = subprocess.Popen([self.binary, 'serve', self.root], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.reap, proc)
        proc.stdin.write(self.key)
        proc.stdin.close()
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            self.assertTrue(selector.select(5), 'daemon did not respond')
        self.assertEqual(proc.stdout.readline(), b'ready\n')
        self.daemon = proc

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
        proc.stdout.close()
        proc.stderr.close()

    @staticmethod
    def close_console(server, thread):
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        if thread.is_alive():
            raise RuntimeError('console did not stop')

    def cli(self, op, *args):
        return subprocess.run([self.binary, op, self.root, *args], input=self.key,
                              check=True, capture_output=True, timeout=5).stdout.decode()

    def get(self, path, *, auth=True, method='GET', **headers):
        if auth:
            headers.setdefault('Authorization', 'Bearer ' + self.browser_code)
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request(method, path, headers=headers)
            response = conn.getresponse()
            self.assertEqual(response.getheader('Cache-Control'), 'no-store')
            self.assertIsNone(response.getheader('Access-Control-Allow-Origin'))
            body = response.read()
            self.assertNotIn(self.key.strip(), body)
            self.assertNotIn(self.browser_code.encode(), body)
            if response.getheader('Content-Type') == 'application/json':
                body = json.loads(body)
            return response.status, body
        finally:
            conn.close()

    def test_inventory_and_timeline_match_live_cli_after_restart(self):
        self.assertEqual(self.get('/api/workspaces'), (200, {'workspaces': []}))
        _, wid, head, _ = self.cli('create', 'example').split()
        _, other, _, _ = self.cli('create', 'example').split()
        uri = f'/api/events/{wid}/'
        expected = {'id': wid, 'head': head, 'source': 'example'}
        self.assertIn(expected, self.get('/api/workspaces')[1]['workspaces'])
        status, first = self.get(uri + '0')
        self.assertEqual((status, first['next'], first['events'][0]['op']), (200, '1', 'create'))
        self.cli('snapshot', wid, head)
        self.cli('stop')
        self.assertEqual(self.daemon.wait(timeout=5), 0)
        self.assertEqual(self.get(uri + '1'), (503, {'error': 'unavailable'}))
        self.start_daemon()
        _, page = self.get(uri + first['next'])
        cli_row = dict(field.split('=', 1) for field in self.cli('events', wid, '1').splitlines()[0].split())
        self.assertEqual(page, {'next': '2', 'events': [cli_row]})
        self.assertNotIn(other, str(page))
        self.assertEqual(self.get(uri + '2'), (200, {'next': '2', 'events': []}))

    def test_public_shell_contains_no_workspace_data_or_credential(self):
        _, wid, _, _ = self.cli('create', 'example').split()
        status, html = self.get('/', auth=False)
        self.assertEqual(status, 200)
        self.assertNotIn(wid.encode(), html)
        for asset in ('/console.css', '/console.mjs', '/model.mjs'):
            self.assertEqual(self.get(asset, auth=False)[0], 200)
        self.assertIn(b'Workbench Console', html)

    def test_denials_are_not_an_empty_success_or_an_audit_export(self):
        self.assertEqual(self.get('/api/workspaces', auth=False)[0], 401)
        self.assertEqual(self.get('/api/workspaces', Authorization='Bearer invalid')[0], 401)
        self.assertEqual(self.get('/api/workspaces', Host='example.invalid')[0], 403)
        self.assertEqual(self.get('/api/workspaces', Origin='https://example.invalid')[0], 403)
        self.assertEqual(self.get('/api/workspaces', **{'Sec-Fetch-Site': 'same-site'})[0], 403)
        self.assertEqual(self.get('/api/workspaces', method='POST')[0], 405)
        self.assertEqual(self.get('/events.log')[0], 404)
        self.assertEqual(self.get('/api/events/' + '0' * 32 + '/0'), (403, {'error': 'forbidden'}))
        self.assertEqual(self.get('/api/events/' + '0' * 32 + '/18446744073709551616')[0], 400)
        journal = self.root / 'events.log'
        journal.chmod(0o644)
        self.addCleanup(journal.chmod, 0o600)
        self.assertEqual(self.get('/api/workspaces')[0], 503)


if __name__ == '__main__':
    unittest.main()
