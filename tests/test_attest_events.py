"""Owner timeline export against an offline build of the real daemon."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools/flow"))
sys.path.insert(0, str(ROOT / "workbench"))
import test_service


class Recording:
    def __init__(self):
        self.calls = []

    def record(self, key, facts):
        self.calls.append((key, facts))
        return len(self.calls)


class Export(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        target = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "workbench/target")).resolve()
        subprocess.run(["cargo", "build", "--offline", "--locked", "--manifest-path",
                        ROOT / "workbench/Cargo.toml", "--target-dir", target], check=True)
        cls.binary = target / "debug/raosd"

    def setUp(self):
        self.service = test_service.Service()
        self.service.binary = self.binary
        self.addCleanup(self.service.doCleanups)
        self.service.setUp()
        self.sink = Recording()

    def export(self, wid):
        from attest_events import sync
        s = self.service
        return sync(s.binary, s.root, s.key.rstrip(), wid, self.sink)

    def test_restore_across_pages_and_exact_replay(self):
        s = self.service
        s.sample()
        s.start()
        _, wid, head, _ = s.ok("create", "sample").split()
        for _ in range(63):
            checkpoint = s.ok("snapshot", wid, head).split()[2]
        revision = s.ok("restore", wid, head, checkpoint).split()[2]
        before = s.events(wid) + s.events(wid, 64)
        self.assertEqual(self.export(wid), 65)
        first = self.sink.calls.copy()
        self.assertEqual(len(set(k for k, _ in first)), 65)
        self.assertEqual([f["seq"] for _, f in first], list(range(1, 66)))
        event = first[-1][1]
        self.assertEqual((event["op"], event["revision"], event["input"], event["checkpoint"]),
                         ("restore", revision, head, checkpoint))
        self.assertEqual(event["backup"], before[-1]["backup"])
        self.assertNotIn("sample", json.dumps(first))
        self.assertTrue(s.key.strip() not in json.dumps(first).encode())
        self.export(wid)
        self.assertEqual(self.sink.calls, first + first)
        self.assertEqual(s.events(wid) + s.events(wid, 64), before)

    def test_review_and_job_metadata(self):
        s = self.service
        _, wid, head, key, _ = s.edit_fixture()
        runs = []
        for action in ("reject", "accept"):
            run = s.agent(key, "run", wid, head, "5000").split()[1]
            runs.append(run)
            s.wait_run(run, "completed")
            child, output = s.ok("result", run).splitlines()[0].split()[-2:]
            s.ok(action, run, head, output)
        from attest_events import sync
        with self.assertRaises(subprocess.CalledProcessError):
            sync(s.binary, s.root, key.strip(), wid, self.sink)
        self.assertFalse(self.sink.calls)
        self.export(wid)
        facts = [f for _, f in self.sink.calls]
        self.assertEqual([(f["op"], f["review_run"]) for f in facts if "review_run" in f],
                         [("reject", runs[0]), ("promote", runs[1])])
        self.assertEqual([f["kind"] for f in facts], [r["kind"] for r in s.events(wid)])
        self.assertTrue(key.strip() not in json.dumps(facts).encode())
        self.assertNotIn("private input", json.dumps(facts))
        self.export(child)
        self.assertEqual(self.sink.calls[-1][1]["job_id"], runs[-1])

    def test_bad_pages_are_not_recorded(self):
        s = self.service
        s.sample()
        s.start()
        wid = s.ok("create", "sample").split()[1]
        line, cursor = s.ok("events", wid, "0").splitlines()
        for bad in (line + " seq=1", line.replace(wid, "0" * 32),
                    line.replace("seq=1", "seq=2"), line.replace("op=create", "op=restore"),
                    line.replace("time_ms=", "time_ms=-"), line + " extra=" + "x" * 1024,
                    line.replace("kind=publication", "kind=unknown"),
                    line.replace("subject=owner", "subject=agent")):
            self.invalid(wid, f"{bad}\n{cursor}\n")
        self.invalid(wid, f"{line}\n{cursor}")
        self.invalid(wid, f"{line}\nnext 0\n")
        self.invalid(wid, f"{line}\n{line}\nnext 2\n")
        self.invalid(wid, "next 1\n")
        self.invalid(wid, "".join(line.replace("seq=1", f"seq={i}") + "\n"
                                  for i in range(1, 66)) + "next 65\n")

    def invalid(self, wid, page):
        responses = [subprocess.CompletedProcess([], 0, data) for data in (page.encode(), b"next 1\n")]
        with patch("subprocess.run", side_effect=responses), self.assertRaises(ValueError):
            self.export(wid)
        self.assertFalse(self.sink.calls)

    def test_operator_cli_pairs_paths_and_hides_errors(self):
        import attest_events
        s = self.service
        s.sample()
        s.start()
        wid = s.ok("create", "sample").split()[1]
        base = ["--raosd", str(s.binary), "--root", str(s.root), "--workspace", wid]
        flags = ["--attest-cli", "/trusted/cli", "--attest-dir", "/private/ledger"]
        out = io.StringIO()
        with patch.dict(sys.modules, ledger=Mock()) as modules, \
                redirect_stdout(out), redirect_stderr(out), patch("sys.stdin") as stdin:
            constructor = modules["ledger"].Ledger
            constructor.return_value = self.sink
            for args in ([], flags[:2], flags[2:]):
                with self.assertRaises(SystemExit):
                    attest_events.main(base + args)
            for overlap in (s.root, s.root.parent, s.root / 'ledger'):
                stdin.buffer = io.BytesIO(s.key)
                self.assertNotEqual(attest_events.main(base + flags[:-1] + [str(overlap)]), 0)
            constructor.assert_not_called()
            stdin.buffer = io.BytesIO(s.key)
            self.assertEqual(attest_events.main(base + flags), 0)
            constructor.assert_called_once_with(Path(flags[1]), Path(flags[3]))
            self.assertEqual(len(self.sink.calls), 1)
            for key in (b"", s.key + b"extra", b"0" * 64 + b"\n"):
                stdin.buffer = io.BytesIO(key)
                self.assertNotEqual(attest_events.main(base + flags), 0)
            self.assertEqual(len(self.sink.calls), 1)
            constructor.side_effect = RuntimeError("private ledger error")
            stdin.buffer = io.BytesIO(s.key)
            self.assertNotEqual(attest_events.main(base + flags), 0)
        self.assertTrue(s.key.strip() not in out.getvalue().encode())
        self.assertNotIn("private ledger error", out.getvalue())

    def test_conflicting_head_is_not_recorded(self):
        s = self.service
        s.sample()
        s.start()
        _, wid, head, _ = s.ok("create", "sample").split()
        s.ok("snapshot", wid, head)
        self.invalid(wid, s.ok("events", wid, "0").replace(f"input={head}", "input=" + "0" * 32))

    def test_typed_output_verification_and_cancel(self):
        from attest_events import _event
        wid, run, request = "a" * 32, "b" * 32, "c" * 32
        common = (f"workspace={wid} seq=7 time_ms=123 request_id={request} "
                  f"subject=agent grant=private run={run} ")
        start = common + (f"op=start target={wid} revision={request} wall_ms=12 "
                          "tool=edit-comment comment=private issuer=service "
                          "cancel_grant=private until_ms=14 ")
        output = start + "kind=output result=captured stream=stderr redacted=true truncated=true bytes="
        facts = _event(output + "4096", wid, 7)
        self.assertIs(facts["truncated"], True)
        self.assertEqual(facts["bytes"], 4096)
        self.assertNotIn("private", json.dumps(facts))
        verify = start + f"kind=verification result=not_verified output_revision={run} verifier=private"
        facts = _event(verify, wid, 7)
        self.assertEqual(facts["result"], "not_verified")
        self.assertNotIn("private", json.dumps(facts))
        cancel = common + (f"op=cancel target={run} start_request_id={wid} "
                           "kind=lifecycle result=stopping cause=cancelled")
        self.assertEqual(_event(cancel, wid, 7)["start_request_id"], wid)
        with self.assertRaises(ValueError):
            _event(output + "1", wid, 7)

if __name__ == "__main__":
    unittest.main()