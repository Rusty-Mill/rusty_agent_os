"""Offline acceptance only: two fixed recordings, a private verified app and real Chromium."""

import json
import os
import pty
import re
import secrets
import select
import shutil
import subprocess as sp
import sys
import time
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(HERE.parent / "qualification"))
from proof import before_build, finish

sys.path.insert(0, str(REPO / "tools/flow"))
from controller import _digest, _tree

MAIN = "src/main.rs"
OLD = "usage: raosd serve|status|stop|list PRIVATE_DIR"
LABEL = {"accept": "Workbench preview", "reject": "Local preview"}


def crate(base):
    # Read only tracked blobs from the fixed commit, never build outputs or ambient config.
    rev = sp.check_output(
        ["git", "rev-parse", "HEAD:workbench"], cwd=REPO, text=True
    ).strip()
    entries = sp.check_output(
        ["git", "ls-tree", "-rz", rev, "--", "src", "Cargo.toml", "Cargo.lock"],
        cwd=REPO,
    )
    base.mkdir(mode=0o700)
    for entry in entries.rstrip(b"\0").split(b"\0"):
        meta, name = entry.decode("ascii").split("\t")
        mode, kind, oid = meta.split()
        if (
            (mode, kind) != ("100644", "blob")
            or ".." in Path(name).parts
            or Path(name).is_absolute()
        ):
            raise ValueError("unexpected crate entry")
        dest = base / name
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with dest.open("xb") as f:
            os.fchmod(f.fileno(), 0o600)
            sp.run(["git", "cat-file", "blob", oid], cwd=REPO, stdout=f, check=True)
    return _tree(base)


def checkout(root, original):
    for name, data in original.items():
        path = root / name
        if path.resolve() != path or not path.is_file() or path.read_bytes() != data:
            raise ValueError("checkout differs from the managed baseline")


def change(original, action):
    data = original[MAIN]
    if data.count(OLD.encode()) != 1:
        raise ValueError("ambiguous CLI anchor")
    return {
        **original,
        MAIN: data.replace(OLD.encode(), (LABEL[action] + ": " + OLD).encode()),
    }


def build_summary(review, new):
    # Only bounded numeric metadata. Never repeat serial text or browser secrets.
    text = review["diagnostics"]
    rows = [s for s in text.splitlines() if s.startswith("test ") and " ... " in s]
    return {
        "diff": new in review["diff"],
        "observed": review["observed"] is True,
        "vm": [
            int(v)
            for v in re.findall(r"^QEMU exit (-?\d{1,3}) ", text, re.MULTILINE)[:3]
        ],
        "guest": [
            int(v)
            for v in re.findall(
                r"^guest process status (\d{1,3})$", text, re.MULTILINE
            )[:3]
        ],
        "runner_failed": text.rstrip().endswith("[build runner failed]"),
        "profiles": text.count("Finished `"),
        "rows": len(rows),
        "failed_rows": [i for i, row in enumerate(rows, 1) if "FAILED" in row][:23],
        "failures": [int(v) for v in re.findall(r"; (\d{1,3}) failed;", text)[:3]],
        "panic": "panicked" in text,
        "oom": "Out of memory" in text,
        "errors": text.count("error:"),
        "signals": [int(v) for v in re.findall(r"signal: (\d{1,3})\b", text)[:3]],
        "vm_seconds": [
            float(v)
            for v in re.findall(
                r"^QEMU exit -?\d+ elapsed seconds (\d{1,5}(?:\.\d{1,3})?)$",
                text,
                re.MULTILINE,
            )[:3]
        ],
        "markers": [
            m
            for m in (
                "Compiling raosd",
                "could not compile",
                "SIGXCPU",
                "SIGKILL",
                "SIGILL",
                "SIGSEGV",
                "SIGABRT",
                "rustc",
                "linking with",
                "linker",
                "incomplete job",
                "TimedOut",
                "timeout",
                "No space left",
                "Cannot allocate memory",
                "Permission denied",
                "No such file",
                "internal compiler error",
                "Resource temporarily unavailable",
                "failed to run",
                "failed to execute",
                "could not execute",
                "failed to write",
                "failed to spawn",
                "rusty_sandbox build",
                "rusty_sandbox test",
            )
            if m in text
        ],
    }


def oom_count():
    return int(
        dict(
            line.split() for line in Path("/proc/vmstat").read_text().splitlines()
        ).get("oom_kill", 0)
    )


def guest_result(text):
    lines = [line for line in text.splitlines() if "test result:" in line]
    if len(lines) != 1 or not re.fullmatch(
        r"test result: ok\. 23 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in [0-9]+(?:\.[0-9]+)?s",
        lines[0],
    ):
        raise ValueError("incomplete Workbench guest test result")


