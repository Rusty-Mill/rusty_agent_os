"""Offline proof checks, including the real crate and wrong confirmation bindings."""

import tempfile
import unittest
from pathlib import Path

from gate import MAIN, OLD, change, check_record, confirmation, crate


class SelfHost(unittest.TestCase):
    def test_compiler_failure_reports_only_known_markers(self):
        from gate import build_summary

        diagnostics = (
            "Compiling raosd\nerror: could not compile `raosd`\n"
            "private (signal: 24, SIGXCPU: cpu time limit exceeded)\n"
            "QEMU exit 0 elapsed seconds 445.5\n"
        )
        info = build_summary(
            {"diff": "x", "observed": False, "diagnostics": diagnostics}, "x"
        )
        self.assertEqual(info["signals"], [24])
        self.assertEqual(info["vm_seconds"], [445.5])
        self.assertIn("SIGXCPU", info["markers"])
        self.assertNotIn("private", str(info))

    def test_build_diagnostics_separate_failure_modes_without_echoing_output(self):
        from gate import build_summary

        review = {
            "diff": "edit",
            "observed": False,
            "diagnostics": "secret\ntest private ... FAILED\nguest process status 1\nQEMU exit 0 elapsed seconds 45.5\n",
        }
        info = build_summary(review, "edit")
        self.assertTrue(info["diff"])
        self.assertFalse(info["observed"])
        self.assertEqual(info["vm"], [0])
        self.assertEqual(info["guest"], [1])
        self.assertEqual(info["failed_rows"], [1])
        self.assertNotIn("secret", str(info))
        self.assertNotIn("private", str(info))
        review.update(observed=True, diagnostics="[build runner failed]")
        info = build_summary(review, "other")
        self.assertFalse(info["diff"])
        self.assertTrue(info["runner_failed"])
        self.assertEqual(info["vm"], [])

    def test_real_crate_and_exact_edit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "crate"
            original = crate(root)
            self.assertIn("src/workspace/events/jobs/views.rs", original)
            self.assertEqual(original[MAIN].count(OLD.encode()), 1)
            self.assertFalse((root / "target").exists())
            after = change(original, "accept")
            self.assertNotEqual(after[MAIN], change(original, "reject")[MAIN])
            self.assertEqual({p for p in after if original[p] != after[p]}, {MAIN})
            self.assertEqual(original[MAIN], (root / MAIN).read_bytes())
            for bad in (b"", original[MAIN] * 2):
                with self.assertRaises(ValueError):
                    change({**original, MAIN: bad}, "accept")

    def test_wrong_confirmation_or_history_is_not_evidence(self):
        ids = {
            "run": "a" * 32,
            "workspace": "b" * 32,
            "target": "c" * 32,
            "candidate": "d" * 64,
        }
        message = confirmation("accept", ids)
        self.assertNotEqual(message, confirmation("reject", ids))
        record = dict(
            **ids,
            provider="hermes",
            observed=True,
            action="accept",
            state="accepted",
            evidence="verified",
        )
        check_record(record, ids, "accept")
        for field, value in record.items():
            wrong = {**record, field: "e" * len(str(value))}
            if field in ids:
                self.assertNotEqual(
                    message, confirmation("accept", {**ids, field: wrong[field]})
                )
            with self.subTest(field=field), self.assertRaises(ValueError):
                check_record(wrong, ids, "accept")

    def test_guest_result_requires_unique_complete_summary(self):
        from gate import guest_result

        ok = "test result: ok. 23 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 3.2s\n"
        guest_result(ok)
        for invalid in [
            ok + ok,
            ok + "test result: FAILED. 0 passed",
            ok.replace("23", "2"),
            ok.replace("0 ignored", "1 ignored"),
        ]:
            with self.assertRaises(ValueError):
                guest_result(invalid)

    def test_checkout_drift_is_not_hidden_by_reexporting_git_blobs(self):
        from gate import checkout

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "src").mkdir()
            path = root / "src/main.rs"
            path.write_bytes(b"base")
            checkout(root, {MAIN: b"base"})
            path.write_bytes(b"drift")
            with self.assertRaises(ValueError):
                checkout(root, {MAIN: b"base"})
            path.unlink()
            path.symlink_to(root / "outside")
            with self.assertRaises(ValueError):
                checkout(root, {MAIN: b"base"})
