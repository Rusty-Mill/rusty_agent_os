"""Unprivileged self-hosting entry point in the disposable Linux guest only."""

import hashlib
import json
import os
import runpy
import subprocess as sp
import sys
import tarfile
from pathlib import Path

home = Path.cwd()
assert __debug__ and os.getuid() == os.geteuid() == 1000 and not list(home.iterdir())
assert os.listdir("/sys/class/net") == ["lo"]
assert (
    int(Path("/proc/self/status").read_text().split("CapEff:")[1].split()[0], 16) == 0
)
print("PASS private guest UID 1000 loopback only")
dist = Path("/opt/dist")
pins = json.loads((dist / "pins.json").read_bytes())
for name, key in [
    ("coding.tar", "repeat.tar"),
    ("coding.json", "repeat.json"),
    ("installation.py", "installation.py"),
]:
    assert hashlib.sha256((dist / name).read_bytes()).hexdigest() == pins[key]
app = home / "app"
repo = home / "src"
for path, dest in [(dist / "coding.tar", app), (Path("/opt/source.tar"), repo)]:
    dest.mkdir()
    with tarfile.open(path, "r:") as tar:
        tar.extractall(dest, filter="data")
assert (repo / "workbench/installation.py").read_bytes() == (
    dist / "installation.py"
).read_bytes()
manifest = home / "coding.json"
manifest.write_bytes((dist / "coding.json").read_bytes())
fonts = home / "fonts.conf"
fonts.write_text(
    "<fontconfig><dir>/opt/fonts</dir><cachedir>/tmp/owner/cache</cachedir></fontconfig>"
)
os.environ.update(
    APP=str(app),
    ASSETS="/opt/assets",
    MANIFEST=str(manifest),
    PIN=pins["repeat.json"],
    CHROME="/opt/browser/chrome",
    CHROME_LIB="/opt/browser-lib",
    BROWSER_FONTS=str(fonts),
)
sp.run(["git", "--version"], check=True)
sys.path.insert(0, "/opt/modules")
from playwright.sync_api import sync_playwright

with sync_playwright() as pw:
    browser = pw.chromium.launch(
        executable_path=os.environ["CHROME"],
        chromium_sandbox=True,
        env={
            **os.environ,
            "LD_LIBRARY_PATH": "/opt/browser-lib",
            "FONTCONFIG_FILE": str(fonts),
        },
        timeout=60000,
    )
    page = browser.new_page()
    page.set_content("<title>offline</title>")
    assert page.title() == "offline"
    browser.close()
print("PASS browser sandbox smoke")


# Import only trusted tracked bytes; no host remotes, credentials, index or history.
def git(*args):
    return (
        sp.check_output(
            [
                "git",
                "-c",
                "user.name=Guest fixture",
                "-c",
                "user.email=guest@localhost",
                *args,
            ],
            cwd=repo,
            env={},
            timeout=30,
        )
        .decode()
        .strip()
    )


git("init", "--initial-branch=fixture", "--template=", ".")
git("add", "-f", "--", ".")
assert git("write-tree") == Path("/opt/source.tree").read_text().strip()
git("commit", "-q", "-m", "Private guest baseline")
print("Verified source tree", git("rev-parse", "HEAD^{tree}"))
sys.argv = [str(repo / "tests/self_host/gate.py"), str(home / "run")]
runpy.run_path(sys.argv[0], run_name="__main__")
