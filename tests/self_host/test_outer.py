import contextlib
import os
import runpy
import subprocess as sp
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class Guest(unittest.TestCase):
    def test_outer_acceleration_is_explicit_and_does_not_change_isolation(self):
        script = Path(__file__).resolve().parents[1] / "qualification/boot.py"
        for args, accel, cpu in [
            ([], "tcg", "max"),
            (["--self-host"], "tcg", "max"),
            (["--self-host", "--kvm"], "kvm", "host"),
        ]:
            with (
                self.subTest(args=args),
                tempfile.TemporaryDirectory() as tmp,
                contextlib.chdir(tmp),
            ):
                for file in (
                    "base.cpio",
                    "machine.gz",
                    "browser.gz",
                    "source.tar",
                    "source.tree",
                ):
                    Path(file).touch()
                with (
                    patch.dict(os.environ, ASSETS=tmp),
                    patch.object(sys, "argv", [str(script), *args]),
                    patch.object(sp, "run") as invoke,
                    self.assertRaises(SystemExit) as end,
                ):
                    invoke.return_value.returncode = 0
                    runpy.run_path(str(script), run_name="__main__")
                self.assertEqual(end.exception.code, 0)
                cmd = invoke.call_args.args[0]
                self.assertEqual(cmd.count("-accel"), 1)
                for flag, value in [
                    ("-accel", accel),
                    ("-cpu", cpu),
                    ("-nic", "none"),
                    ("-monitor", "none"),
                ]:
                    self.assertEqual(cmd[cmd.index(flag) + 1], value)
                self.assertIn("spawn=deny", cmd[cmd.index("-sandbox") + 1])

    def test_preflight_stops_before_output_or_vm(self):
        script = Path(__file__).resolve().with_name("outer.sh")
        for uid, expected in [(0, 2), (1000, 71)]:
            with self.subTest(uid=uid), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "run"
                probe = """
id() { printf '%s\\n' "$TEST_UID"; }
git() {
    case "$*" in
        'rev-parse --show-toplevel') printf '/checkout\\n';;
        *'status --porcelain'*) return 71;;
        *) return 72;;
    esac
}
source "$0" "$@"
"""
                result = sp.run(
                    ["/bin/bash", "-c", probe, script, output, tmp],
                    env={"TEST_UID": str(uid), "PATH": "/usr/bin:/bin"},
                    check=False,
                    capture_output=True,
                    timeout=5,
                )
                self.assertEqual(result.returncode, expected)
                self.assertFalse(output.exists())

    def test_transport_alone_or_repeated_run_cannot_pass(self):
        from outer import check

        a = "a" * 32
        b = "b" * 32
        c = "c" * 40
        lines = [
            "PASS private guest UID 1000 loopback only",
            "PASS browser sandbox smoke",
            "Verified source tree " + c,
            "PASS accept "
            + a
            + " 23 tests, browser confirmation, history and exact restore",
            "PASS reject "
            + b
            + " 23 tests, browser confirmation, history and exact restore",
            "PASS isolated Git review branch refs/heads/review/"
            + a
            + " "
            + c
            + " no rejected ref",
            "PASS restart, source and installation unchanged",
            "QUALIFICATION_EXIT=0",
            "Transport exit 0 elapsed 123.2",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "log"
            (p.parent / "source.tree").write_text(c)
            good = "\n".join(lines)
            p.write_text(good)
            check(p)
            for position in (0, 1, 3, 7):
                reordered = lines.copy()
                reordered.insert(position, reordered.pop(2))
                with self.subTest(position=position):
                    p.write_text("\n".join(reordered))
                    with self.assertRaises(ValueError):
                        check(p)
            for bad in [
                lines[-1],
                good.replace("tree " + c, "tree " + "d" * 40),
                good.replace(a, b),
                good.replace("review/" + a, "review/" + b),
                good.replace("23 tests", "0 tests"),
                good.replace("EXIT=0", "EXIT=1"),
                good + "\nQUALIFICATION_EXIT=0",
                good.replace(lines[1], ""),
            ]:
                p.write_text(bad)
                with self.assertRaises(ValueError):
                    check(p)
