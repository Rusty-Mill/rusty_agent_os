"""Check a fresh qualification control log; not independent attestation."""

import re
import sys
from pathlib import Path

EXPECTED = (
    "PASS fresh owner UID 1000, no effective caps, loopback only, kernel",
    "PASS independent archives, manifest, 63 entries and sandbox",
    "PASS modified install refused and original restored",
    "PASS installed BuildVM prerequisites and capacity",
    "PASS verified daemon, create, snapshot, restore under fresh revision",
    "PASS clean stop, fresh-key restart, old key refused, state retained",
    "PASS declined BUILD left proposal unprepared",
    "PASS claude exact prompt and BUILD",
    "PASS claude accepted and restored",
    "PASS codex exact prompt and BUILD",
    "PASS codex failed test, acceptance refused, rejected",
    "PASS hermes exact prompt and BUILD",
    "PASS hermes rejected",
    "PASS verified history, tampering refused, installation intact",
)


def check(path):
    lines = path.read_text(encoding="ascii").splitlines()
    checkpoints = [x for x in lines if x.startswith("PASS ")]
    if (
        len(checkpoints) != len(EXPECTED)
        or not checkpoints[0].startswith(EXPECTED[0] + " ")
        or tuple(checkpoints[1:]) != EXPECTED[1:]
    ):
        raise SystemExit("Missing, reordered or extra guest checkpoints")
    exits = [x for x in lines if x.startswith("QUALIFICATION_EXIT=")]
    if exits != ["QUALIFICATION_EXIT=0"] or lines.index(exits[0]) <= lines.index(
        checkpoints[-1]
    ):
        raise SystemExit("Unconfirmed guest result")
    if len([x for x in lines if x.startswith("Transport exit")]) != 1:
        raise SystemExit("Missing or ambiguous transport")
    if not re.fullmatch(r"Transport exit 0 elapsed [0-9]+(?:\.[0-9]+)?", lines[-1]):
        raise SystemExit("Unconfirmed outer VM transport")
    print(
        len(checkpoints), "guest checkpoints; single success marker; transport complete"
    )


if __name__ == "__main__":
    check(Path(sys.argv[1]))
