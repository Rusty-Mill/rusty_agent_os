"""Exercise the private review repository with real Git, never a checkout."""

import subprocess as sp
import tempfile
import unittest
from pathlib import Path

from gate import MAIN, REPO, _digest, change, crate
from handoff import export_review


class ReviewBranch(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.base = sp.check_output(
            ["git", "rev-parse", "HEAD"], cwd=REPO, text=True
        ).strip()
        self.original = crate(self.root / "source")
        self.candidate = change(self.original, "accept")
        self.record = {
            "state": "accepted",
            "action": "accept",
            "observed": True,
            "evidence": "verified",
            "run": "a" * 32,
            "candidate": _digest(self.candidate),
            "promoted_head": "b" * 32,
        }
        self.dest = self.root / "review.git"

    def export(self):
        return export_review(
            REPO, self.base, self.dest, self.record, self.original, self.candidate
        )

    def test_local_branch_is_exact_and_create_only(self):
        def git(*args):
            return sp.check_output(["git", *args], cwd=self.dest)

        ref, commit = self.export()
        self.assertEqual(ref, "refs/heads/review/" + self.record["run"])
        self.assertEqual(git("rev-parse", ref).decode().strip(), commit)
        self.assertEqual(git("rev-parse", commit + "^").decode().strip(), self.base)
        self.assertEqual(
            git("diff", "--name-only", self.base, commit), b"workbench/src/main.rs\n"
        )
        self.assertEqual(git("show", ref + ":workbench/" + MAIN), self.candidate[MAIN])
        self.assertEqual(git("remote"), b"")
        self.assertEqual(git("rev-parse", "--is-bare-repository"), b"true\n")
        with self.assertRaises(FileExistsError):
            self.export()
        self.assertEqual(git("rev-parse", ref).decode().strip(), commit)

    def test_no_branch_on_rejection_or_inconsistent_history(self):
        for key, value in [
            ("state", "rejected"),
            ("action", "reject"),
            ("observed", False),
            ("evidence", "unknown"),
            ("run", "../bad"),
            ("candidate", "0" * 64),
            ("promoted_head", ""),
        ]:
            with self.subTest(key=key):
                old = self.record[key]
                self.record[key] = value
                with self.assertRaises(ValueError):
                    self.export()
                self.assertFalse(self.dest.exists())
                self.record[key] = old

    def test_no_extra_changes_or_wrong_source(self):
        self.candidate["Cargo.toml"] += b"\n"
        self.record["candidate"] = _digest(self.candidate)
        with self.assertRaises(ValueError):
            self.export()
        self.original["Cargo.toml"] += b"\n"
        with self.assertRaises(ValueError):
            self.export()
