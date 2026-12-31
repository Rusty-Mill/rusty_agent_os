"""Copy one owner-visible Workbench timeline to Rusty Attest."""
import argparse
from pathlib import Path
import re
import subprocess
import sys


ID = r"[0-9a-f]{32}"
# Required and optional references. Never forward the source name, comments,
# grant identifiers, tool arguments or arbitrary additional fields.
PUBLICATIONS = {
    "create": ((), ()),
    "branch": (("parent", "checkpoint"), ("job_id", "output_revision")),
    "snapshot": (("input",), ("job_id",)),
    "restore": (("input", "checkpoint", "backup"), ()),
    "promote": (("input", "checkpoint", "backup", "child"), ("review_run",)),
}
STOP = {"failed", "expired", "revoked", "timed_out", "cancelled"}
RESULTS = {
    "decision": {"accepted"},
    "lifecycle": STOP | {"running", "stopping", "succeeded"},
    "output": {"captured"},
    "exit": {"exited"},
    "verification": {"verified", "not_verified"},
}


def _check(condition):
    if not condition:
        raise ValueError("invalid daemon timeline")


def _event(line, workspace, seq):
    _check(len(line) < 1024)
    row = {}
    for token in line.split(" "):
        name, _, value = token.partition("=")
        _check(name not in row and re.fullmatch(r"[a-z_]+", name))
        _check(re.fullmatch(r"[!-~]+", value))
        row[name] = value

    def number(name, low, high):
        value = int(row[name])
        _check(low <= value <= high and str(value) == row[name])
        return value

    _check(row["workspace"] == workspace and row["seq"] == str(seq))
    kind, op, result = row["kind"], row["op"], row["result"]
    facts = dict(workspace=workspace, seq=seq, time_ms=number("time_ms", 0, 2**64 - 1),
                 kind=kind, op=op, result=result)

    def refs(*names):
        for name in names:
            _check(re.fullmatch(ID, row[name]))
            facts[name] = row[name]

    refs("request_id", "target")
    _check(row["target"] == (row["run"] if op == "cancel" else workspace))
    if kind == "review" or (kind == "publication" and "job_id" not in row):
        _check(row["subject"] == row["grant"] == "owner")
    if kind == "publication":
        _check(result == "committed")
        required, optional = PUBLICATIONS[op]
        if op not in ("snapshot", "branch"):
            _check("job_id" not in row)
        if op == "branch":
            _check(("job_id" in row) == ("output_revision" in row))
        refs("revision", *required, *(name for name in optional if name in row))
    elif kind == "review":
        _check(op == "reject" and result == "rejected")
        refs("review_run", "input", "checkpoint")
    else:
        _check(result in RESULTS[kind])
        refs("run")
        if op == "cancel":
            _check(result == "stopping" and row["cause"] == "cancelled")
            refs("start_request_id")
        else:
            _check(op == "start")
            refs("revision")
            facts["wall_ms"] = number("wall_ms", 1, 2**64 - 1)
        if result == "stopping":
            _check(row["cause"] in STOP)
            facts["cause"] = row["cause"]
        elif result == "succeeded":
            refs("output_revision")
            if "child" in row:
                refs("child", "checkpoint")
        elif kind == "verification":
            refs("output_revision")
        elif kind == "exit":
            facts["status"] = number("status", -(2**31), 2**31 - 1)
        elif kind == "output":
            _check(row["stream"] in ("stdout", "stderr") and row["redacted"] == "true")
            _check(row["truncated"] in ("true", "false"))
            facts.update(stream=row["stream"], bytes=number("bytes", 0, 4096),
                         truncated=row["truncated"] == "true", redacted=True)
            _check(not facts["truncated"] or facts["bytes"] == 4096)
    return facts


def _advance(head, page):
    # An upgraded installation can begin with a pre-existing workspace.
    for event in page:
        if event["kind"] != "publication":
            continue
        if event["op"] in ("create", "branch"):
            _check(event["seq"] == 1)
        else:
            _check(head is None or event["input"] == head)
        head = event["input"] if event["op"] == "snapshot" else event["revision"]
    return head


def sync(raosd: Path, root: Path, owner: bytes, workspace: str, ledger) -> int:
    """Return the number of events presented, including exact replays."""
    _check(re.fullmatch(ID, workspace) and re.fullmatch(rb"[0-9a-fA-F]{64}", owner))
    raosd = raosd.resolve(strict=True)
    remaining = 64 << 20  # daemon journal limit, even if the writer stays active
    head = None
    after = 0
    while True:
        response = subprocess.run([raosd, "events", root, workspace, str(after)],
                                  input=owner + b"\n", capture_output=True, env={},
                                  timeout=15, check=True)
        try:
            *lines, cursor, end = response.stdout.decode("ascii").split("\n")
            _check(not end and len(lines) <= 64 and cursor == f"next {after + len(lines)}")
            remaining -= sum(len(line) + 1 for line in lines)
            _check(remaining >= 0)
            page = [_event(line, workspace, seq) for seq, line in enumerate(lines, after + 1)]
            head = _advance(head, page)
        except (KeyError, ValueError):
            raise ValueError("invalid daemon timeline") from None
        if not page:
            return after
        for facts in page:
            after += 1
            ledger.record(f"raos:events:v1:{workspace}:{after}", facts)

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for flag in ("--raosd", "--root", "--attest-cli", "--attest-dir"):
        parser.add_argument(flag, type=Path, required=True)
    parser.add_argument("--workspace", required=True)
    args = parser.parse_args(argv)
    try:
        from ledger import Ledger

        owner = sys.stdin.buffer.read(66).removesuffix(b"\n")
        _check(re.fullmatch(rb"[0-9a-fA-F]{64}", owner) and re.fullmatch(ID, args.workspace))
        root, evidence = args.root.resolve(strict=True), args.attest_dir.resolve()
        _check(not root.is_relative_to(evidence) and not evidence.is_relative_to(root))
        ledger = Ledger(args.attest_cli, args.attest_dir)
        count = sync(args.raosd, args.root, owner, args.workspace, ledger)
    except Exception:
        # Neither child diagnostics nor ledger errors belong on the operator console.
        print("daemon event sync failed", file=sys.stderr)
        return 1
    print(f"events synced (including replays): {count}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())