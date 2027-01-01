"""Build the trusted offline tools overlay and check the outer guest's serial log."""

import os
import re
import subprocess as sp
import sys
from pathlib import Path


def check(path):
    lines = path.read_text(encoding="ascii").splitlines()
    tree = (path.parent / "source.tree").read_text().strip()
    if not re.fullmatch("[0-9a-f]{40}", tree):
        raise ValueError("unconfirmed guest tree")
    events = [
        x
        for x in lines
        if x.startswith(
            ("PASS ", "Verified source tree", "QUALIFICATION_EXIT=", "Transport exit")
        )
    ]
    if len(events) < 3 or events.pop(2) != "Verified source tree " + tree:
        raise ValueError("missing or misplaced source verification")
    if (
        len(events) != 8
        or events[-1] != lines[-1]
        or events[:2]
        != ["PASS private guest UID 1000 loopback only", "PASS browser sandbox smoke"]
    ):
        raise ValueError("missing or unexpected guest events")
    ids = []
    for index, action in enumerate(("accept", "reject"), 2):
        m = re.fullmatch(
            "PASS "
            + action
            + " ([0-9a-f]{32}) 23 tests, browser confirmation, history and exact restore",
            events[index],
        )
        if not m:
            raise ValueError("incomplete trial")
        ids.append(m[1])
    if (
        ids[0] == ids[1]
        or not re.fullmatch(
            "PASS isolated Git review branch refs/heads/review/"
            + ids[0]
            + " [0-9a-f]{40} no rejected ref",
            events[4],
        )
        or events[5:7]
        != ["PASS restart, source and installation unchanged", "QUALIFICATION_EXIT=0"]
        or not re.fullmatch(r"Transport exit 0 elapsed [0-9]+(?:\.[0-9]+)?", events[7])
    ):
        raise ValueError("invalid handoff or transport")


def tools():
    import greenlet
    import playwright

    root = Path.cwd() / "tools-map"
    root.mkdir()
    chrome = Path(os.environ["CHROME"])
    libs = Path(os.environ["CHROME_LIB"])
    driver = Path(playwright.__file__).parent

    def add(name, source):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        target = Path(source).resolve(strict=True)
        if not target.is_file() or "\n" in name:
            raise ValueError(name)
        if not path.is_symlink():
            path.symlink_to(target)
        assert path.resolve() == target

    def tree(prefix, folder):
        for p in folder.rglob("*"):
            if p.is_file() and "__pycache__" not in p.parts:
                add(prefix + "/" + str(p.relative_to(folder)), p)

    tree("opt/modules/playwright", driver)
    tree("opt/modules/greenlet", Path(greenlet.__file__).parent)
    tree("opt/fonts", Path(os.environ["FONT_DIR"]))
    for name in [
        "chrome",
        "chrome_crashpad_handler",
        "chrome_100_percent.pak",
        "chrome_200_percent.pak",
        "icudtl.dat",
        "resources.pak",
        "locales/en-US.pak",
        "v8_context_snapshot.bin",
        "libEGL.so",
        "libGLESv2.so",
    ]:
        add("opt/browser/" + name, chrome.parent / name)
    git = Path("/usr/bin/git")
    for name in ["git", "git-upload-pack"]:
        add("usr/bin/" + name, git)
    for exe in [
        chrome,
        chrome.parent / "chrome_crashpad_handler",
        driver / "driver/node",
        git,
    ]:
        extra = exe.parent == chrome.parent
        for line in sp.check_output(
            ["ldd", exe], env={"LD_LIBRARY_PATH": str(libs)} if extra else {}, text=True
        ).splitlines():
            if "=>" in line:
                name, _, src, *_ = line.split()
                add(("opt/browser-lib/" if extra else "usr/lib64/") + name, src)
    with open("browser.gz", "xb") as out:
        files = [str(p.relative_to(root)) for p in sorted(root.rglob("*"))]
        with sp.Popen(["gzip", "-1"], stdin=sp.PIPE, stdout=out) as z:
            sp.run(
                ["cpio", "-oL", "-H", "newc", "--quiet", "--owner=0:0"],
                cwd=root,
                input=("\n".join(files) + "\n").encode(),
                stdout=z.stdin,
                check=True,
            )
            z.stdin.close()
            assert z.wait() == 0


if __name__ == "__main__":
    if not __debug__ or not sys.flags.isolated or not os.getuid():
        sys.exit("Use python -IB as private owner")
    os.umask(0o077)
    if sys.argv[1:] == ["tools"]:
        tools()
    elif len(sys.argv) == 3 and sys.argv[1] == "check":
        check(Path(sys.argv[2]))
    else:
        sys.exit("tools | check LOG")
