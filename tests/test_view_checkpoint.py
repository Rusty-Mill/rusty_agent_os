"""Owner checkpoint views against a disposable, offline-built daemon."""
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/views"))
sys.path.insert(0, str(ROOT / "workbench"))
import test_service


class Checkpoint(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "workbench/target")).resolve()
        subprocess.run(["cargo", "build", "--offline", "--locked", "--manifest-path",
                        ROOT / "workbench/Cargo.toml", "--target-dir", target], check=True)
        cls.binary = target / "debug/raosd"

    def setUp(self):
        s = self.service = test_service.Service()
        s.binary = self.binary
        self.addCleanup(s.doCleanups)
        s.setUp()
        (s.sample() / "empty").rmdir()
        s.start()
        _, self.workspace, self.head, _ = s.ok("create", "sample").split()
        self.store = s.root / "workspaces"
        self.live = self.store / self.workspace / "tree"
        self.revision = self.snapshot()

    def snapshot(self):
        return self.service.ok("snapshot", self.workspace, self.head).split()[2]

    def export(self, key=None, workspace=None, revision=None):
        from checkpoint import export
        s = self.service
        return export(s.binary, s.root, s.key if key is None else key,
                      workspace or self.workspace, revision or self.revision)

    def test_named_checkpoint_not_live_or_latest(self):
        (self.live / "src/data").write_bytes(b"later")
        self.snapshot()
        files = self.export(self.service.key.rstrip())
        self.assertEqual(files, {"src/data": b"original\x00"})
        child, = set(self.store.iterdir()) - {self.live.parent}
        (child / "tree/src/data").write_bytes(b"child")
        self.assertIsInstance(files["src/data"], bytes)
        self.assertEqual(files["src/data"], b"original\x00")
        self.assertEqual((self.live / "src/data").read_bytes(), b"later")
    def test_requires_owner_and_exact_membership(self):
        s = self.service
        agent = s.ok("grant", self.workspace, "60").encode()
        other = s.ok("create", "sample").split()[1]
        before = s.ok("list")
        for kwargs in [dict(key=b"0" * 64), dict(key=agent), dict(workspace=other),
                       dict(revision=self.head), dict(revision="../tree")]:
            with self.assertRaises(ValueError):
                self.export(**kwargs)
        self.assertEqual(s.ok("list"), before)

    def reject_after_branch(self, change):
        # Inject damage only after the real daemon has published the branch.
        from unittest.mock import patch
        run = subprocess.run
        touched = []

        def intercept(argv, **kwargs):
            result = run(argv, **kwargs)
            if argv[1] == "branch" and result.returncode == 0:
                child = self.store / result.stdout.decode().split()[1]
                change(child, result)
                touched.append(child)
            return result

        with patch.object(subprocess, "run", intercept), self.assertRaises(ValueError):
            self.export()
        self.assertEqual(len(touched), 1)

    def test_rejects_mismatched_receipts(self):
        def extra(child, result):
            result.stdout += result.stdout

        def wrong_base(child, result):
            record = child / "branch"
            record.chmod(0o600)
            record.write_text(record.read_text().replace(self.head, self.revision))

        self.reject_after_branch(extra)
        self.reject_after_branch(wrong_base)
    def test_rejects_links_and_special_files(self):
        def symlink(child, result):
            (child / "tree/alias").symlink_to(self.live / "src/data")

        def hardlink(child, result):
            (child / "tree/alias").hardlink_to(child / "tree/src/data")

        def directory_link(child, result):
            (child / "tree").rename(child / "saved")
            (child / "tree").symlink_to(self.live)

        def fifo(child, result):
            os.mkfifo(child / "tree/pipe")

        for change in [symlink, hardlink, directory_link, fifo]:
            with self.subTest(change=change.__name__):
                self.reject_after_branch(change)

    def test_rejects_unsupported_names_and_empty_directories(self):
        for name in ["space here", "ü", "..\\escape", "line\nbreak", "empty"]:
            with self.subTest(name=name):
                path = self.live / name
                if name == "empty":
                    path.mkdir()
                else:
                    path.touch()
                revision = self.snapshot()
                with self.assertRaises(ValueError):
                    self.export(revision=revision)
                if path.is_dir():
                    path.rmdir()
                else:
                    path.unlink()

    def test_file_and_total_byte_limits_are_inclusive(self):
        for i in range(127):
            (self.live / str(i)).touch()
        (self.live / "0").write_bytes(b"a" * (2**20 - len(b"original\x00")))
        files = self.export(revision=self.snapshot())
        self.assertEqual(len(files), 128)
        self.assertEqual(sum(map(len, files.values())), 2**20)
        (self.live / "1").write_bytes(b"b")
        revision = self.snapshot()
        with self.assertRaises(ValueError):
            self.export(revision=revision)
        (self.live / "0").write_bytes(b"")
        (self.live / "extra").touch()
        revision = self.snapshot()
        with self.assertRaises(ValueError):
            self.export(revision=revision)
