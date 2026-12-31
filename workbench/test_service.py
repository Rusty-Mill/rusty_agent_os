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

    def events(self, wid, after=0):
        lines = self.ok("events", wid, str(after)).splitlines()
        rows = [dict(item.split("=", 1) for item in row.split()) for row in lines[:-1]]
        self.assertEqual(lines[-1], f"next {after + len(rows)}")
        return rows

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
