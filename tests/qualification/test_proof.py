import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from proof import before_build, finish, refusal


class Proof(unittest.TestCase):
    def test_only_exact_refusal(self):
        for code, error in ((-11, b"denied\n"), (2, b"denied\n"), (1, b"other\n")):
            with self.subTest(code=code), self.assertRaises(AssertionError):
                refusal(subprocess.CompletedProcess([], code, b"", error), b"denied\n")
        refusal(subprocess.CompletedProcess([], 1, b"", b"denied\n"), b"denied\n")

    def test_no_prepare_before_build(self):
        with TemporaryDirectory() as tmp:
            session = Path(tmp)
            (session / "proposal.bin").touch()
            review = session / "review"
            review.mkdir()
            (review / "run").touch()
            scratch = session / "scratch"
            scratch.mkdir()
            before_build(session, scratch)
            for path in [review / "output", review / "proposal", scratch / "image"]:
                path.touch()
                with self.assertRaises(AssertionError):
                    before_build(session, scratch)
                path.unlink()

    def test_workflow_failure_not_ignored(self):
        pid = os.fork()
        if not pid:
            os._exit(7)
        with self.assertRaises(AssertionError):
            finish(pid, False)
