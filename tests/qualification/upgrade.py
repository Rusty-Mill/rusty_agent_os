"""Real stopped-package transition on disposable owner state. No production paths."""

import hashlib
import json
import os
import subprocess as sp
import sys
import tarfile
import tempfile
from pathlib import Path

W = Path(__file__).resolve().parents[2] / "workbench"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from proof import refusal

sys.path.insert(0, str(W))
from test_package import service

if not __debug__ or not sys.flags.isolated or os.getuid() == 0:
    sys.exit("Run as private owner with python3 -ISB")
os.umask(0o077)
old = os.environ["OLD_PIN"]
old_archive = Path(os.environ["OLD_TAR"])
assets = Path(os.environ["ASSETS"])
pins = json.loads(Path("pins.json").read_bytes())
new = pins["repeat.json"]
py = [sys.executable, "-ISB"]


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def slot(pin, archive, expected):
    assert digest(archive) == expected
    raw = sp.check_output(
        [*py, W / "installation.py", "create", archive, os.environ["SANDBOX_PIN"]],
        timeout=30,
    )
    assert hashlib.sha256(raw).hexdigest() == pin
    folder = home / pin
    folder.mkdir()
    (folder / "coding.json").write_bytes(raw)
    app = folder / "app"
    app.mkdir()
    with tarfile.open(archive, "r:") as tar:
        tar.extractall(app, filter="data")
    return app


def command(mode, *keys):
    return [*py, W / "release_slot.py", mode, home, assets, *keys]


def select(mode, *keys):
    return (
        sp.check_output(command(mode, *keys), env={}, stdin=sp.DEVNULL, timeout=75)
        .decode()
        .strip()
    )


with tempfile.TemporaryDirectory(dir=Path.cwd()) as trial:
    home = Path(trial)
    state = home / "daemon"
    source = state / "approved/demo"
    source.mkdir(parents=True)
    (source / "note").write_text("before")
    (state / "workbench.conf").write_text("request_timeout_ms=3000\n")
    previous = slot(old, old_archive, os.environ["OLD_SHA"])
    current = slot(new, Path("coding.tar"), pins["repeat.tar"])
    assert select("init", old) == old
    with service(previous, state, launch=command("serve", old)) as query:
        row = query("create", "demo")
        _, wid, head, _ = row.split()
    note = state / "workspaces" / wid / "tree/note"
    style = current / "tools/flow/ui/history.css"
    data = style.read_bytes()
    style.write_bytes(data + b"!")
    refused = sp.run(
        command("switch", old, new),
        check=False,
        capture_output=True,
        timeout=75,
        env={},
        stdin=sp.DEVNULL,
    )
    refusal(
        refused,
        b"Selection not confirmed. Inspect the stopped copy; do not replay the switch.\n",
    )
    assert select("inspect", old, new) == select("inspect", old, new) == old
    style.write_bytes(data)
    print("PASS damaged target refused, original selection retained")
    assert select("switch", old, new) == new
    with service(current, state, launch=command("serve", new)) as query:
        denial = sp.run(
            [current / "bin/raosd", "status", state],
            input=b"0" * 64 + b"\n",
            capture_output=True,
            timeout=15,
            check=False,
        )
        refusal(denial, b"raosd: management request rejected\n")
        assert query("inspect", wid) == row and note.read_text() == "before"
        note.write_text("after")
        receipt = query("snapshot", wid, head)
    print("PASS upgrade preserved workspace, new snapshot written")
    assert select("switch", new, old) == old
    with service(previous, state, launch=command("serve", old)) as query:
        assert query("history", wid) == receipt and note.read_text() == "after"
        assert (source / "note").read_text() == "before"
    assert select("inspect", new, old) == old
    print("PASS rollback retained post-upgrade bytes and snapshot")
