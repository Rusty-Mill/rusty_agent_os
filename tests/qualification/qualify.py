import hashlib
import json
import os
import secrets
import selectors
import shutil
import subprocess as sp
import sys
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path

D = Path.cwd()
opt = Path("/opt")
sys.path.insert(0, str(opt))
from proof import before_build, finish, refusal

app = D / "app"
tools = D / "trusted"
root = D / "daemon"
assets = opt / "assets"
scratch = D / "scratch"
daemon = app / "bin/raosd"
dist = opt / "dist"
pins = json.loads((dist / "pins.json").read_bytes())
pin = pins["repeat.json"]


def sha(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


assert __debug__ and os.getuid() == os.geteuid() == 1000 and not list(D.iterdir())
assert os.listdir("/sys/class/net") == ["lo"]
assert (
    int(Path("/proc/self/status").read_text().split("CapEff:")[1].split()[0], 16) == 0
)
print(
    "PASS fresh owner UID 1000, no effective caps, loopback only, kernel",
    os.uname().release,
)
archive = dist / "coding.tar"
assert (
    sha(archive) == pins["repeat.tar"]
    and sha(dist / "installation.py") == pins["installation.py"]
    and sha(dist / "coding.json") == pin
)
app.mkdir()
tools.mkdir()
for name in ["installation.py", "coding.json"]:
    shutil.copyfile(dist / name, tools / name)
with tarfile.open(archive, "r:") as tar:
    tar.extractall(app, filter="data")
py = [sys.executable, "-ISB"]
launcher = [*py, tools / "installation.py"]
manifest = tools / "coding.json"
verify = [*launcher, "verify", app, assets, manifest, pin]


def verified():
    assert b"63 entries" in sp.check_output(verify, timeout=45)


verified()
print("PASS independent archives, manifest, 63 entries and sandbox")
style = app / "tools/flow/ui/history.css"
data = style.read_bytes()
style.write_bytes(data + b"!")
refusal(
    sp.run(verify, capture_output=True, timeout=45, check=False),
    b"Installation verification failed; stop and inspect the trusted inputs.\n",
)
style.write_bytes(data)
verified()
print("PASS modified install refused and original restored")
for command in [
    ["rustc", "--version"],
    ["cargo", "--version"],
    ["qemu-system-x86_64", "--version"],
]:
    print(sp.check_output(command).decode().splitlines()[0])
scratch.mkdir()
assert (
    sp.check_output(
        [*py, app / "tools/buildvm/run.py", assets, scratch, "--check-only"]
    )
    == b"BuildVM ready\n"
)
print("PASS installed BuildVM prerequisites and capacity")
root.mkdir()
(root / "approved").mkdir()
(root / "workbench.conf").write_text("request_timeout_ms=5000\n")


@contextmanager
def service():
    key = secrets.token_hex(32).encode() + b"\n"
    p = sp.Popen(
        [*launcher, "serve", app, manifest, pin, root],
        stdin=sp.PIPE,
        stdout=sp.PIPE,
        env={},
    )

    def query(cmd, *args):
        return (
            sp.check_output([daemon, cmd, root, *args], input=key, timeout=20)
            .decode()
            .strip()
        )

    try:
        p.stdin.write(key)
        p.stdin.close()
        with selectors.DefaultSelector() as sel:
            sel.register(p.stdout, selectors.EVENT_READ)
            assert sel.select(55)
        assert p.stdout.readline() == b"ready\n" and query("status") == "running"
        yield query, key
        assert (
            query("stop") == "stopping"
            and p.wait(timeout=15) == 0
            and not os.path.lexists(root / "control.sock")
        )
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
        p.stdout.close()


base = D / "baseline"
base.mkdir()
(base / "src").mkdir()
old = "fn next(x: u8) -> u8 { x + 1 }"
source = (
    old
    + '\nfn main() { println!("{}", next(255)); }\n#[test] fn saturates() { assert_eq!(next(255), 255); }\n'
)
(base / "Cargo.toml").write_text(
    '[package]\nname="fixture"\nversion="0.1.0"\nedition="2021"\n'
)
(base / "Cargo.lock").write_text(
    'version = 4\n\n[[package]]\nname = "fixture"\nversion = "0.1.0"\n'
)
(base / "src/main.rs").write_text(source)
shutil.copytree(base, root / "approved/demo")
with service() as (q, key):
    row = q("create", "demo")
    _, wid, head, _ = row.split()
    rev = q("snapshot", wid, head).split()[2]
    managed = root / "workspaces" / wid / "tree/src/main.rs"
    managed.write_text("unsaved")
    restored = q("restore", wid, head, rev)
    assert restored.split()[2] != head and managed.read_text() == source
    print("PASS verified daemon, create, snapshot, restore under fresh revision")
ledger = D / "ledger"
ledger.mkdir()


def history(session):
    return sp.run(
        [
            *launcher,
            "history",
            app,
            manifest,
            pin,
            "--session",
            session,
            "--attest-dir",
            ledger,
        ],
        check=False,
        env={},
        stdin=sp.DEVNULL,
        capture_output=True,
        timeout=60,
    )


def trial(provider, q, fresh, *, decline=False):
    bad = provider == "codex"
    action = "accept" if provider == "claude" else "reject"
    new = (
        "fn next(x: u8) -> u8 { x.wrapping_add(1) }"
        if bad
        else "fn next(x: u8) -> u8 { x.saturating_add(1) }"
    )
    _, wid, head, _ = q("create", "demo").split()
    managed = root / "workspaces" / wid / "tree/src/main.rs"

    import http.client
    import pty
    import re
    import select

    trial_root = D / ("decline" if decline else provider + "-trial")
    trial_root.mkdir()
    route = trial_root / provider
    record = trial_root / "prompt"
    session = trial_root / "session"
    route.write_text(
        "#!/usr/bin/python3 -ISB\nimport sys,json\nwith open("
        + repr(str(record))
        + ',"xb") as f:data=sys.stdin.buffer.read();f.write(data)\nprint(json.dumps({"id":json.loads(data)["id"],"replacement":'
        + repr(new)
        + "}))\n"
    )
    route.chmod(0o700)
    cmd = [
        *launcher,
        "start",
        app,
        assets,
        manifest,
        pin,
        "--raosd",
        daemon,
        "--root",
        root,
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
        "src/main.rs",
        "--coding-" + provider,
        route,
        "--attest-cli",
        app / "bin/attest-cli",
        "--attest-dir",
        ledger,
        "--ttl",
        "1800",
    ]
    fdin, fdout = os.pipe()
    os.write(fdout, fresh)
    os.close(fdout)
    pid, fd = pty.fork()
    if pid == 0:
        os.dup2(fdin, 0)
        os.close(fdin)
        os.execv(cmd[0], cmd)
    os.close(fdin)
    buf = bytearray()

    def waitfor(marker, limit=70):
        end = time.monotonic() + limit
        while marker not in buf:
            if time.monotonic() > end:
                raise RuntimeError("phase deadline")
            if select.select([fd], [], [], 2)[0]:
                try:
                    data = os.read(fd, 8192)
                except OSError:
                    data = b""
                if not data:
                    for phrase in [
                        b"workflow stopped",
                        b"Workflow stopped",
                        b"BuildVM preflight",
                        b"runner unavailable",
                        b"Permission denied",
                        b"No such file",
                        b"ValueError",
                        b"TimeoutExpired",
                        b"RuntimeError",
                        b"Coding preflight",
                        b"AssertionError",
                    ]:
                        if phrase in buf:
                            print("Diagnostic class:", phrase.decode())
                    print(
                        "recorded, proposal, review:",
                        record.exists(),
                        (session / "proposal.bin").exists(),
                        (session / "review/review.json").exists(),
                    )
                    raise RuntimeError("owner flow exited")
                buf.extend(data)
                assert len(buf) < 131072

    reaped = False
    try:
        waitfor(b"selected Rust span")
        os.write(
            fd,
            (
                json.dumps({"instruction": "Fix overflow at 255", "source": old}) + "\n"
            ).encode(),
        )
        waitfor(b"SEND " + provider.encode())
        assert not record.exists()
        os.write(fd, b"SEND " + provider.encode() + b"\n")
        waitfor(b"Type BUILD")
        assert (
            record.read_bytes()
            == bytes(buf)
            .replace(b"\r", b"")
            .split(b"check for secrets):\n")[1]
            .split(b"\nType SEND " + provider.encode())[0]
            and new.encode() in buf
        )
        before_build(session, scratch)
        if decline:
            os.write(fd, b"NO\n")
            reaped = True
            finish(pid, False)
            before_build(session, scratch)
            assert (
                q("inspect", wid).split()[2] == head and managed.read_text() == source
            )
            print("PASS declined BUILD left proposal unprepared")
            return
        os.write(fd, b"BUILD\n")
        waitfor(b"Ctrl-C", 1060)
        addr = re.search(rb"http://127\.0\.0\.1:(\d+)", buf)[1].decode()
        code = re.search(rb"Browser code: ([a-f0-9]{64})", buf)[1].decode()

        def post(path, body, status=200):
            c = http.client.HTTPConnection("127.0.0.1", int(addr), timeout=35)
            c.request(
                "POST",
                path,
                json.dumps(body),
                {
                    "Content-Type": "application/json",
                    "Origin": "http://127.0.0.1:" + addr,
                },
            )
            ans = c.getresponse()
            assert ans.status == status
            data = json.load(ans)
            c.close()
            return data

        token = post("/unlock", {"code": code})["token"]
        preview = post("/preview", {"token": token})
        review = preview["review"]
        diag = review["diagnostics"]
        checks = {
            "pending": review["state"] == "pending",
            "observed": review["observed"],
            "transport": "QEMU exit 0" in diag,
            "diff": new in review["diff"],
        }
        print("Review checks", checks)
        assert checks == {
            "pending": True,
            "observed": not bad,
            "transport": True,
            "diff": True,
        }
        counts = re.findall(
            r"test result: (ok|FAILED)\. (\d+) passed; (\d+) failed", diag
        )
        print(provider, counts)
        assert counts == ([("FAILED", "0", "1")] if bad else [("ok", "1", "0")])
        body = dict(
            token=token,
            ticket=preview["ticket"],
            **{k: review[k] for k in ("run", "workspace", "target", "candidate")},
        )
        assert review["workspace"] == wid and review["target"] == head
        print("PASS", provider, "exact prompt and BUILD")
        if bad:
            post("/decide", dict(body, action="accept"), 409)
        result = post("/decide", dict(body, action=action))["review"]
        assert result["state"] == action + "ed"
    finally:
        try:
            if not reaped:
                finish(pid, True)
        finally:
            os.close(fd)
    saved = history(session)
    saved.check_returncode()
    entry = json.loads(saved.stdout)
    assert (
        entry["state"] == action + "ed"
        and entry["provider"] == provider
        and entry["run"] == review["run"]
        and entry["evidence"] == "verified"
        and entry["candidate"] == review["candidate"]
        and entry["observed"] == (not bad)
    )
    if action == "accept":
        promoted = entry["promoted_head"]
        assert promoted != head and managed.read_text() == source.replace(old, new)
        assert q("restore", wid, promoted, entry["checkpoint"]).split()[2] not in (
            head,
            promoted,
        )
    else:
        assert q("inspect", wid).split()[2] == head
    assert (
        managed.read_text()
        == source
        == (base / "src/main.rs").read_text()
        == (root / "approved/demo/src/main.rs").read_text()
    )
    assert not list(scratch.iterdir())
    print(
        "PASS",
        provider,
        {
            "claude": "accepted and restored",
            "codex": "failed test, acceptance refused, rejected",
            "hermes": "rejected",
        }[provider],
    )
    return session, saved.stdout


with service() as (q, fresh):
    assert (
        fresh != key and q("inspect", wid) == restored and managed.read_text() == source
    )
    denial = sp.run(
        [daemon, "status", root],
        input=key,
        capture_output=True,
        check=False,
        timeout=20,
    )
    refusal(denial, b"raosd: management request rejected\n")
    print("PASS clean stop, fresh-key restart, old key refused, state retained")
    trial("claude", q, fresh, decline=True)
    results = [trial(p, q, fresh) for p in ("claude", "codex", "hermes")]
for session, data in results:
    again = history(session)
    again.check_returncode()
    assert again.stdout == data
    report = session / "review/review.json"
    original = report.read_bytes()
    report.write_bytes(b"{}")
    failed = history(session)
    refusal(failed, b"History unavailable or inconsistent. Do not retry an action.\n")
    report.write_bytes(original)
    restored_history = history(session)
    restored_history.check_returncode()
    assert restored_history.stdout == data
verified()
print("PASS verified history, tampering refused, installation intact")
