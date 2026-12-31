"""Install the actual release binary and exercise its local API as a non-root owner."""

import os
from pathlib import Path
import secrets
import selectors
import socket
import subprocess
import tempfile
import unittest


class Service(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if os.getuid() == 0:
            raise RuntimeError("Run service acceptance as a non-root user")
        prefix = tempfile.TemporaryDirectory()
        cls.addClassCleanup(prefix.cleanup)
        package = Path(__file__).resolve().parent
        subprocess.run(
            ["cargo", "install", "--offline", "--locked", "--path", package,
             "--root", prefix.name], check=True, timeout=90,
        )
        cls.binary = Path(prefix.name) / "bin" / "raosd"

    def setUp(self):
        runtime = tempfile.TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        self.root = Path(runtime.name).resolve()
        self.config = self.root / "workbench.conf"
        self.config.write_bytes(b"request_timeout_ms=250\n")
        self.config.chmod(0o600)
        self.socket = self.root / "control.sock"
        self.key = secrets.token_hex(32).encode() + b"\n"

    def command(self, op, *args):
        return subprocess.run([self.binary, op, self.root, *args], input=self.key,
                              capture_output=True, timeout=5)

    def start(self):
        process = subprocess.Popen([self.binary, "serve", self.root],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE)
        self.addCleanup(self.reap, process)
        process.stdin.write(self.key)
        process.stdin.close()
        with selectors.DefaultSelector() as poll:
            poll.register(process.stdout, selectors.EVENT_READ)
            self.assertTrue(poll.select(5), "no readiness signal")
            self.assertEqual(process.stdout.readline(), b"ready\n")
        return process

    @staticmethod
    def reap(process):
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        process.stdout.close()
        process.stderr.close()

    def request(self, data):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            client.connect(str(self.socket))
            client.sendall(data)
            client.shutdown(socket.SHUT_WR)
            with client.makefile("rb") as response:
                return response.read()

    def sample(self):
        approved = self.root / "approved"
        approved.mkdir(mode=0o700)
        source = approved / "sample"
        source.mkdir(mode=0o700)
        (source / "empty").mkdir(mode=0o700)
        (source / "src").mkdir(mode=0o700)
        (source / "src/data").write_bytes(b"original\x00")
        (source / "src/data").chmod(0o600)
        return source

    def ok(self, *args):
        result = self.command(*args)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.decode()

    def test_independent_imports_survive_restart(self):
        source = self.sample()
        old = self.start()
        self.assertEqual(self.ok("list"), "")
        first, second = [self.ok("create", "sample") for _ in range(2)]
        copies = []
        for row in (first, second):
            self.assertRegex(row, r"^workspace [0-9a-f]{32} [0-9a-f]{32} sample\n$")
            wid = row.split()[1]
            self.assertEqual(self.ok("inspect", wid), row)
            tree = self.root / "workspaces" / wid / "tree"
            self.assertTrue((tree / "empty").is_dir())
            copies.append(tree / "src/data")
        original = source / "src/data"
        self.assertEqual(len({p.stat().st_ino for p in [original, *copies]}), 3)
        copies[0].write_bytes(b"edited")
        self.ok("stop")
        self.assertEqual(old.wait(timeout=5), 0)
        self.assertNotEqual(self.command("list").returncode, 0)
        self.key = secrets.token_hex(32).encode() + b"\n"
        self.start()
        self.assertEqual(self.ok("list"), "".join(sorted([first, second])))
        for row in (first, second):
            self.assertEqual(self.ok("inspect", row.split()[1]), row)
        self.assertEqual(copies[0].read_bytes(), b"edited")
        self.assertEqual(copies[1].read_bytes(), b"original\x00")
        self.assertEqual(original.read_bytes(), b"original\x00")
        self.ok("stop")

    def test_import_admission_and_no_partial_copies(self):
        source = self.sample()
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "secret").write_bytes(b"private")
        self.start()
        for op in (b"list", b"create sample", b"inspect " + b"a" * 32):
            self.assertEqual(self.request(b"x" * 64 + b"\n" + op), b"unauthenticated\n")
        for name in ("outside", "../outside", "/outside", "sample/src", ".", "sample\nstop"):
            self.assertNotEqual(self.command("create", name).returncode, 0)
            self.assertIn(self.request(self.key + b"create " + name.encode()),
                          (b"invalid_request\n", b"forbidden\n"))
        self.assertEqual(self.request(self.key + b"inspect " + b"a" * 32), b"forbidden\n")
        for kind in ("symlink", "directory", "hardlink", "fifo"):
            entry = source / "src/bad"
            if kind == "symlink":
                entry.symlink_to(outside / "secret")
            elif kind == "directory":
                entry.symlink_to(outside)
            elif kind == "hardlink":
                os.link(outside / "secret", entry)
            else:
                os.mkfifo(entry)
            self.assertNotEqual(self.command("create", "sample").returncode, 0)
            entry.unlink()
            self.assertEqual(self.ok("list"), "")
            self.assertEqual(list((self.root / "workspaces").iterdir()), [])
        self.assertEqual((outside / "secret").read_bytes(), b"private")
        self.ok("create", "sample")

    def test_only_roots_pinned_at_startup_are_approved(self):
        source = self.sample()
        approved = source.parent
        (approved / "alias").symlink_to(source)
        self.start()
        (approved / "late").mkdir(mode=0o700)
        source.rename(approved / "moved")
        source.mkdir(mode=0o700)
        for name in ("late", "alias", "moved", "sample"):
            self.assertEqual(self.request(self.key + b"create " + name.encode()), b"forbidden\n")
        self.assertEqual(self.ok("list"), "")
        self.assertEqual(list((self.root / "workspaces").iterdir()), [])

    def test_writable_by_others_not_accepted(self):
        source = self.sample()
        self.start()
        for path in (source, source / "src", source / "src/data"):
            original = path.stat().st_mode
            path.chmod(original | 0o022)
            self.assertNotEqual(self.command("create", "sample").returncode, 0)
            path.chmod(original)
        self.assertEqual(self.ok("list"), "")

    def test_abandoned_stage_is_discarded_on_restart(self):
        self.sample()
        old = self.start()
        row = self.ok("create", "sample")
        self.ok("stop")
        self.assertEqual(old.wait(timeout=5), 0)
        abandoned = self.root / "workspaces/.import"
        abandoned.mkdir(mode=0o700)
        (abandoned / "tree").mkdir(mode=0o700)
        (abandoned / "tree/partial").write_bytes(b"incomplete")
        self.key = secrets.token_hex(32).encode() + b"\n"
        self.start()
        self.assertFalse(abandoned.exists())
        self.assertEqual(self.ok("list"), row)
        self.ok("create", "sample")

    def test_startup_rejects_alias_without_binding(self):
        source = self.sample()
        (self.root / "workspaces").symlink_to(source)
        self.assertNotEqual(self.command("serve").returncode, 0)
        self.assertFalse(self.socket.exists())

    def test_metadata_is_not_derived_from_workspace_contents(self):
        source = self.sample()
        (source / "receipt").write_bytes(b"forged\n")
        (source / "receipt").chmod(0o600)
        self.start()
        row = self.ok("create", "sample")
        wid = row.split()[1]
        self.assertEqual(self.ok("inspect", wid), row)
        private = self.root / "workspaces" / wid
        receipt = private / "receipt"
        receipt.unlink()
        receipt.symlink_to(private / "tree/receipt")
        for op in (("inspect", wid), ("list",)):
            result = self.command(*op)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(result.stdout, b"")
            self.assertNotIn(b"forged", result.stderr)

    def test_oversize_input_leaves_no_staging_directory(self):
        source = self.sample()
        with (source / "src/data").open("wb") as file:
            file.truncate(64 * 1024 * 1024 + 1)
        self.start()
        self.assertEqual(self.request(self.key + b"create sample"), b"enforcement_unavailable\n")
        self.assertEqual(list((self.root / "workspaces").iterdir()), [])
        self.assertEqual(self.ok("list"), "")

    def test_cli_distinguishes_denial_from_unknown_outcome(self):
        self.start()
        result = self.command("create", "missing")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"forbidden", result.stderr)
        self.assertEqual(result.stdout, b"")

    def test_unauthorized_clients_cannot_query_or_stop(self):
        process = self.start()
        for op in (b"status", b"stop"):
            for key in (b"", secrets.token_hex(32).encode() + b"\n"):
                self.assertEqual(self.request(key + op), b"unauthenticated\n")
        self.assertIsNone(process.poll())
        self.assertEqual(self.command("status").stdout, b"running\n")
        self.assertEqual(self.command("stop").returncode, 0)

    def test_bad_owner_input_fails_before_bind(self):
        for key in (b"", b"short\n", b"z" * 64 + b"\n", self.key + b"extra"):
            self.key = key
            result = self.command("serve")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"owner key", result.stderr)
            self.assertFalse(self.socket.exists())

    def test_insecure_config_fails_before_bind(self):
        self.root.chmod(0o755)
        result = self.command("serve")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"configuration", result.stderr)
        self.assertFalse(self.socket.exists())

    def test_private_socket_and_client_path_checks(self):
        self.start()
        self.assertEqual(self.socket.stat().st_mode & 0o777, 0o600)
        link = self.root / "alias"
        link.symlink_to(self.root)
        for directory in (link, self.root / ".." / self.root.name):
            result = subprocess.run([self.binary, "status", directory],
                                    input=self.key, capture_output=True, timeout=5)
            self.assertIn(b"configuration", result.stderr)
        self.socket.chmod(0o666)
        self.assertNotEqual(self.command("status").returncode, 0)
        self.socket.chmod(0o600)
        self.assertEqual(self.command("stop").returncode, 0)

    def test_invalid_config_does_not_listen_or_echo_config(self):
        for data in (b"", b"request_timeout_ms=0\n", b"request_timeout_ms=5001\n",
                     b"request_timeout_ms=250\nlisten=tcp\n", b"x" * 1024):
            self.config.write_bytes(data)
            result = self.command("serve")
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"workbench.conf", result.stderr)
            self.assertNotIn(b"listen=tcp", result.stderr)
            self.assertFalse(self.socket.exists())

    def test_missing_shared_or_linked_config_denied(self):
        self.config.unlink()
        self.assertIn(b"workbench.conf", self.command("serve").stderr)
        other = self.root / "policy"
        other.write_bytes(b"request_timeout_ms=250\n")
        other.chmod(0o600)
        self.config.symlink_to(other)
        self.assertIn(b"workbench.conf", self.command("serve").stderr)
        self.config.unlink()
        os.link(other, self.config)
        self.assertIn(b"workbench.conf", self.command("serve").stderr)
        self.config.unlink()
        os.mkfifo(self.config, mode=0o600)
        self.assertIn(b"workbench.conf", self.command("serve").stderr)
        self.config.unlink()
        other.rename(self.config)
        self.config.chmod(0o666)
        self.assertIn(b"workbench.conf", self.command("serve").stderr)
        self.assertFalse(self.socket.exists())

    def test_stalled_and_disconnected_clients_do_not_stop_service(self):
        process = self.start()
        with socket.socket(socket.AF_UNIX) as idle:
            idle.settimeout(2)
            idle.connect(str(self.socket))
            idle.sendall(b"partial")
            self.assertEqual(idle.recv(1), b"")
        with socket.socket(socket.AF_UNIX) as gone:
            gone.connect(str(self.socket))
        self.assertEqual(self.command("status").stdout, b"running\n")
        self.assertEqual(self.command("stop").returncode, 0)
        self.assertEqual(process.wait(timeout=5), 0)

    def test_extra_arguments_never_ignored(self):
        self.start()
        result = subprocess.run([self.binary, "stop", self.root, "--listen=tcp"],
                                input=self.key, capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"usage", result.stderr)
        self.assertEqual(self.command("status").stdout, b"running\n")

    def test_duplicate_start_preserves_running_listener(self):
        process = self.start()
        self.assertNotEqual(self.command("serve").returncode, 0)
        self.assertEqual(self.command("stop").returncode, 0)
        self.assertEqual(process.wait(timeout=5), 0)

    def test_stop_preserves_replacement(self):
        process = self.start()
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(5)
            client.connect(str(self.socket))
            self.socket.unlink()
            self.socket.write_bytes(b"preserve")
            client.sendall(self.key + b"stop")
            client.shutdown(socket.SHUT_WR)
            process.wait(timeout=5)
        self.assertEqual(self.socket.read_bytes(), b"preserve")

    def test_closed_protocol_and_size_limit(self):
        self.start()
        for op in (b"start", b"import", b"stop\nstatus", b"stop\x00", b""):
            self.assertEqual(self.request(self.key + op), b"invalid_request\n")
        self.assertEqual(self.request(self.key + b"stop" + b" " * 59), b"")
        self.assertEqual(self.command("status").stdout, b"running\n")

    def test_new_owner_key_after_restart(self):
        old = self.start()
        self.assertEqual(self.command("stop").returncode, 0)
        self.assertEqual(old.wait(timeout=5), 0)
        previous = self.key
        self.key = secrets.token_hex(32).encode() + b"\n"
        self.start()
        self.assertEqual(self.request(previous + b"stop"), b"unauthenticated\n")
        self.assertEqual(self.command("status").stdout, b"running\n")
        self.assertEqual(self.command("stop").returncode, 0)

    def test_installed_lifecycle(self):
        process = self.start()
        self.assertTrue(self.socket.is_socket())
        result = self.command("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"running\n")
        self.assertEqual(self.command("stop").returncode, 0)
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertFalse(self.socket.exists())
        self.assertNotEqual(self.command("status").returncode, 0)


if __name__ == "__main__":
    unittest.main()
