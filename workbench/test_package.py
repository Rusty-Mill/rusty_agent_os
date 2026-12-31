"""Offline package acceptance. Use a short, private, executable TMPDIR."""

from contextlib import contextmanager
import json
import os
import secrets
import selectors
import shutil
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


@contextmanager
def service(prefix, state):
    daemon = prefix / "bin/raosd"
    key = (secrets.token_hex(32) + "\n").encode()

    def manage(op, *args):
        return subprocess.check_output([daemon, op, state, *args], input=key,
                                       timeout=10).decode().strip()

    with subprocess.Popen([daemon, "serve", state], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as process:
        try:
            process.stdin.write(key)
            process.stdin.close()
            with selectors.DefaultSelector() as poll:
                poll.register(process.stdout, selectors.EVENT_READ)
                if not poll.select(timeout=10):
                    raise TimeoutError("service did not start")
            if process.stdout.readline() != b"ready\n" or manage("status") != "running":
                raise RuntimeError("service unavailable")
            yield manage
            manage("stop")
            if process.wait(timeout=10) or (state / "control.sock").exists():
                raise RuntimeError("unclean stop")
        finally:
            if process.poll() is None:
                process.kill()


class Package(unittest.TestCase):
    def test_requires_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'release.tar'
            result = subprocess.run(['python3', '-I', HERE / 'package.py', output],
                                    env={k: v for k, v in os.environ.items() if k != 'RAOS_MILL_ARCHIVE'},
                                    capture_output=True, timeout=90)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'--mill-archive', result.stderr)
            self.assertFalse(output.exists())

    def test_wrong_source_is_not_published(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "release.tar"
            result = subprocess.run(["python3", "-I", HERE / "package.py", output,
                                     "--mill-archive", HERE / "Cargo.toml"],
                                    capture_output=True, timeout=90)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"Wrong Rusty Mill archive", result.stderr)
            self.assertFalse(output.exists())
            self.assertFalse((output.parent / ".raos-native-build").exists())

    def test_desktop_requires_both_companions(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'desktop.tar'
            for option in ('--mux-archive', '--attest-cli'):
                result = subprocess.run(['python3', '-I', HERE / 'package.py', output,
                                         '--mill-archive', __file__, option, __file__],
                                        capture_output=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(b'provide both', result.stderr)
                self.assertFalse(output.exists())

    def test_offline_install(self):
        self.assertNotEqual(os.geteuid(), 0, "use a dedicated non-root account")
        self.addCleanup(os.umask, os.umask(0o077))
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            for name in ("stable", "candidate"):
                archive = base / (name + ".tar")
                prefix = base / name
                prefix.mkdir(mode=0o700)
                builder = HERE / "package.py"
                self.assertTrue(builder.is_file(), "missing offline package builder")
                source = os.environ["RAOS_MILL_ARCHIVE"]
                options = ["--mill-archive", source] if name == "stable" else []
                subprocess.run(["python3", "-I", builder, archive, *options], check=True, timeout=180)
                subprocess.run(["tar", "-xf", archive, "-C", prefix], check=True)
                files = {"bin/raos-mcp", "licenses/LICENSE-APACHE", "licenses/LICENSE-MIT",
                         "bin/raosd", "bin/raos-edit", "mcp/adapter.py",
                         "console/monitor.mjs", "console/monitor.py", "console/dashboard.mjs",
                         "console/serve.py", "console/index.html", "console/console.css",
                         "console/console.mjs", "console/model.mjs", "console/usage_receipt.py"}
                self.assertEqual({str(p.relative_to(prefix)) for p in prefix.rglob("*")},
                                 files | {"bin", "mcp", "console", "licenses"})
                for path in prefix.rglob("*"):
                    self.assertFalse(path.is_symlink())
                    binary = path.parent == prefix / "bin"
                    mode = 0o700 if binary or path.is_dir() else 0o600
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
                    if path.parent == prefix / "licenses":
                        with tarfile.open(source) as upstream:
                            self.assertEqual(path.read_bytes(), upstream.extractfile(path.name).read())
                    elif not binary and path.is_file():
                        original = HERE / path.relative_to(prefix)
                        self.assertEqual(path.read_bytes(), original.read_bytes())
            self.assertTrue((base / "stable.tar").read_bytes() ==
                            (base / "candidate.tar").read_bytes(), "non-reproducible package")
            self.rehearse(base)

    def check_scope(self, prefix, state, grant, wid, head):
        requests = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25",
             "capabilities": {}, "clientInfo": {"name": "package", "version": "1"}}},
            {"method": "notifications/initialized"},
            {"id": 2, "method": "tools/call", "params": {"name": "scope", "arguments": {}}},
        ]
        data = "".join(json.dumps(dict(jsonrpc="2.0", **req)) + "\n" for req in requests)
        result = subprocess.run([prefix / "bin/raos-mcp", prefix / "bin/raosd", state, grant],
                                input=data, capture_output=True, text=True, timeout=10, check=True)
        self.assertFalse(grant.read_text().strip() in result.stdout + result.stderr)
        _, response = map(json.loads, result.stdout.splitlines())
        self.assertEqual(response["result"]["content"][0]["text"], f"scope {wid} {head} edit-note\n")

    def rehearse(self, base):
        stable, candidate = base / "stable", base / "candidate"
        state, trial = base / "state", base / "trial"
        for directory in (state, trial):
            source = directory / "approved/sample"
            source.mkdir(parents=True)
            (source / "note").write_text("original\n")
            (directory / "workbench.conf").write_text("request_timeout_ms=1000\n")

        with service(stable, state) as manage:
            row = manage("create", "sample")
            _, wid, head, _ = row.split()
            grant = base / "grant"
            grant.write_text(manage("grant", wid, "60") + "\n")
            try:
                self.check_scope(stable, state, grant, wid, head)
            finally:
                manage("revoke", wid)
                grant.unlink()
            note = Path("workspaces") / wid / "tree/note"
            (state / note).write_text("retained\n")
            receipt = manage("snapshot", wid, head)
        with service(stable, state) as manage:
            self.assertEqual(manage("inspect", wid), row)
            self.assertEqual(manage("history", wid), receipt)
            self.assertEqual((state / note).read_text(), "retained\n")

        backup = base / "backup.tar"
        subprocess.run(["tar", "-cf", backup, "-C", state, "."], check=True)
        with service(candidate, trial) as manage:
            self.assertEqual(manage("list"), "")
            self.assertNotEqual(manage("create", "sample"), row)
        shutil.rmtree(candidate)
        with service(stable, state) as manage:
            self.assertEqual(manage("list"), row)
        shutil.rmtree(stable)
        self.assertEqual((state / note).read_text(), "retained\n")

        restored = base / "restored"
        restored.mkdir()
        stable.mkdir()
        subprocess.run(["tar", "-xpf", backup, "-C", restored], check=True)
        subprocess.run(["tar", "-xf", base / "stable.tar", "-C", stable], check=True)
        with service(stable, restored) as manage:
            self.assertEqual(manage("list"), row)
            self.assertEqual(manage("history", wid), receipt)
            self.assertEqual((restored / note).read_text(), "retained\n")


if __name__ == "__main__":
    unittest.main()
