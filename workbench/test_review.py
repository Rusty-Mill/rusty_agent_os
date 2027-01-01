"""Real owner preview, offline build and receipt; use a private executable TMPDIR."""
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_service
from console import serve


class Review(test_service.Service):
    def test_external_preview(self):
        self.review(None)

    def test_long_version(self):
        self.review('--version')

    def test_short_version(self):
        self.review('-V')

    def review(self, flag):
        self.addCleanup(os.umask, os.umask(0o077))
        self.install_worker()
        source = shutil.copytree(HERE, self.root / 'approved/wb',
                                 ignore=shutil.ignore_patterns('__pycache__', 'target'))
        source.chmod(0o700)
        self.start()
        _, parent, head, _ = self.ok('create', 'wb').split()
        args = [flag] if flag else []
        grant = self.ok('grant-version' if flag else 'grant-usage', parent, '60').encode()
        run = self.agent(grant, 'run', parent, head, '5000', *args).split()[1]
        self.wait_run(run, 'completed')
        self.ok('revoke', parent)
        header, change, *tail = self.ok('preview', run).splitlines()
        self.assertEqual(tail, ['version ' + flag] if flag else [])
        self.assertEqual(change, 'M src/main.rs')
        child, output = header.split()[4:6]
        tree = self.root / 'workspaces' / child / 'tree'
        verifier = 'verify_version.py' if flag else 'verify_candidate.py'
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cmd = [sys.executable, '-IB', HERE / verifier, source, tree, *args,
                   '--review', folder, header]
            managed = self.root / 'workspaces' / parent / 'tree'
            unsafe = [*cmd[:3], managed, *cmd[4:]]
            denied = subprocess.run(unsafe, capture_output=True, timeout=400)
            self.assertEqual(denied.returncode, 1)
            self.assertEqual(json.loads(denied.stdout)['checks'], {})
            if flag:
                wrong = '-V' if flag == '--version' else '--version'
                for invalid in ([*cmd[:5], wrong, *cmd[6:]],
                                [*cmd[:2], HERE / 'verify_candidate.py', source, tree, *cmd[6:]],
                                [*cmd[:-1], header + ' extra'],
                                [*cmd[:-1], header.rsplit(' ', 1)[0] + ' ' + head]):
                    denied = subprocess.run(invalid, capture_output=True, timeout=400)
                    self.assertEqual(denied.returncode, 1)
                    self.assertEqual(json.loads(denied.stdout)['checks'], {})
            # Even matching live inputs must not stand in for the saved images.
            for directory in (source, tree):
                (directory / 'extra').touch()
            denied = subprocess.run(cmd, capture_output=True, timeout=400)
            self.assertEqual(denied.returncode, 1)
            self.assertEqual(json.loads(denied.stdout)['checks'], {})
            for directory in (source, tree):
                (directory / 'extra').unlink()
            self.assertFalse(list(folder.iterdir()))
            proc = subprocess.run(cmd, capture_output=True, timeout=400)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            report = json.loads(proc.stdout)
            if flag:
                self.assertEqual(report['flag'], flag)
                self.assertNotIn('tests', report['checks'])
                self.assertEqual(report['checks']['before_selected'], 1)
                self.assertEqual(report['checks']['after_selected'], 0)
            else:
                self.assertEqual(report, serve.usage_receipt.expected(self.root, header))
            path = folder / (run + '.json')
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            saved = path.read_bytes()
            if flag:
                duplicate = subprocess.run(cmd, capture_output=True, timeout=400)
                self.assertEqual(duplicate.returncode, 1)
                self.assertEqual(path.read_bytes(), saved)
            code = secrets.token_hex(32)
            with self.assertRaises(ValueError):
                serve.Console(self.root, self.key, code, receipts=tree)
            folder.chmod(0o755)
            with self.assertRaises(ValueError):
                serve.Console(self.root, self.key, code, receipts=folder)
            folder.chmod(0o700)
            with serve.Console(self.root, self.key, code, receipts=folder,
                               daemon=self.binary) as gateway:
                thread = threading.Thread(target=gateway.serve_forever, args=(.02,))
                thread.start()

                def preview():
                    conn = http.client.HTTPConnection(gateway.host, timeout=5)
                    try:
                        conn.request('GET', f'/api/runs/{run}/preview',
                                     headers={'Authorization': 'Bearer ' + code})
                        response = conn.getresponse()
                        self.assertEqual(response.status, 200)
                        return json.load(response)
                    finally:
                        conn.close()

                try:
                    evidence = preview()['independent']
                    self.assertEqual(evidence['checks'], report['checks'])
                    self.assertEqual(evidence['candidate_sha256'], report['candidate_sha256'])
                    if flag:
                        self.assertEqual(evidence, report)
                        other = '-V' if flag == '--version' else '--version'
                        for bad in (saved.replace(flag.encode(), other.encode()),
                                    saved.replace(b'"after_selected": 0', b'"after_selected": 1'),
                                    saved.replace(b'"after_selected": 0', b'"tests": 0')):
                            path.write_bytes(bad)
                            self.assertNotIn('independent', preview())
                    else:
                        self.assertIn(r'+            "Rusty Agent OS Workbench\nusage:', evidence['diff'])
                    for value in [*header.split()[1:], report['candidate_sha256'],
                                  report['baseline_sha256']]:
                        self.assertIn(value.encode(), saved)
                        path.write_bytes(saved.replace(value.encode(), b'0' * len(value)))
                        self.assertNotIn('independent', preview())
                    path.write_bytes(saved + b'junk')
                    self.assertNotIn('independent', preview())
                    path.write_bytes(saved.replace(b'"after_build": 0', b'"after_build": false'))
                    self.assertNotIn('independent', preview())
                    path.write_bytes(saved)
                    path.chmod(0o644)
                    self.assertNotIn('independent', preview())
                    path.chmod(0o600)
                    path.rename(folder / 'saved')
                    path.symlink_to(folder / 'saved')
                    self.assertNotIn('independent', preview())
                    path.unlink()
                    os.mkfifo(path)
                    self.assertNotIn('independent', preview())
                    path.unlink()
                    (folder / 'saved').rename(path)
                    self.assertEqual(preview()['independent'], evidence)
                    self.ok('reject', run, head, output)
                    self.assertNotIn('independent', preview())
                finally:
                    gateway.shutdown()
                    thread.join()


if __name__ == '__main__':
    unittest.main(defaultTest=['Review.test_external_preview', 'Review.test_long_version',
                               'Review.test_short_version'])