def confirmation(action, ids):
    prompt = {
        "accept": "Accept and promote to this managed workspace?",
        "reject": "Reject this candidate and leave the workspace unchanged?",
    }[action]
    return (
        prompt
        + "\n\nRun: {run}\nWorkspace: {workspace}\nTarget: {target}\nCandidate: {candidate}".format(
            **ids
        )
    )


def check_record(record, ids, action):
    expected = {
        **ids,
        "provider": "hermes",
        "action": action,
        "state": action + "ed",
        "evidence": "verified",
    }
    if record.get("observed") is not True or any(
        record.get(k) != v for k, v in expected.items()
    ):
        raise ValueError("history did not match the displayed decision")


@contextmanager
def service(launcher, app, state):
    key = secrets.token_hex(32).encode() + b"\n"
    daemon = app / "bin/raosd"

    def query(op, *args):
        return (
            sp.check_output([daemon, op, state, *args], input=key, timeout=15, env={})
            .decode()
            .strip()
            .split()
        )

    with sp.Popen([*launcher, state], stdin=sp.PIPE, stdout=sp.PIPE, env={}) as p:
        try:
            p.stdin.write(key)
            p.stdin.close()
            assert (
                select.select([p.stdout], [], [], 15)[0]
                and p.stdout.readline() == b"ready\n"
            )
            assert os.path.samefile(f"/proc/{p.pid}/exe", daemon) and query(
                "status"
            ) == ["running"]
            yield query, key
            assert query("stop") == ["stopping"] and p.wait(timeout=15) == 0
        finally:
            if p.poll() is None:
                p.kill()


@contextmanager
def owner(command, key, home):
    rd, wr = os.pipe()
    os.write(wr, key)
    os.close(wr)
    pid, fd = pty.fork()
    if not pid:
        try:
            os.dup2(rd, 0)
            os.close(rd)
            os.execve(
                command[0],
                command,
                {
                    "PATH": os.environ["PATH"],
                    "RUSTUP_HOME": os.environ["RUSTUP_HOME"],
                    "HOME": str(home),
                },
            )
        finally:
            os._exit(126)
    os.close(rd)
    buf = bytearray()

    def until(marker, timeout=45):
        deadline = time.monotonic() + timeout
        while marker not in buf:
            if time.monotonic() > deadline:
                raise TimeoutError("owner workflow deadline")
            if select.select([fd], [], [], 1)[0]:
                chunk = os.read(fd, 8192)
                assert chunk and len(buf) < 131072
                buf.extend(chunk)
        return bytes(buf).replace(b"\r", b"")

    try:
        yield until, lambda data: os.write(fd, data + b"\n")
    finally:
        try:
            finish(pid, True)
        finally:
            os.close(fd)


