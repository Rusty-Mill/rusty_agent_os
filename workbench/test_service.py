"""Install the actual release binary and exercise its local API as a non-root owner."""

import os
from pathlib import Path
import secrets
import selectors
import socket
import subprocess
import tempfile
import time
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

    def start(self, *, pass_fds=()):
        process = subprocess.Popen([self.binary, "serve", self.root], pass_fds=pass_fds,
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

    def events(self, wid, after=0):
        lines = self.ok("events", wid, str(after)).splitlines()
        rows = [dict(item.split("=", 1) for item in row.split()) for row in lines[:-1]]
        self.assertEqual(lines[-1], f"next {after + len(rows)}")
        return rows

    def agent(self, key, *args, denied=False):
        result = subprocess.run([self.binary, args[0], self.root, *args[1:]], input=key,
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode != 0, denied, (args, result.stderr))
        return result.stdout.decode()

    def test_run_grant_is_private_scoped_ephemeral_and_revocable(self):
        self.sample()
        old = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        other = self.ok("create", "sample").split()[1]
        for ttl in ["0", "3601", "-1", "+1"]:
            self.assertNotEqual(self.command("grant", wid, ttl).returncode, 0)
        key = self.ok("grant", wid, "60").encode()
        self.assertRegex(key, rb"^[0-9a-f]{64}\n$")
        self.assertNotEqual(key, self.key)
        self.assertNotEqual(self.command("grant", wid, "60").returncode, 0)
        self.assertEqual(self.agent(key, "scope"), f"scope {wid} {head} edit-note\n")
        for cmd in ["list", "stop", "status", f"grant {other} 10", f"revoke {wid}",
                    f"inspect {other}", f"events {wid} 0", f"snapshot {wid} {head}"]:
            self.assertEqual(self.request(key + cmd.encode()), b"forbidden\n")
        self.ok("revoke", wid)
        self.agent(key, "scope", denied=True)
        second = self.ok("grant", wid, "60").encode()
        self.assertNotEqual(second, key)
        self.ok("stop")
        old.wait(timeout=5)
        self.start()
        self.agent(second, "scope", denied=True)
        audit = (self.root / "events.log").read_bytes()
        self.assertIn(b"op=grant", audit)
        self.assertIn(b"op=revoke", audit)
        for secret in [key, second, self.key]:
            self.assertNotIn(secret.strip(), audit)

    def test_comment_requires_exact_unmarked_main(self):
        import shutil
        self.install_worker()
        source = self.sample()
        original = (Path(__file__).parent / "src/main.rs").read_bytes()
        cases = [b"", original + b"fn main() {}\n", b"// Workbench: Prior edit.\n" + original,
                 b"/*\n" + original + b"*/", b"\xff" + original, original + bytes(1 << 20)]
        for i, bad in enumerate(cases):
            fixture = shutil.copytree(source, source.parent / str(i))
            (fixture / "src/main.rs").write_bytes(bad)
        self.start()
        for i in range(len(cases)):
            _, wid, head, _ = self.ok("create", str(i)).split()
            key = self.ok("grant-comment", wid, "60").encode()
            self.agent(key, "run", wid, head, "5000", "Handles requests.", denied=True)
            self.assertEqual(self.ok("history", wid), "")
            self.assertFalse(any("run" in row for row in self.events(wid)))
        audit = (self.root / "events.log").read_bytes().splitlines()
        for op in [b"op=grant-comment ", b"op=start "]:
            self.assertEqual(sum(op in row and b"tool=edit-comment " in row for row in audit), len(cases))

    def test_pair_requires_two_pinned_sources(self):
        import shutil
        self.install_worker()
        source = self.sample()
        fixtures = []
        for path in ["src/main.rs", "src/config.rs"]:
            (source / path).write_bytes((Path(__file__).parent / path).read_bytes())
        for path in ["src/main.rs", "src/config.rs"]:
            for missing in [True, False]:
                fixture = shutil.copytree(source, source.parent / str(len(fixtures)))
                fixtures.append(fixture.name)
                if missing:
                    (fixture / path).unlink()
                else:
                    (fixture / path).write_bytes((source / path).read_bytes() + b"\n")
        self.start()
        for name in fixtures:
            _, wid, head, _ = self.ok("create", name).split()
            key = self.ok("grant-pair", wid, "60").encode()
            self.agent(key, "run", wid, head, "5000", "Main sentence.", "Config sentence.", denied=True)
            self.assertEqual(self.ok("history", wid), "")
            self.assertFalse(any("run" in row for row in self.events(wid)))
        self.assertEqual(len(self.ok("list").splitlines()), len(fixtures))

    def test_pair_scope_and_rejection(self):
        self.install_worker()
        source = self.sample()
        paths = ["src/config.rs", "src/main.rs"]
        for path in paths:
            (source / path).write_bytes((Path(__file__).parent / path).read_bytes())
        server = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        main, config = "A " + "a" * 45 + ".", "B " + "b" * 45 + "."
        prefix = f"run {wid} {head} 5000 ".encode()
        for grant in ["grant", "grant-usage", "grant-comment"]:
            key = self.ok(grant, wid, "60").encode()
            self.assertEqual(self.request(key + prefix + f"{main} {config}".encode()), b"forbidden\n")
            self.ok("revoke", wid)
        key = self.ok("grant-pair", wid, "60").encode()
        self.agent(key, "grant-pair", wid, "60", denied=True)
        for text in ["", "First sentence.", "First sentence. bad text.", "Bad. Good text.",
                     "First sentence. Bad  text.", "First sentence. Bad\ntext.",
                     "First sentence. A " + "x" * 46 + ".", "First sentence. Valid text. Extra sentence."]:
            self.assertEqual(self.request(key + prefix + text.encode()), b"forbidden\n")
        self.agent(key, "run", wid, head, "5000", main + " " + config, denied=True)
        self.assertEqual(self.ok("history", wid), "")
        run = self.agent(key, "run", wid, head, "5000", main, config).split()[1]
        self.wait_run(run, "running")
        self.agent(key, "cancel", run)
        self.wait_run(run, "cancelled")
        self.assertEqual(len(self.ok("list").splitlines()), 1)
        run = self.agent(key, "run", wid, head, "5000", main, config).split()[1]
        self.wait_run(run, "completed")
        self.assertEqual(len(self.ok("list").splitlines()), 2)
        _, _, _, checkpoint, child, output = self.agent(key, "result", run).splitlines()[0].split()
        self.agent(key, "accept", run, head, output, denied=True)
        self.agent(key, "reject", run, head, output, denied=True)
        self.ok("revoke", wid)
        other = self.ok("grant-pair", wid, "60").encode()
        self.agent(other, "result", run, denied=True)
        self.agent(other, "accept", run, head, output, denied=True)
        for op in ["accept", "reject"]:
            for target, revision in [(checkpoint, output), (head, checkpoint)]:
                self.assertIn(b"stale_revision", self.command(op, run, target, revision).stderr)
        self.ok("reject", run, head, output)
        self.ok("stop")
        server.wait(timeout=5)
        self.start()
        self.assertEqual(self.ok("preview", run).splitlines()[1:], [
            "M src/config.rs", "M src/main.rs", "+// Workbench: " + config,
            "+// Workbench: " + main, "review rejected"])
        self.assertNotEqual(self.command("accept", run, head, output).returncode, 0)
        self.assertNotEqual(self.command("promote", wid, child, output).returncode, 0)
        for path in paths:
            self.assertEqual((self.root / "workspaces" / wid / "tree" / path).read_bytes(),
                             (source / path).read_bytes())

    def test_version_scope_and_cancel(self):
        self.install_worker()
        source = self.sample() / "src/main.rs"
        original = (Path(__file__).parent / "src/main.rs").read_bytes()
        source.write_bytes(original)
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        prefix = f"run {wid} {head} 5000".encode()
        for grant in ["grant", "grant-usage", "grant-comment", "grant-pair"]:
            key = self.ok(grant, wid, "60").encode()
            for flag in [b" --version", b" -V"]:
                self.assertEqual(self.request(key + prefix + flag), b"forbidden\n")
            self.ok("revoke", wid)
        key = self.ok("grant-version", wid, "60").encode()
        self.agent(key, "grant-version", wid, "60", denied=True)
        for suffix in [b"", b" ", b" -v", b" --Version", b" --version ", b"  -V", b" --version\n",
                       b" -V\0", b" -V --version", b" Text here.", b" One line. Two lines.",
                       b" --version Text here.", b' --version" {}']:
            self.assertEqual(self.request(key + prefix + suffix), b"forbidden\n")
        for args in [(), ("--version ",), ("-v",), ("--version", "-V"), ("-V", "Some text.")]:
            self.agent(key, "run", wid, head, "5000", *args, denied=True)
        path = self.root / "workspaces" / wid / "tree/src/main.rs"
        path.write_bytes(original + b"\n")
        self.agent(key, "run", wid, head, "5000", "-V", denied=True)
        path.write_bytes(original)
        self.assertEqual(self.ok("history", wid), "")
        run = self.agent(key, "run", wid, head, "5000", "-V").split()[1]
        self.wait_run(run, "running")
        self.agent(key, "cancel", run)
        self.wait_run(run, "cancelled")
        self.assertEqual(len(self.ok("list").splitlines()), 1)
        self.assertEqual(path.read_bytes(), original)

    def test_version_review(self):
        self.install_worker()
        source = self.sample() / "src/main.rs"
        original = (Path(__file__).parent / "src/main.rs").read_bytes()
        source.write_bytes(original)
        server = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        key = self.ok("grant-version", wid, "60").encode()
        self.assertEqual(self.agent(key, "scope"), f"scope {wid} {head} edit-version\n")
        tree = self.root / "workspaces"
        parent = tree / wid / "tree/src/main.rs"
        anchor = b"    let op = args.next().ok_or_else(usage)?;\n"
        self.assertEqual(original.count(anchor), 1)
        runs = []
        for flag in ["--version", "-V"]:
            self.assertNotEqual(subprocess.run([self.binary, flag], capture_output=True).returncode, 0)
            patch = (f'    if op == "{flag}" && args.len() == 0 {{\n'
                     '        println!("raosd {}", env!("CARGO_PKG_VERSION"));\n'
                     '        return Ok(());\n    }\n').encode()
            run = self.agent(key, "run", wid, head, "5000", flag).split()[1]
            self.wait_run(run, "completed")
            result = self.agent(key, "result", run).splitlines()
            _, _, _, _, child, output = result[0].split()
            self.assertEqual(result[1:], ["M src/main.rs"])
            expected = original.replace(anchor, anchor + patch)
            self.assertEqual((tree / child / "tree/src/main.rs").read_bytes(), expected)
            self.assertEqual(parent.read_bytes(), original)
            runs.append((run, child, output, flag, expected))
        self.ok("reject", runs[0][0], head, runs[0][2])
        self.ok("stop")
        server.wait(timeout=5)
        self.start()
        for run, child, output, flag, expected in runs:
            review = ["review rejected"] if flag == "--version" else []
            self.assertEqual(self.ok("preview", run).splitlines()[1:],
                             ["M src/main.rs", f"version {flag}"] + review)
            self.assertNotEqual(self.command("promote", wid, child, output).returncode, 0)
        # Matching live and saved copies still must implement the bound choice.
        root = tree / child
        image = root / "history" / output
        live = root / "tree/src/main.rs"
        saved = image.read_bytes()
        image.chmod(0o600)
        image.write_bytes(saved.replace(b'op == "-V"', b'op == "-v"'))
        image.chmod(0o400)
        live.write_bytes(expected.replace(b'op == "-V"', b'op == "-v"'))
        for args in [("result", run), ("preview", run), ("accept", run, head, output)]:
            self.assertNotEqual(self.command(*args).returncode, 0)
        self.assertEqual(parent.read_bytes(), original)
        image.chmod(0o600)
        image.write_bytes(saved)
        image.chmod(0o400)
        live.write_bytes(expected)
        self.ok("accept", run, head, output)
        self.assertEqual(parent.read_bytes(), expected)
        self.assertEqual(source.read_bytes(), original)
        for op in ["accept", "reject"]:
            self.assertIn(b"stale_revision", self.command(op, run, head, output).stderr)

    def test_pair_review(self):
        self.install_worker()
        source = self.sample()
        paths = ["src/config.rs", "src/main.rs"]
        original = [(Path(__file__).parent / path).read_bytes() for path in paths]
        for path, data in zip(paths, original):
            (source / path).write_bytes(data)
        server = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        key = self.ok("grant-pair", wid, "60").encode()
        self.assertEqual(self.agent(key, "scope"), f"scope {wid} {head} edit-pair\n")
        main, config = "Handles arguments.", "Checks root paths."
        lines = ["// Workbench: " + text for text in (config, main)]
        expected = [data.replace(anchor, line.encode() + b"\n" + anchor)
                    for data, anchor, line in zip(original, [b"pub fn validate_root", b"fn main()"], lines)]
        tree = self.root / "workspaces"

        def files(workspace):
            return [(tree / workspace / "tree" / path).read_bytes() for path in paths]

        run = self.agent(key, "run", wid, head, "5000", main, config).split()[1]
        self.wait_run(run, "completed")
        result = self.agent(key, "result", run).splitlines()
        _, _, _, _, child, output = result[0].split()
        self.assertEqual(result[1:], ["M " + path for path in paths])
        self.assertEqual(files(child), expected)
        self.assertEqual(files(wid), original)
        self.assertEqual(self.request(key + f"result {run}".encode()),
                         ("\n".join(result) + "\nok\n").encode())
        self.assertNotEqual(self.command("promote", wid, child, output).returncode, 0)
        self.assertEqual([event["result"] for event in self.events(wid)
                          if event.get("run") == run and event["result"] in ("accepted", "running", "succeeded")],
                         ["accepted", "running", "succeeded"])
        self.ok("stop")
        server.wait(timeout=5)
        self.start()
        self.assertEqual(self.ok("preview", run).splitlines()[1:], result[1:] + ["+" + line for line in lines])
        # Even if the child and its saved image agree, neither an altered
        # second sentence nor a reversal matches the journaled proposal.
        root = tree / child
        image = root / "history" / output
        targets = [image] + [root / "tree" / path for path in paths]
        saved = [path.read_bytes() for path in targets]
        for changes in [[(b"Checks", b"Denies")],
                        [(config.encode(), b"X" * len(config)), (main.encode(), config.encode()),
                         (b"X" * len(config), main.encode())]]:
            image.chmod(0o600)
            for path, data in zip(targets, saved):
                for old, new in changes:
                    data = data.replace(old, new)
                path.write_bytes(data)
            image.chmod(0o400)
            for args in [("result", run), ("preview", run), ("accept", run, head, output),
                         ("promote", wid, child, output)]:
                self.assertNotEqual(self.command(*args).returncode, 0, args)
            self.assertEqual(files(wid), original)
        image.chmod(0o600)
        for path, data in zip(targets, saved):
            path.write_bytes(data)
        image.chmod(0o400)
        self.ok("accept", run, head, output)
        self.assertEqual(files(wid), expected)
        self.assertEqual([(source / path).read_bytes() for path in paths], original)
        for op in ["accept", "reject"]:
            self.assertIn(b"stale_revision", self.command(op, run, head, output).stderr)

    def test_comment_review(self):
        self.install_worker()
        source = self.sample() / "src/main.rs"
        original = (Path(__file__).parent / "src/main.rs").read_bytes()
        source.write_bytes(original)
        server = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        text = "Handles command line requests."
        line = "// Workbench: " + text
        expected = original.replace(b"fn main()", line.encode() + b"\nfn main()")
        for op in ["grant", "grant-usage"]:
            key = self.ok(op, wid, "60").encode()
            self.assertEqual(self.request(key + f"run {wid} {head} 5000 {text}".encode()), b"forbidden\n")
            self.ok("revoke", wid)
        key = self.ok("grant-comment", wid, "60").encode()
        self.assertEqual(self.agent(key, "scope"), f"scope {wid} {head} edit-comment\n")
        self.assertNotEqual(self.command("grant-usage", wid, "60").returncode, 0)
        self.agent(key, "grant-comment", wid, "60", denied=True)
        prefix = key + f"run {wid} {head} 5000".encode()
        self.assertEqual(self.request(prefix), b"forbidden\n")
        for bad in ["", "A " + "a" * 46 + ".", "Bad\nline.", "Bad\rline.", "Bad\x00line.",
                    "Bad\tline.", "Bad é.", "Bad  line.", "/// docs", "//! docs", "#[allow]",
                    "rustfmt: skip", "// Workbench: Test.", "fn main() {}", "src/main.rs", "<script>"]:
            self.assertEqual(self.request(prefix + b" " + bad.encode()), b"forbidden\n")
        self.assertEqual(self.ok("history", wid), "")
        run = self.agent(key, "run", wid, head, "5000", "A " + "a" * 45 + ".").split()[1]
        self.wait_run(run, "running")
        self.agent(key, "cancel", run)
        self.wait_run(run, "cancelled")
        self.assertEqual(len(self.ok("list").splitlines()), 1)
        tree = self.root / "workspaces"
        parent = tree / wid / "tree/src/main.rs"
        for decision in ["reject", "accept"]:
            run = self.agent(key, "run", wid, head, "5000", text).split()[1]
            self.wait_run(run, "completed")
            result = self.agent(key, "result", run).splitlines()
            _, _, _, _, child, output = result[0].split()
            self.assertEqual(result[1:], ["M src/main.rs"])
            self.assertEqual((tree / child / "tree/src/main.rs").read_bytes(), expected)
            self.assertEqual(parent.read_bytes(), original)
            self.agent(key, decision, run, head, output, denied=True)
            self.agent(key, "preview", run, denied=True)
            self.assertEqual(self.ok("preview", run).splitlines()[1:], ["M src/main.rs", "+" + line])
            if decision == "accept":
                self.ok("stop")
                server.wait(timeout=5)
                self.start()
                self.assertEqual(self.ok("preview", run).splitlines()[-1], "+" + line)
                root = tree / child
                image = root / "history" / output
                image.chmod(0o600)
                paths = [image, root / "tree/src/main.rs"]
                for path in paths:
                    path.write_bytes(path.read_bytes().replace(b"Handles command", b"Ignores command"))
                image.chmod(0o400)
                for args in [("preview", run), ("result", run), ("accept", run, head, output)]:
                    self.assertNotEqual(self.command(*args).returncode, 0)
                self.assertEqual(parent.read_bytes(), original)
                image.chmod(0o600)
                for path in paths:
                    path.write_bytes(path.read_bytes().replace(b"Ignores command", b"Handles command"))
                image.chmod(0o400)
            self.ok(decision, run, head, output)
            if decision == "reject":
                self.assertNotEqual(self.command("accept", run, head, output).returncode, 0)
                self.assertEqual(parent.read_bytes(), original)
        self.assertEqual(parent.read_bytes(), expected)
        self.assertEqual(source.read_bytes(), original)

    def test_usage_grant_is_separate(self):
        self.sample()
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        note = self.ok("grant", wid, "60").encode()
        self.agent(note, "grant-usage", wid, "60", denied=True)
        self.assertNotEqual(self.command("grant-usage", wid, "60").returncode, 0)
        self.assertEqual(self.agent(note, "scope"), f"scope {wid} {head} edit-note\n")
        self.ok("revoke", wid)
        for ttl in ["0", "3601", "-1", "+1"]:
            self.assertNotEqual(self.command("grant-usage", wid, ttl).returncode, 0)
        usage = self.ok("grant-usage", wid, "60").encode()
        self.agent(note, "scope", denied=True)
        self.assertEqual(self.agent(usage, "scope"), f"scope {wid} {head} edit-usage\n")
        self.assertNotEqual(self.command("grant", wid, "60").returncode, 0)
        self.ok("revoke", wid)
        self.agent(usage, "scope", denied=True)
        audit = (self.root / "events.log").read_bytes()
        self.assertTrue(any(b"op=grant-usage " in line and b"tool=edit-usage " in line
                            for line in audit.splitlines()))

    def test_usage_denies_bad_preimages_without_note_fallback(self):
        self.install_worker()
        source = self.sample()
        (source / "note").write_bytes(b"not a fallback")
        anchor = b"usage: raosd serve|status|stop|list PRIVATE_DIR"
        cases = [b"missing", anchor * 2, rb"Rusty Agent OS Workbench\n" + anchor,
                 b"\xff" + anchor, anchor + bytes(1 << 20)]
        import shutil
        for i, bad in enumerate(cases):
            fixture = shutil.copytree(source, source.parent / str(i))
            (fixture / "src/main.rs").write_bytes(bad)
        self.start()
        for i in range(len(cases)):
            _, wid, head, _ = self.ok("create", str(i)).split()
            key = self.ok("grant-usage", wid, "60").encode()
            self.assertEqual(self.request(key + f"run {wid} {head} 5000".encode()),
                             b"enforcement_unavailable\n")
            self.assertEqual(self.ok("history", wid), "")
            self.assertFalse(any("run" in row for row in self.events(wid)))
        audit = (self.root / "events.log").read_bytes().splitlines()
        self.assertEqual(sum(b"op=start " in row and b"tool=edit-usage " in row
                             and b"result=enforcement_unavailable" in row for row in audit), len(cases))

    def test_usage_review_checks_bytes_not_only_path(self):
        self.install_worker()
        source = self.sample()
        anchor = b"usage: raosd serve|status|stop|list PRIVATE_DIR"
        (source / "src/main.rs").write_bytes(anchor)
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        key = self.ok("grant-usage", wid, "60").encode()
        run = self.agent(key, "run", wid, head, "5000").split()[1]
        self.wait_run(run, "completed")
        _, _, _, _, child, output = self.ok("result", run).splitlines()[0].split()
        root = self.root / "workspaces" / child
        image = root / "history" / output
        image.chmod(0o600)
        for path in (image, root / "tree/src/main.rs"):
            path.write_bytes(path.read_bytes().replace(b"Rusty Agent", b"Wrong Agent"))
        image.chmod(0o400)
        for args in [("preview", run), ("result", run), ("accept", run, head, output)]:
            self.assertNotEqual(self.command(*args).returncode, 0, args)
        self.assertEqual((root.parent / wid / "tree/src/main.rs").read_bytes(), anchor)

    def test_usage_review_on_workbench_source(self):
        import shutil
        self.install_worker()
        source = self.sample()
        package = Path(__file__).resolve().parent
        shutil.copytree(package / "src", source / "src", dirs_exist_ok=True)
        original = (source / "src/main.rs").read_bytes()
        anchor = b"usage: raosd serve|status|stop|list PRIVATE_DIR"
        expected = original.replace(anchor, rb"Rusty Agent OS Workbench\n" + anchor)
        self.assertNotEqual(original, expected)
        old = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        note = self.ok("grant", wid, "60").encode()
        self.agent(note, "run", wid, head, "5000", denied=True)
        self.ok("revoke", wid)
        key = self.ok("grant-usage", wid, "60").encode()
        self.agent(key, "run", wid, head, "5000", "src/main.rs", denied=True)
        self.assertEqual(self.ok("history", wid), "")
        run = self.agent(key, "run", wid, head, "5000").split()[1]
        self.wait_run(run, "running")
        self.agent(key, "cancel", run)
        self.wait_run(run, "cancelled")
        self.assertEqual(len(self.ok("list").splitlines()), 1)
        tree = self.root / "workspaces"
        target = tree / wid / "tree/src/main.rs"
        for decision in ["reject", "accept"]:
            run = self.agent(key, "run", wid, head, "5000").split()[1]
            self.wait_run(run, "completed")
            result = self.agent(key, "result", run).splitlines()
            self.assertEqual(result[1:], ["M src/main.rs"])
            _, rid, parent, checkpoint, child, output = result[0].split()
            self.assertEqual((rid, parent), (run, wid))
            self.assertIn(checkpoint, self.ok("history", wid))
            self.assertIn(output, self.ok("history", child))
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual((tree / child / "tree/src/main.rs").read_bytes(), expected)
            rows = [r for r in self.events(wid) if r.get("run") == run]
            self.assertEqual(rows[0]["tool"], "edit-usage")
            self.agent(key, "preview", run, denied=True)
            self.agent(key, decision, run, head, output, denied=True)
            self.assertIn(b"stale_revision", self.command(decision, run, head, checkpoint).stderr)
            self.assertEqual(self.ok("preview", run).splitlines()[1:], ["M src/main.rs"])
            self.ok(decision, run, head, output)
            if decision == "reject":
                self.assertNotEqual(self.command("accept", run, head, output).returncode, 0)
                self.assertEqual(target.read_bytes(), original)
        self.assertEqual(target.read_bytes(), expected)
        self.assertEqual((source / "src/main.rs").read_bytes(), original)
        self.assertEqual(self.request(key + f"run {wid} {head} 5000".encode()), b"stale_revision\n")
        self.ok("stop")
        old.wait(timeout=5)
        self.start()
        self.assertEqual(self.ok("result", run).splitlines(), result)

    def install_worker(self):
        install = self.root / "bin"
        install.mkdir(mode=0o700)
        import shutil
        self.binary = Path(shutil.copy(self.binary, install))
        worker = Path(__file__).parent / "src/execution/worker.rs"
        subprocess.run(["rustc", "--edition=2024", "-O", "-Cpanic=abort", worker,
                        "-o", install / "raos-edit"], check=True, timeout=30)

    def edit_fixture(self):
        self.install_worker()
        original = self.sample() / "note"
        original.write_bytes(b"private input\n")
        original.chmod(0o600)
        server = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        key = self.ok("grant", wid, "60").encode()
        return server, wid, head, key, original

    def wait_run(self, run, expected):
        for _ in range(200):
            state = self.ok("status-run", run).split()[2]
            if state == expected:
                return
            self.assertIn(state, ["accepted", "running", "stopping"])
            time.sleep(.015)
        self.fail(f"run stuck in {state}")

    def test_run_publishes_only_reviewable_branch_and_replays(self):
        old, wid, head, key, original = self.edit_fixture()
        reply = self.agent(key, "run", wid, head, "5000")
        self.assertRegex(reply, r"^run [0-9a-f]{32}\n$")
        run = reply.split()[1]
        self.assertIn(self.agent(key, "status-run", run).split()[2], ["accepted", "running"])
        self.assertIn(b"busy", self.command("snapshot", wid, head).stderr)
        self.agent(key, "run", wid, head, "5000", denied=True)
        self.wait_run(run, "completed")
        result = self.agent(key, "result", run)
        self.assertNotIn("private input", result)
        self.assertEqual(result.splitlines()[1:], ["M note"])
        _, rid, parent, checkpoint, child, revision = result.splitlines()[0].split()
        self.assertEqual((rid, parent), (run, wid))
        self.assertNotEqual(wid, child)
        self.assertIn(checkpoint, self.ok("history", wid))
        self.assertIn(revision, self.ok("history", child))
        tree = self.root / "workspaces"
        self.assertEqual((tree / wid / "tree/note").read_bytes(), original.read_bytes())
        self.assertEqual((tree / child / "tree/note").read_bytes(), b"private input\nedited by Workbench\n")
        self.assertEqual((tree / child / "tree/src/data").read_bytes(), b"original\x00")
        rows = [r for r in self.events(wid) if r.get("run") == run]
        self.assertEqual([r["result"] for r in rows], ["accepted", "running", "exited", "succeeded"])
        self.assertNotEqual(rows[0]["subject"], "owner")
        self.assertEqual(rows[-1]["output_revision"], revision)
        self.ok("stop")
        old.wait(timeout=5)
        self.start()
        self.assertEqual(self.ok("result", run), result)
        self.ok("promote", wid, child, revision)
        self.assertEqual((tree / wid / "tree/note").read_bytes(), b"private input\nedited by Workbench\n")
        self.assertEqual(original.read_bytes(), b"private input\n")

    def test_run_cancel_is_scoped_reaped_and_audited(self):
        _, wid, head, key, _ = self.edit_fixture()
        _, other, foreign, _ = self.ok("create", "sample").split()
        peer = self.ok("grant", other, "60").encode()
        self.agent(key, "run", other, foreign, "5000", denied=True)
        self.agent(key, "run", wid, foreign, "5000", denied=True)
        for wall in ["0", "5001", "+100", "1.0"]:
            self.agent(key, "run", wid, head, wall, denied=True)
        self.assertEqual(len(self.events(wid)), 1)
        run = self.agent(key, "run", wid, head, "5000").split()[1]
        self.wait_run(run, "running")
        for op in ["status-run", "cancel", "result"]:
            self.agent(peer, op, run, denied=True)
        self.agent(key, "cancel", run)
        self.wait_run(run, "cancelled")
        self.agent(key, "cancel", run)
        self.agent(key, "result", run, denied=True)
        rows = [r for r in self.events(wid) if r.get("run") == run]
        self.assertEqual([r["result"] for r in rows], ["accepted", "running", "stopping", "cancelled"])
        self.assertEqual(rows[2]["grant"], rows[0]["cancel_grant"])
        self.assertNotEqual(rows[2]["grant"], rows[0]["grant"])
        self.assertEqual(len(self.ok("list").splitlines()), 2)
        run = self.agent(key, "run", wid, head, "5000").split()[1]
        self.ok("cancel", run)
        self.wait_run(run, "cancelled")
        rows = [r for r in self.events(wid) if r.get("op") == "cancel"]
        self.assertEqual(rows[-1]["subject"], "owner")

    def test_run_timeout_revoke_expiry_and_stale_fail_closed(self):
        _, wid, head, key, original = self.edit_fixture()
        run = self.agent(key, "run", wid, head, "50").split()[1]
        self.wait_run(run, "timed_out")
        rev = self.ok("history", wid).split()[2]
        new = self.ok("restore", wid, head, rev).split()[2]
        self.assertEqual(self.request(key + f"run {wid} {head} 5000".encode()), b"stale_revision\n")
        run = self.agent(key, "run", wid, new, "5000").split()[1]
        self.wait_run(run, "running")
        self.assertIn(b"busy", self.command("restore", wid, new, rev).stderr)
        self.ok("revoke", wid)
        self.wait_run(run, "denied")
        self.agent(key, "status-run", run, denied=True)
        newkey = self.ok("grant", wid, "1").encode()
        self.agent(newkey, "status-run", run, denied=True)
        time.sleep(.65)
        run = self.agent(newkey, "run", wid, new, "5000").split()[1]
        self.wait_run(run, "denied")
        self.agent(newkey, "scope", denied=True)
        fresh = self.ok("grant", wid, "60").encode()
        run = self.agent(fresh, "run", wid, new, "5000").split()[1]
        self.wait_run(run, "running")
        (self.root / "workspaces" / wid / "tree/note").write_bytes(b"drift")
        self.wait_run(run, "failed")
        self.assertEqual(len(self.ok("list").splitlines()), 1)
        self.assertEqual(original.read_bytes(), b"private input\n")
        results = [r["result"] for r in self.events(wid)]
        for expected in ("expired", "revoked", "timed_out", "failed"):
            self.assertIn(expected, results)

    def test_run_interrupted_supervision_quarantines_writes(self):
        server, wid, head, key, _ = self.edit_fixture()
        run = self.agent(key, "run", wid, head, "5000").split()[1]
        self.wait_run(run, "running")
        server.kill()
        server.wait(timeout=5)
        self.socket.unlink()
        self.start()
        self.wait_run(run, "unknown")
        self.assertIn(b"enforcement_unavailable", self.command("snapshot", wid, head).stderr)
        self.assertEqual(len(self.ok("list").splitlines()), 1)
        self.assertIn(b"enforcement_unavailable", self.command("status").stderr)

    def test_run_refuses_unsafe_or_excess_input_without_history_growth(self):
        _, wid, head, key, _ = self.edit_fixture()
        tree = self.root / "workspaces" / wid / "tree"
        note = tree / "note"
        note.unlink()
        note.symlink_to("src/data")
        self.agent(key, "run", wid, head, "5000", denied=True)
        note.unlink()
        note.write_bytes(b"x" * 4096)
        note.chmod(0o600)
        self.agent(key, "run", wid, head, "5000", denied=True)
        note.write_bytes(b"small")
        (tree / "src/data").write_bytes(b"x" * (1 << 20))
        self.agent(key, "run", wid, head, "5000", denied=True)
        self.assertEqual(self.ok("history", wid), "")
        self.assertEqual(len(self.events(wid)), 1)
        (tree / "src/data").write_bytes(b"small")
        (self.binary.parent / "raos-edit").unlink()
        for _ in range(8):
            run = self.agent(key, "run", wid, head, "5000").split()[1]
            self.wait_run(run, "failed")
        self.agent(key, "run", wid, head, "5000", denied=True)
        self.assertNotIn("running", [r["result"] for r in self.events(wid)])
        self.assertEqual(len(self.ok("list").splitlines()), 1)

    def test_run_audit_failure_after_worker_exit_prevents_publication(self):
        self.late_control(audit_failure=True)

    def test_run_cancel_after_worker_exit_before_publication(self):
        self.late_control(audit_failure=False)

    def late_control(self, audit_failure):
        server, wid, head, key, _ = self.edit_fixture()
        self.ok("stop")
        server.wait(timeout=5)
        self.config.write_bytes(b"request_timeout_ms=2000\n")
        self.start()
        key = self.ok("grant", wid, "60").encode()
        run = self.agent(key, "run", wid, head, "5000").split()[1]
        self.wait_run(run, "running")
        # The serialized service is reading this frame while the independent
        # supervisor finishes. Cancellation wins before the main-loop commit.
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(3)
            client.connect(str(self.socket))
            client.sendall(self.key + b"status" if audit_failure else key + f"cancel {run}".encode())
            time.sleep(.7)
            audit = self.root / "events.log"
            if audit_failure:
                audit.chmod(0o644)
            client.shutdown(socket.SHUT_WR)
            self.assertIn(b"enforcement_unavailable" if audit_failure else b"stopping", client.recv(256))
            audit.chmod(0o600)
        if audit_failure:
            self.assertIn(self.ok("status-run", run).split()[2], ["failed", "unknown"])
        else:
            self.wait_run(run, "cancelled")
        self.assertEqual(len(self.ok("list").splitlines()), 1)

    def test_run_audit_loss_prevents_publication(self):
        _, wid, head, key, _ = self.edit_fixture()
        run = self.agent(key, "run", wid, head, "5000").split()[1]
        self.wait_run(run, "running")
        audit = self.root / "events.log"
        audit.chmod(0o644)
        self.assertNotEqual(self.command("status").returncode, 0)
        time.sleep(.65)
        audit.chmod(0o600)
        self.assertEqual(len(self.ok("list").splitlines()), 1)
        self.wait_run(run, "unknown")
        self.assertNotEqual(self.command("status").returncode, 0)

    def test_run_recovers_committed_child_before_success_record(self):
        old, wid, head, key, _ = self.edit_fixture()
        run = self.agent(key, "run", wid, head, "5000").split()[1]
        self.wait_run(run, "completed")
        expected = self.ok("result", run)
        self.ok("stop")
        old.wait(timeout=5)
        # Recreate process interruption just after the child rename.
        journal = self.root / "events.log"
        rows = journal.read_bytes().splitlines(keepends=True)
        self.assertIn(b"result=succeeded", rows[-1])
        self.assertIn(b"result=committed", rows[-2])
        self.assertIn(b"result=prepared", rows[-3])
        data = b"".join(rows[:-2])
        digest = 14695981039346656037
        for byte in data:
            digest = ((digest ^ byte) * 1099511628211) % (1 << 64)
        (self.root / "events.head").write_text(f"v1 {len(data)} {digest}\n")
        for _ in range(2):
            server = self.start()
            self.wait_run(run, "completed")
            self.assertEqual(self.ok("result", run), expected)
            self.assertEqual(len(self.ok("list").splitlines()), 2)
            self.assertEqual([r["result"] for r in self.events(wid)].count("succeeded"), 1)
            self.ok("stop")
            server.wait(timeout=5)

    def test_events_replay_after_restart_and_restore(self):
        self.sample()
        old = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        other = self.ok("create", "sample").split()[1]
        rev = self.ok("snapshot", wid, head).split()[2]
        new = self.ok("restore", wid, head, rev).split()[2]
        rows = self.events(wid)
        self.assertEqual([r["seq"] for r in rows], ["1", "2", "3"])
        self.assertEqual([r["op"] for r in rows], ["create", "snapshot", "restore"])
        self.assertEqual([r["revision"] for r in rows], [head, rev, new])
        self.assertEqual(len({r["request_id"] for r in rows}), 3)
        for r in rows:
            self.assertEqual((r["subject"], r["grant"], r["workspace"], r["result"]),
                             ("owner", "owner", wid, "committed"))
            self.assertGreater(int(r["time_ms"]), 0)
        self.assertNotIn(other, str(rows))
        self.ok("stop")
        self.assertEqual(old.wait(timeout=5), 0)
        self.start()
        self.assertEqual(self.events(wid, 1), rows[1:])
        self.assertEqual(self.events(wid, 3), [])
        self.assertIn(b"invalid_request", self.command("events", wid, "4").stderr)
        self.assertIn(b"forbidden", self.command("events", "0" * 32, "0").stderr)

    def test_events_private_denials_and_no_evidence_injection(self):
        self.sample()
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        rev = self.ok("snapshot", wid, head).split()[2]
        self.ok("restore", wid, head, rev)
        before = self.events(wid)
        self.assertIn(b"stale_revision", self.command("snapshot", wid, head).stderr)
        unknown = "f" * 32
        self.assertIn(b"forbidden", self.command("events", unknown, "0").stderr)
        self.assertEqual(self.request(b"bogus-key"), b"unauthenticated\n")
        for cmd in ["verified SECRET", "append SECRET", f"events {wid} 0 SECRET",
                    f"events {wid} -1", f"events {wid} +1", f"events {wid} 18446744073709551616"]:
            self.assertEqual(self.request(self.key + cmd.encode()), b"invalid_request\n")
        self.assertEqual(self.events(wid), before)
        audit = (self.root / "events.log").read_bytes()
        for code in (b"invalid_request", b"unauthenticated", b"forbidden", b"stale_revision"):
            self.assertIn(b"kind=decision result=" + code, audit)
        for secret in (b"SECRET", b"bogus-key", self.key.strip(), unknown.encode()):
            self.assertNotIn(secret, audit)

    def test_events_bad_audit_blocks_reads_and_publication(self):
        self.sample()
        old = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        journal = self.root / "events.log"
        self.assertEqual(journal.stat().st_mode & 0o777, 0o600)
        journal.chmod(0o644)
        for args in [("status",), ("inspect", wid), ("events", wid, "0"), ("create", "sample"),
                     ("snapshot", wid, head), ("inspect", "0" * 32)]:
            self.assertIn(b"enforcement_unavailable", self.command(*args).stderr)
        self.assertEqual([p.name for p in (self.root / "workspaces").iterdir()], [wid])
        self.assertFalse((self.root / "workspaces" / wid / "history").exists())
        self.ok("stop")
        old.wait(timeout=5)
        journal.chmod(0o600)
        journal.write_bytes(journal.read_bytes()[:-1])
        self.assertNotEqual(self.command("serve").returncode, 0)
        self.assertFalse(self.socket.exists())

    def test_events_reconcile_interrupted_publication_once(self):
        self.sample()
        server = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        rev = self.ok("snapshot", wid, head).split()[2]
        expected = self.events(wid)
        self.ok("stop")
        server.wait(timeout=5)
        # Reproduce a crash after checkpoint rename but before the result's
        # anchor rename. Leave a partial uncommitted record in the data file.
        journal = self.root / "events.log"
        prefix = journal.read_bytes().splitlines(keepends=True)[:-1]
        self.assertIn(b"result=prepared", prefix[-1])
        self.assertIn(rev.encode(), prefix[-1])
        data = b"".join(prefix)
        digest = 14695981039346656037
        for byte in data:
            digest = ((digest ^ byte) * 1099511628211) % (1 << 64)
        (self.root / "events.head").write_text(f"v1 {len(data)} {digest}\n")
        journal.write_bytes(data + b"workspace=partial")
        for _ in range(2):
            server = self.start()
            rows = self.events(wid)
            self.assertEqual([r["request_id"] for r in rows], [r["request_id"] for r in expected])
            self.assertEqual(rows[-1]["revision"], rev)
            self.ok("stop")
            server.wait(timeout=5)
        self.assertNotIn(b"partial", journal.read_bytes())

    def test_events_page_boundary_and_raw_socket_cursor(self):
        self.sample()
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        for _ in range(64):
            self.ok("snapshot", wid, head)
        self.assertEqual([int(row["seq"]) for row in self.events(wid)], list(range(1, 65)))
        page = self.ok("events", wid, "64")
        self.assertIn("seq=65 ", page)
        self.assertTrue(page.endswith("next 65\n"))
        self.assertEqual(self.request(self.key + f"events {wid} 64".encode()),
                         page.encode() + b"ok\n")
        self.assertEqual(self.request(self.key + f"events {wid} ".encode() + b"0" * 21),
                         b"invalid_request\n")

    def test_events_missing_journal_cannot_reset_a_live_cursor(self):
        self.sample()
        server = self.start()
        self.ok("create", "sample")
        self.ok("stop")
        server.wait(timeout=5)
        for name in ("events.log", "events.head"):
            (self.root / name).unlink()
        # A lost log is not a pre-event installation. No fresh timeline.
        self.assertNotEqual(self.command("serve").returncode, 0)
        self.assertFalse(self.socket.exists())

    def test_events_branch_and_promotion_link_only_committed_revisions(self):
        self.sample()
        self.start()
        _, parent, head, _ = self.ok("create", "sample").split()
        base = self.ok("snapshot", parent, head).split()[2]
        _, child, first, _ = self.ok("branch", parent, base).split()
        candidate = self.ok("snapshot", child, first).split()[2]
        new = self.ok("promote", parent, child, candidate).split()[2]
        origin, checkpoint = self.events(child)
        self.assertEqual((origin["op"], origin["parent"], origin["checkpoint"], origin["revision"]),
                         ("branch", parent, base, first))
        self.assertEqual(checkpoint["revision"], candidate)
        change, = self.events(parent, 2)
        self.assertEqual((change["op"], change["child"], change["checkpoint"], change["revision"]),
                         ("promote", child, candidate, new))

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

    def test_checkpoint_receipts_survive_restart(self):
        self.sample()
        old = self.start()
        row = self.ok("create", "sample")
        _, wid, head, _ = row.split()
        self.assertEqual(self.ok("history", wid), "")
        receipts = []
        for seq in (1, 2):
            receipt = self.ok("snapshot", wid, head)
            self.assertRegex(receipt, rf"^snapshot {wid} [0-9a-f]{{32}} {head} {seq} [1-9][0-9]*\n$")
            revision = receipt.split()[2]
            image = self.root / "workspaces" / wid / "history" / revision
            self.assertEqual(image.stat().st_mode & 0o777, 0o400)
            self.assertIn(b"original\x00", image.read_bytes())
            receipts.append(receipt)
        self.assertNotEqual(receipts[0].split()[2], receipts[1].split()[2])
        self.ok("stop")
        self.assertEqual(old.wait(timeout=5), 0)
        self.key = secrets.token_hex(32).encode() + b"\n"
        self.start()
        self.assertEqual(self.ok("history", wid), "".join(receipts))
        self.assertEqual(self.ok("inspect", wid), row)

    def test_branch_is_an_independent_copy_of_the_named_checkpoint(self):
        source = self.sample()
        old = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        store = self.root / "workspaces"
        tree = store / wid / "tree"
        odd = os.fsdecode(b"line\n\xff")
        (tree / odd).write_bytes(b"\x00\xff")
        (tree / odd).chmod(0o751)
        (tree / "empty").chmod(0o550)
        rev = self.ok("snapshot", wid, head).split()[2]
        (tree / odd).unlink()
        (tree / "src/data").write_bytes(b"later")
        fork = self.ok("branch", wid, rev)
        _, child, first, name = fork.split()
        self.assertNotEqual(child, wid)
        self.assertNotEqual(first, head)
        self.assertEqual(name, "sample")
        copy = store / child / "tree"
        self.assertEqual((copy / odd).read_bytes(), b"\x00\xff")
        self.assertEqual((copy / odd).stat().st_mode & 0o777, 0o751)
        self.assertEqual((copy / "empty").stat().st_mode & 0o777, 0o550)
        self.assertEqual((copy / "src/data").read_bytes(), b"original\x00")
        (copy / "src/data").write_bytes(b"child")
        self.assertEqual((tree / "src/data").read_bytes(), b"later")
        self.assertEqual((source / "src/data").read_bytes(), b"original\x00")
        self.assertEqual(self.ok("history", child), "")
        self.assertIn(b"forbidden", self.command("branch", child, rev).stderr)
        self.ok("stop")
        self.assertEqual(old.wait(timeout=5), 0)
        self.start()
        self.assertEqual(self.ok("inspect", child), fork)
        self.assertEqual(self.ok("evidence", child), f"branch {child} {first} {wid} {head} {rev}\n")

    def test_restore_preserves_unsaved_state_and_current_authority(self):
        source = self.sample()
        old = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        private = self.root / "workspaces" / wid
        tree = private / "tree"
        (tree / "src/data").chmod(0o750)
        (tree / "src").chmod(0o550)
        (tree / "workbench.conf").touch(mode=0o600)
        baseline = self.ok("snapshot", wid, head)
        rev = baseline.split()[2]
        fork = self.ok("branch", wid, rev)
        sibling = self.root / "workspaces" / fork.split()[1] / "tree/src/data"
        sibling.write_bytes(b"sibling")
        (tree / "src").chmod(0o700)
        (tree / "src/data").rename(tree / "failed")
        (tree / "empty").rmdir()
        bad = self.ok("snapshot", wid, head)
        (tree / "failed").write_bytes(b"unsaved\x00")
        (tree / "extra").mkdir(mode=0o700)
        images = {p: p.read_bytes() for p in (private / "history").iterdir()}
        self.ok("stop")
        self.assertEqual(old.wait(timeout=5), 0)
        old_key = self.key
        self.key = secrets.token_hex(32).encode() + b"\n"
        self.config.write_bytes(b"request_timeout_ms=444\n")
        audit = self.root / "audit"
        audit.write_bytes(b"protected")
        server = self.start()
        cmd = f"restore {wid} {head} {rev}".encode()
        self.assertEqual(self.request(old_key + cmd), b"unauthenticated\n")
        result = self.ok("restore", wid, head, rev)
        new = result.split()[2]
        self.assertNotEqual(head, new)
        self.assertEqual(result, self.ok("inspect", wid))
        self.assertEqual((tree / "src/data").read_bytes(), b"original\x00")
        self.assertEqual((tree / "src/data").stat().st_mode & 0o777, 0o750)
        self.assertEqual((tree / "src").stat().st_mode & 0o777, 0o550)
        self.assertTrue((tree / "empty").is_dir())
        self.assertFalse((tree / "failed").exists())
        self.assertFalse((tree / "extra").exists())
        self.assertEqual(self.config.read_bytes(), b"request_timeout_ms=444\n")
        self.assertEqual(self.request(old_key + b"list"), b"unauthenticated\n")
        self.assertEqual(audit.read_bytes(), b"protected")
        history = self.ok("history", wid)
        self.assertTrue(history.startswith(baseline + bad))
        saved = history.splitlines()[2].split()[2]
        self.assertIn("M failed", self.ok("diff", wid, bad.split()[2], saved))
        self.assertEqual({p: p.read_bytes() for p in images}, images)
        evidence = self.ok("evidence", wid)
        self.assertEqual(evidence, f"restore {wid} {head} {new} {saved} {wid} {rev}\n")
        self.assertEqual(self.request(self.key + cmd), b"stale_revision\n")
        self.assertIn(b"stale_revision", self.command("snapshot", wid, head).stderr)
        self.assertEqual(self.ok("history", wid), history)
        now = self.ok("snapshot", wid, new).split()[2]
        self.assertEqual(self.ok("diff", wid, rev, now), "")
        self.ok("stop")
        self.assertEqual(server.wait(timeout=5), 0)
        self.start()
        self.assertEqual(self.ok("inspect", wid), result)
        self.ok("restore", wid, new, saved)
        self.assertEqual((tree / "failed").read_bytes(), b"unsaved\x00")
        self.assertTrue((tree / "extra").is_dir())
        self.assertTrue(self.ok("evidence", wid).startswith(evidence))
        self.assertEqual(sibling.read_bytes(), b"sibling")
        self.assertEqual((source / "src/data").read_bytes(), b"original\x00")

    def test_promote_requires_clean_unchanged_parent_and_reviewed_child(self):
        original = self.sample()
        old = self.start()
        _, parent, head, _ = self.ok("create", "sample").split()
        base = self.ok("snapshot", parent, head).split()[2]
        _, child, fork_head, _ = self.ok("branch", parent, base).split()
        _, sibling, other, _ = self.ok("branch", parent, base).split()
        store = self.root / "workspaces"
        target = store / parent / "tree/src/data"
        proposed = store / child / "tree/src/data"
        proposed.write_bytes(b"accepted\x00")
        proposed.chmod(0o750)
        rev = self.ok("snapshot", child, fork_head).split()[2]
        self.ok("stop")
        self.assertEqual(old.wait(timeout=5), 0)
        self.key = secrets.token_hex(32).encode() + b"\n"
        self.start()
        args = ("promote", parent, child, rev)
        before = self.ok("history", parent)
        self.assertEqual(self.request(b"x" * 64 + b"\n" + " ".join(args).encode()), b"unauthenticated\n")
        for wrong in ((sibling, child, rev), (parent, child, base),
                      (parent, sibling, rev), (parent, parent, base)):
            self.assertIn(b"forbidden", self.command("promote", *wrong).stderr)
        for file in (target, proposed):
            contents = file.read_bytes()
            file.write_bytes(b"new edits")  # same size; neither live edit moves a head
            self.assertIn(b"stale_revision", self.command(*args).stderr)
            self.assertEqual(file.read_bytes(), b"new edits")
            file.write_bytes(contents)
        target.chmod(0o700)
        self.assertIn(b"stale_revision", self.command(*args).stderr)
        target.chmod(0o600)
        extra = target.parent / "extra"
        extra.mkdir(mode=0o700)
        self.assertIn(b"stale_revision", self.command(*args).stderr)
        extra.rmdir()
        self.assertEqual(self.ok("history", parent), before)
        self.assertEqual(self.ok("evidence", parent), "")
        result = self.ok(*args)
        new = result.split()[2]
        self.assertNotEqual(head, new)
        self.assertEqual(result, self.ok("inspect", parent))
        self.assertEqual(target.read_bytes(), b"accepted\x00")
        self.assertEqual(target.stat().st_mode & 0o777, 0o750)
        self.assertNotEqual(target.stat().st_ino, proposed.stat().st_ino)
        self.assertEqual((original / "src/data").read_bytes(), b"original\x00")
        self.assertEqual((store / sibling / "tree/src/data").read_bytes(), b"original\x00")
        saved = self.ok("history", parent).splitlines()[-1].split()[2]
        self.assertEqual(self.ok("diff", parent, base, saved), "")
        self.assertEqual(self.ok("evidence", parent), f"promote {parent} {head} {new} {saved} {child} {rev}\n")
        # Returning to identical bytes does not resurrect an old fork point.
        self.ok("restore", parent, new, base)
        self.assertIn(b"stale_revision", self.command(*args).stderr)
        self.assertIn(b"stale_revision", self.command("promote", parent, sibling,
                      self.ok("snapshot", sibling, other).split()[2]).stderr)
        self.assertEqual(target.read_bytes(), b"original\x00")
        self.assertEqual(proposed.read_bytes(), b"accepted\x00")

    def test_restore_paths_longer_than_a_single_syscall(self):
        self.sample()
        server = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        tree = self.root / "workspaces" / wid / "tree"
        component = "deep" * 55

        def descend(create=False):
            fd = os.open(tree, os.O_DIRECTORY)
            try:
                for _ in range(21):
                    if create:
                        os.mkdir(component, 0o700, dir_fd=fd)
                    child = os.open(component, os.O_DIRECTORY, dir_fd=fd)
                    os.close(fd)
                    fd = child
                return fd
            except BaseException:
                os.close(fd)
                raise

        fd = descend(True)
        os.close(fd)
        rev = self.ok("snapshot", wid, head).split()[2]
        fd = descend()
        try:
            os.mkdir("edit", 0o700, dir_fd=fd)
        finally:
            os.close(fd)
        result = self.ok("restore", wid, head, rev)
        fd = descend()
        try:
            self.assertEqual(os.listdir(fd), [])
        finally:
            os.close(fd)
        self.assertFalse((self.root / "workspaces/.import").exists())
        self.ok("stop")
        self.assertEqual(server.wait(timeout=5), 0)
        self.start()
        self.assertEqual(self.ok("inspect", wid), result)

    def test_interrupted_restore_drops_staged_backup_not_live_state(self):
        import resource
        import signal

        self.sample()
        server = self.start()
        row = self.ok("create", "sample")
        _, wid, head, _ = row.split()
        private = self.root / "workspaces" / wid
        file = private / "tree/src/data"
        file.write_bytes(b"checkpoint" * 8192)
        before = self.ok("snapshot", wid, head)
        rev = before.split()[2]
        file.write_bytes(b"unsaved")
        resource.prlimit(server.pid, resource.RLIMIT_CORE, (0, 0))
        resource.prlimit(server.pid, resource.RLIMIT_FSIZE, (4096, 4096))
        self.assertNotEqual(self.command("restore", wid, head, rev).returncode, 0)
        self.assertEqual(server.wait(timeout=5), -signal.SIGXFSZ)
        stage = private.parent / ".import"
        self.assertEqual((stage / "tree/src/data").stat().st_size, 4096)
        self.assertEqual(len(list((stage / "history").iterdir())), 2)
        self.assertEqual((private / "history" / rev).stat().st_nlink, 2)
        self.socket.unlink()
        self.key = secrets.token_hex(32).encode() + b"\n"
        self.start()
        self.assertFalse(stage.exists())
        self.assertEqual(file.read_bytes(), b"unsaved")
        self.assertEqual(self.ok("inspect", wid), row)
        self.assertEqual(self.ok("history", wid), before)
        self.assertEqual(self.ok("evidence", wid), "")
        self.ok("restore", wid, head, rev)
        self.assertEqual(file.read_bytes(), b"checkpoint" * 8192)

    def test_missing_transition_cannot_resurrect_a_stale_head(self):
        self.sample()
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        rev = self.ok("snapshot", wid, head).split()[2]
        _, child, first, _ = self.ok("branch", wid, rev).split()
        candidate = self.ok("snapshot", child, first).split()[2]
        self.ok("restore", wid, head, rev)
        (self.root / "workspaces" / wid / "change-1").unlink()
        for args in (("inspect", wid), ("evidence", wid), ("promote", wid, child, candidate)):
            self.assertIn(b"enforcement_unavailable", self.command(*args).stderr)

    def test_revision_scope_bad_live_tree_and_old_candidate_fail_closed(self):
        self.sample()
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        baseline = self.ok("snapshot", wid, head)
        rev = baseline.split()[2]
        _, child, first, _ = self.ok("branch", wid, rev).split()
        proposal = self.ok("snapshot", child, first).split()[2]
        for cmd in (f"branch {wid} {rev}", f"evidence {child}"):
            self.assertEqual(self.request(b"x" * 64 + b"\n" + cmd.encode()), b"unauthenticated\n")
        for cmd in (f"restore {wid} {first} {rev}", f"restore {wid} {head} {proposal}",
                    f"branch {wid} {proposal}"):
            self.assertEqual(self.request(self.key + cmd.encode()), b"forbidden\n")
        for cmd in (f"restore {wid} {head} ../", f"promote {wid} {child}", f"branch {wid} /tmp"):
            self.assertEqual(self.request(self.key + cmd.encode()), b"invalid_request\n")
        private = self.root / "workspaces" / wid
        link = private / "tree/bad"
        link.symlink_to(self.config)
        for args in (("restore", wid, head, rev), ("promote", wid, child, proposal)):
            self.assertIn(b"enforcement_unavailable", self.command(*args).stderr)
            self.assertTrue(link.is_symlink())
            self.assertFalse((private.parent / ".import").exists())
        link.unlink()
        origin = self.ok("evidence", child)
        new = self.ok("restore", child, first, proposal).split()[2]
        self.assertTrue(self.ok("evidence", child).startswith(origin))
        self.assertIn(b"stale_revision", self.command("promote", wid, child, proposal).stderr)
        self.assertEqual(self.ok("history", wid), baseline)
        self.assertEqual(self.ok("evidence", wid), "")
        fresh = self.ok("snapshot", child, new).split()[2]
        self.ok("promote", wid, child, fresh)

    def test_diff_after_restart_uses_only_committed_trees(self):
        self.sample()
        old = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        tree = self.root / "workspaces" / wid / "tree"
        (tree / "remove").write_bytes(b"gone")
        (tree / "old").write_bytes(b"moves")
        (tree / "mode").write_bytes(b"executable")
        (tree / "folder").mkdir(mode=0o700)
        (tree / "folder/a").write_bytes(b"unchanged")
        for path in ("remove", "old", "mode", "folder/a"):
            (tree / path).chmod(0o600)
        a = self.ok("snapshot", wid, head).split()[2]
        (tree / "remove").unlink()
        (tree / "src/data").write_bytes(b"modified\x00")  # same length
        (tree / "empty").rmdir()
        (tree / "folder").rename(tree / "moved")
        (tree / "old").rename(tree / "new name")
        (tree / "mode").chmod(0o700)
        (tree / "src/empty").mkdir(mode=0o755)
        (tree / "src/empty").chmod(0o755)
        added = tree / os.fsdecode(b"add\n%\xff")
        added.write_bytes(b"added")
        added.chmod(0o600)
        b = self.ok("snapshot", wid, head).split()[2]
        (tree / "old").write_bytes(b"later")
        (tree / "src/data").unlink()
        self.ok("stop")
        self.assertEqual(old.wait(timeout=5), 0)
        self.key = secrets.token_hex(32).encode() + b"\n"
        self.start()
        self.assertEqual(self.ok("diff", wid, a, a), "")
        changes = self.ok("diff", wid, a, b)
        self.assertCountEqual(changes.splitlines(), [
            "A add%0A%25%FF", "A src/empty/", "D empty/", "D remove",
            "M mode", "M src/data", "R old new%20name", "R folder/ moved/",
        ])
        self.assertEqual(self.ok("diff", wid, a, b), changes)
        self.assertIn("R new%20name old\n", self.ok("diff", wid, b, a))

    def test_diff_large_escaped_output_and_ambiguous_moves(self):
        self.sample()
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        tree = self.root / "workspaces" / wid / "tree"
        for name in ("one", "two"):
            (tree / name).touch(mode=0o600)
        a = self.ok("snapshot", wid, head).split()[2]
        (tree / "one").rename(tree / "three")
        (tree / "two").unlink()
        expected = ["D one", "D two", "A three"]
        for i in range(180):
            (tree / ("%" * 180 + str(i))).mkdir(mode=0o700)
            expected.append("A " + "%25" * 180 + str(i) + "/")
        b = self.ok("snapshot", wid, head).split()[2]
        self.assertCountEqual(self.ok("diff", wid, a, b).splitlines(), expected)

    def test_history_does_not_require_a_live_tree(self):
        self.sample()
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        row = self.ok("snapshot", wid, head)
        rev = row.split()[2]
        (self.root / "workspaces" / wid / "tree").rename(self.root / "offline")
        self.assertEqual(self.ok("history", wid), row)
        self.assertEqual(self.ok("diff", wid, rev, rev), "")
        self.assertNotEqual(self.command("snapshot", wid, head).returncode, 0)
        self.assertEqual(self.ok("history", wid), row)

    def test_checkpoint_scope_and_failure_cleanup(self):
        self.sample()
        self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        _, other, foreign_head, _ = self.ok("create", "sample").split()
        row = self.ok("snapshot", wid, head)
        rev = row.split()[2]
        foreign = self.ok("snapshot", other, foreign_head).split()[2]
        for command in (f"snapshot {wid} {head}", f"history {wid}", f"diff {wid} {rev} {rev}"):
            self.assertEqual(self.request(b"x" * 64 + b"\n" + command.encode()), b"unauthenticated\n")
        for command in (f"snapshot {wid} {foreign_head}", f"diff {wid} {rev} {foreign}",
                        f"diff {wid} {foreign} {rev}", f"diff {wid} {head} {rev}"):
            self.assertEqual(self.request(self.key + command.encode()), b"forbidden\n")
        for command in (f"snapshot {wid}", f"diff {wid} ../ {rev}", f"history {wid} extra"):
            self.assertEqual(self.request(self.key + command.encode()), b"invalid_request\n")
        private = self.root / "workspaces" / wid
        history = private / "history"
        bad = private / "tree/bad"
        bad.symlink_to(history / rev)
        self.assertIn(b"enforcement_unavailable", self.command("snapshot", wid, head).stderr)
        self.assertEqual(self.ok("history", wid), row)
        self.assertEqual(list(history.iterdir()), [history / rev])
        bad.unlink()
        history.rename(private / "backup")
        history.symlink_to(private / "missing")
        self.assertIn(b"enforcement_unavailable", self.command("history", wid).stderr)

    def test_checkpoint_interrupted_during_write(self):
        import resource
        import signal

        self.sample()
        old = self.start()
        _, wid, head, _ = self.ok("create", "sample").split()
        receipt = self.ok("snapshot", wid, head)
        private = self.root / "workspaces" / wid
        history = private / "history"
        previous = history / receipt.split()[2]
        before = previous.read_bytes()
        (private / "tree/src/data").write_bytes(b"changed" * 8192)
        # Linux stops this disposable child at a real write boundary. No daemon hook.
        resource.prlimit(old.pid, resource.RLIMIT_CORE, (0, 0))
        resource.prlimit(old.pid, resource.RLIMIT_FSIZE, (4096, 4096))
        self.assertNotEqual(self.command("snapshot", wid, head).returncode, 0)
        self.assertEqual(old.wait(timeout=5), -signal.SIGXFSZ)
        self.assertEqual((history / ".save").stat().st_size, 4096)
        self.socket.unlink()  # confirmed dead, private fixture
        self.key = secrets.token_hex(32).encode() + b"\n"
        self.start()
        self.assertEqual(list(history.iterdir()), [previous])
        self.assertEqual(self.ok("history", wid), receipt)
        self.assertEqual(previous.read_bytes(), before)
        self.assertEqual(self.ok("snapshot", wid, head).split()[4], "2")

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

    def test_peer_refuses_same_user_listener_without_sending(self):
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(self.socket))
            self.socket.chmod(0o600)
            listener.listen()
            listener.settimeout(3)
            with subprocess.Popen([self.binary, 'status', self.root], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as client:
                client.stdin.write(self.key)
                client.stdin.close()
                with listener.accept()[0] as conn:
                    conn.settimeout(3)
                    count = len(conn.recv(256))
                self.assertNotEqual(client.wait(timeout=3), 0)
                self.assertEqual(count, 0, 'unverified peer received request bytes')
                self.assertIn(b'untrusted management peer', client.stderr.read())

    def test_peer_refuses_another_install(self):
        self.start()
        copy = self.root / 'other-raosd'
        copy.write_bytes(self.binary.read_bytes())
        copy.chmod(0o700)
        result = subprocess.run([copy, 'stop', self.root], input=self.key,
                                capture_output=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b'untrusted management peer', result.stderr)
        self.assertEqual(self.ok('stop'), 'stopping\n')

    def test_peer_refuses_redirect_to_other_state(self):
        other = self.root / 'other'
        other.mkdir(mode=0o700)
        # Holding an unrelated inherited directory is not a service lock.
        descriptor = os.open(other, os.O_DIRECTORY)
        try:
            self.start(pass_fds=(descriptor,))
        finally:
            os.close(descriptor)
        redirected = other / 'control.sock'
        self.socket.rename(redirected)
        try:
            result = subprocess.run([self.binary, 'status', other], input=self.key,
                                    capture_output=True, timeout=5)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b'untrusted management peer', result.stderr)
        finally:
            redirected.rename(self.socket)
        self.assertEqual(self.ok('stop'), 'stopping\n')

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
