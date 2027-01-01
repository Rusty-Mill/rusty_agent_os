import hashlib
import os
import subprocess as sp
import sys
from pathlib import Path

if not __debug__ or not sys.flags.isolated or os.getuid() == 0:
    sys.exit("Run as private owner with python3 -ISB")
D = Path.cwd()
T = Path(os.environ["QEMU_ROOT"])
A = Path(os.environ["ASSETS"])
sys.path.insert(0, str(D / "app/tools/buildvm"))
import run

os.umask(0o077)
root = D / "map"
root.mkdir()


def add(target, path):
    path = Path(path).resolve(strict=True)
    assert path.is_file()
    out = root / target
    out.parent.mkdir(exist_ok=True, parents=True)
    if not out.is_symlink():
        out.symlink_to(path)
    assert out.resolve() == path


for key, value in run.PINS.items():
    assert hashlib.sha256((A / key).read_bytes()).hexdigest() == value
for f in ("kernel", "base.cpio", "raos-sandbox", "raos-sandbox.sha256"):
    add("opt/assets/" + f, A / f)
for f in ("coding.tar", "coding.json", "installation.py", "pins.json"):
    add("opt/dist/" + f, D / f)
for f in ("cpio", "setpriv"):
    add("usr/bin/" + f, "/usr/bin/" + f)
rust = Path(os.environ["RUSTUP_HOME"]) / "toolchains" / ("stable-" + run.TARGET)
for n, s, x in run.runtime_files(rust):
    n = str(n)
    if n.startswith("rust/"):
        add("opt/rustup/toolchains/stable-" + run.TARGET + "/" + n[5:], s)
    elif n.startswith("usr/lib64/"):
        add(n, s)
q = T / "usr/bin/qemu-system-x86_64"
add("opt/bin/qemu-real", q)
for line in sp.check_output(
    ["ldd", q],
    env=dict(os.environ, LD_LIBRARY_PATH=str(T / "usr/lib/x86_64-linux-gnu")),
    text=True,
).splitlines():
    if "=>" in line:
        name, _, src, *_ = line.split()
        add("usr/lib64/" + name, src)
for n in ["qemu", "seabios"]:
    for p in (T / "usr/share" / n).rglob("*"):
        if p.is_file():
            add("opt/share/" + n + "/" + str(p.relative_to(T / "usr/share" / n)), p)
files = [str(p.relative_to(root)) for p in sorted(root.rglob("*"))]
with (D / "machine.gz").open("xb") as out:
    z = sp.Popen(["gzip", "-1"], stdin=sp.PIPE, stdout=out)
    sp.run(
        ["cpio", "-oL", "-H", "newc", "--quiet", "--owner=0:0"],
        cwd=root,
        input=("\n".join(files) + "\n").encode(),
        stdout=z.stdin,
        check=True,
    )
    z.stdin.close()
    assert z.wait() == 0
print(len(files), (D / "machine.gz").stat().st_size)