def browser(action, port, code, ids, review, folder):
    from playwright.sync_api import expect, sync_playwright

    origin = "http://127.0.0.1:" + port
    messages = []
    posts = []
    errors = []

    def dialog(box):
        messages.append(
            box.type == "confirm" and box.message == confirmation(action, ids)
        )
        if len(messages) == 2 and all(messages):
            box.accept()
        else:
            box.dismiss()

    def request(req):
        if req.url == origin + "/decide":
            body = req.post_data_json
            posts.append({name: body.get(name) for name in (*ids, "action")})

    home = folder / "chrome"
    home.mkdir()
    env = {"HOME": str(home), "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"}
    for name, key in [
        ("CHROME_LIB", "LD_LIBRARY_PATH"),
        ("BROWSER_FONTS", "FONTCONFIG_FILE"),
    ]:
        if name in os.environ:
            env[key] = os.environ[name]
    with sync_playwright() as pw:
        b = pw.chromium.launch(
            executable_path=os.environ["CHROME"],
            chromium_sandbox=True,
            env=env,
            args=["--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
        )
        print("Chromium", b.version)
        page = b.new_page(
            viewport={"width": 1280, "height": 960}, service_workers="block"
        )
        page.route(
            "**/*",
            lambda route: (
                route.continue_()
                if route.request.url.startswith(origin + "/")
                else route.abort()
            ),
        )
        page.on("dialog", dialog)
        page.on("request", request)
        page.on("pageerror", lambda _: errors.append("exception"))
        page.on(
            "console",
            lambda msg: errors.append("console") if msg.type == "error" else None,
        )
        page.goto(origin + "/")
        page.fill("#code", code)
        page.click("#unlock")
        expect(page.locator("#panel")).to_be_visible()
        assert page.input_value("#code") == "" and page.inner_text(
            "#status"
        ).startswith("Pending")
        for field, value in ids.items():
            assert page.text_content("#" + field) == value
        for field in ("diff", "diagnostics"):
            assert page.text_content("#" + field) == review[field]
        assert page.inner_text("#files").strip() == MAIN and page.is_enabled("#accept")
        for width in (390, 320, 1280):
            page.set_viewport_size({"width": width, "height": 960})
            assert page.evaluate(
                "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
            )
        page.locator("#diagnostics").evaluate(
            "node => node.scrollTop=node.scrollHeight"
        )
        page.screenshot(path=folder / "pending.png", full_page=True)
        page.click("#" + action)
        assert messages == [True] and not posts and page.is_enabled("#" + action)
        with page.expect_response(origin + "/decide") as response:
            page.click("#" + action)
        assert response.value.status == 200
        expect(page.locator("#status")).to_have_text(
            re.compile("^" + action.capitalize() + "ed")
        )
        assert messages == [True, True] and posts == [{**ids, "action": action}]
        assert page.is_hidden("#actions") and not errors
        page.screenshot(path=folder / "decided.png", full_page=True)
        b.close()


def trial(action, query, key, root, app, assets, launch, original):
    folder = root / action
    folder.mkdir()
    session = folder / "session"
    scratch = folder / "scratch"
    scratch.mkdir()
    state = root / "state"
    base = root / "base"
    ledger = root / "ledger"
    _, wid, head, _ = query("create", "demo")
    managed = state / "workspaces" / wid / "tree"
    assert _tree(managed) == original
    checkpoint = query("snapshot", wid, head)[2]
    desired = change(original, action)
    new = LABEL[action] + ": " + OLD
    instruction = "Prefix CLI usage with " + LABEL[action]
    route = folder / "recording"
    route.write_text(
        '#!/usr/bin/python3 -ISB\nimport sys,json,pathlib\nraw=sys.stdin.buffer.read()\nwith pathlib.Path(__file__).with_name("prompt").open("xb") as f:f.write(raw)\nprint(json.dumps({"id":json.loads(raw)["id"],"replacement":'
        + repr(new)
        + "}))\n"
    )
    route.chmod(0o700)
    command = [
        *launch,
        "start",
        app,
        assets,
        manifest,
        pin,
        "--raosd",
        app / "bin/raosd",
        "--root",
        state,
        "--baseline",
        base,
        "--patchlab",
        app / "bin/patchlab",
        "--assets",
        assets,
        "--scratch",
        scratch,
        "--session",
        session,
        "--workspace",
        wid,
        "--allow",
        MAIN,
        "--coding-hermes",
        route,
        "--attest-cli",
        app / "bin/attest-cli",
        "--attest-dir",
        ledger,
    ]
    saved = session / "review"
    with owner(command, key, folder) as (until, send):
        until(b"selected Rust span")
        send(json.dumps({"instruction": instruction, "source": OLD}).encode())
        preview = until(b"Type SEND hermes")
        prompt = folder / "prompt"
        assert not prompt.exists()
        send(b"SEND hermes")
        shown = until(b"Type BUILD")
        raw = prompt.read_bytes()
        task = json.loads(raw)
        assert (
            raw
            == preview.split(b"check for secrets):\n", 1)[1].split(
                b"\nType SEND hermes", 1
            )[0]
            and task["source"] == OLD
            and task["instruction"] == instruction
            and new.encode() in shown
        )
        before_build(session, scratch)
        print(action, "recording confirmed; authorizing BuildVM")
        initial_oom = oom_count()
        send(b"BUILD")
        text = until(b"Ctrl-C", 1050)
        port, code = re.search(
            rb"http://127\.0\.0\.1:(\d+)/ locally\. Browser code: ([0-9a-f]{64})", text
        ).groups()
        review = json.loads((saved / "review.json").read_bytes())
        ids = {
            "workspace": wid,
            "target": head,
            "run": (saved / "run").read_text(),
            "candidate": _digest(desired),
        }
        assert (
            all(review[k] == v for k, v in ids.items()) and review["state"] == "pending"
        )
        assert _tree(saved / "output/candidate") == desired and review["files"] == [
            MAIN
        ]
        summary = build_summary(review, new)
        print(
            "Nested diagnostics",
            summary,
            "outer OOM delta",
            oom_count() - initial_oom,
            flush=True,
        )
        assert summary["diff"]
        assert summary["observed"]
        guest_result(review["diagnostics"])
        assert _tree(managed) == original
        browser(action, port.decode(), code.decode(), ids, review, folder)
    history = [
        *launch,
        "history",
        app,
        manifest,
        pin,
        "--session",
        session,
        "--attest-dir",
        ledger,
    ]
    record = json.loads(sp.check_output(history, env={}, stdin=sp.DEVNULL, timeout=20))
    check_record(record, ids, action)
    if action == "accept":
        head = record["promoted_head"]
        checkpoint = record["checkpoint"]
        assert head != ids["target"] and _tree(managed) == desired
        recovery = [
            *launch,
            "recover",
            app,
            manifest,
            pin,
            "--root",
            state,
            "--session",
            session,
            "--attest-dir",
            ledger,
        ]
        report = json.loads(sp.check_output(recovery, input=key, env={}, timeout=20))
        assert report == {
            **ids,
            "status": "committed",
            "current": True,
            "promoted_head": head,
            "checkpoint": checkpoint,
        }
    else:
        assert query("inspect", wid)[2] == head and _tree(managed) == original
        (managed / MAIN).write_text("disposable restore probe")
    restored = query("restore", wid, head, checkpoint)[2]
    assert restored not in (head, ids["target"]) and _tree(managed) == original
    assert _tree(base) == _tree(state / "approved/demo") == original and not any(
        scratch.iterdir()
    )
    if action == "accept":
        assert json.loads(sp.check_output(recovery, input=key, env={}, timeout=20)) == {
            **report,
            "current": False,
        }
    print(
        "PASS",
        action,
        ids["run"],
        "23 tests, browser confirmation, history and exact restore",
    )
    return history, record, restored


if __name__ == "__main__":
    if not __debug__ or not sys.flags.isolated or not os.getuid():
        sys.exit("Run unprivileged with python -IB")
    os.umask(0o077)
    sys.path.insert(0, str(HERE))
    from handoff import export_review, git

    base_commit = git(REPO, "rev-parse", "HEAD").decode().strip()
    app = Path(os.environ["APP"])
    manifest = Path(os.environ["MANIFEST"])
    pin = os.environ["PIN"]
    assets = Path(os.environ["ASSETS"])
    launch = [sys.executable, "-ISB", REPO / "workbench/installation.py"]
    verify = [*launch, "verify", app, assets, manifest, pin]
    sp.run(verify, check=True, env={}, timeout=30)
    root = Path(sys.argv[1]).resolve()
    if (
        root.is_relative_to(REPO)
        or root.is_relative_to(app)
        or root.is_relative_to(assets)
    ):
        sys.exit("Use a new output outside source, app and assets")
    root.mkdir()
    original = crate(root / "base")
    checkout(REPO / "workbench", original)
    print("Workbench source", _digest(original), len(original), "files")
    state = root / "state"
    (state / "approved").mkdir(parents=True)
    (state / "workbench.conf").write_text("request_timeout_ms=5000\n")
    shutil.copytree(root / "base", state / "approved/demo")
    (root / "ledger").mkdir()
    serve = [*launch, "serve", app, manifest, pin]
    with service(serve, app, state) as (query, key):
        results = [
            trial(action, query, key, root, app, assets, launch, original)
            for action in ("accept", "reject")
        ]
        sp.run(verify, check=True, env={}, timeout=30)
    with service(serve, app, state) as (query, fresh):
        assert key != fresh and len({rec["run"] for _, rec, _ in results}) == 2
        for history, record, restored in results:
            assert (
                json.loads(
                    sp.check_output(history, env={}, stdin=sp.DEVNULL, timeout=20)
                )
                == record
            )
            wid = record["workspace"]
            assert (
                query("inspect", wid)[2] == restored
                and _tree(state / "workspaces" / wid / "tree") == original
            )
    assert crate(root / "recheck") == original
    checkout(REPO / "workbench", original)
    accepted, rejected = [rec for _, rec, _ in results]
    assert accepted["action"] == "accept" and rejected["action"] == "reject"
    dest = root / "review.git"
    candidate = _tree(root / "accept/session/review/output/candidate")
    assert candidate == change(original, "accept")
    ref, commit = export_review(REPO, base_commit, dest, accepted, original, candidate)
    assert git(dest, "for-each-ref", "--format=%(refname)").decode().splitlines() == [
        ref
    ]
    assert git(REPO, "rev-parse", "HEAD").decode().strip() == base_commit
    checkout(REPO / "workbench", original)
    (root / "handoff.json").write_text(
        json.dumps(
            {
                "base": base_commit,
                "ref": ref,
                "commit": commit,
                "candidate": accepted["candidate"],
            },
            indent=2,
        )
    )
    print("PASS isolated Git review branch", ref, commit, "no rejected ref")
    (root / "result.json").write_text(
        json.dumps([rec for _, rec, _ in results], indent=2)
    )
    print("PASS restart, source and installation unchanged")
