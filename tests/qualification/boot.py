import os
import shutil
import subprocess as sp
import sys
import time
from pathlib import Path

D = Path.cwd()
A = Path(os.environ["ASSETS"])
extra = D / "extra"
extra.mkdir()
files = ["init", "opt/qualify.py", "opt/proof.py", "opt/bin/qemu-system-x86_64"]
for file in files:
    dst = extra / file
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).resolve().with_name(dst.name), dst)
    dst.chmod(0o755)
with os.fdopen(os.memfd_create("linux-qualification"), "w+b") as out:
    for path in [A / "base.cpio", D / "machine.gz"]:
        with path.open("rb") as stream:
            shutil.copyfileobj(stream, out)
        out.write(b"\x00" * (-out.tell() % 4))
        out.flush()
    sp.run(
        ["cpio", "-o", "-H", "newc", "--owner=0:0", "--quiet"],
        cwd=extra,
        input=("\n".join(files) + "\n").encode(),
        stdout=out,
        check=True,
    )
    out.seek(0)
    fd = out.fileno()
    cmd = [
        "qemu-system-x86_64",
        "-accel",
        "tcg",
        "-cpu",
        "max",
        "-m",
        "5632",
        "-smp",
        "2",
        "-nodefaults",
        "-no-user-config",
        "-display",
        "none",
        "-monitor",
        "none",
        "-serial",
        "stdio",
        "-nic",
        "none",
        "-no-reboot",
        "-sandbox",
        "on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny",
        "-kernel",
        A / "kernel",
        "-initrd",
        f"/proc/self/fd/{fd}",
        "-append",
        "console=ttyS0 quiet panic=1 rdinit=/init",
    ]
    t = time.monotonic()
    r = sp.run(cmd, pass_fds=(fd,), stdin=sp.DEVNULL, timeout=3600, check=False)
    print("Transport exit", r.returncode, "elapsed", round(time.monotonic() - t, 1))
    sys.exit(r.returncode)
