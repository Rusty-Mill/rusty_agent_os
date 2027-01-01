import os
import shutil
import subprocess as sp
import sys
import time
from pathlib import Path

D = Path.cwd()
if os.getuid() == 0 or os.geteuid() == 0:
    sys.exit("Run as an unprivileged owner")
A = Path(os.environ["ASSETS"])
extra = D / "extra"
extra.mkdir()
files = ["init", "opt/qualify.py", "opt/proof.py", "opt/bin/qemu-system-x86_64"]
images = [A / "base.cpio", D / "machine.gz"]
kvm = sys.argv[1:] == ["--self-host", "--kvm"]
if kvm or sys.argv[1:] == ["--self-host"]:
    images.append(D / "browser.gz")
    files.extend(["opt/source.tar", "opt/source.tree"])
elif sys.argv[1:]:
    sys.exit("unexpected guest type")
for file in files:
    dst = extra / file
    dst.parent.mkdir(parents=True, exist_ok=True)
    source = Path(__file__).resolve().with_name(dst.name)
    if file in ("opt/source.tar", "opt/source.tree"):
        source = D / dst.name
    elif file == "opt/qualify.py" and len(images) == 3:
        source = source.parent.parent / "self_host/guest.py"
    shutil.copyfile(source, dst)
    dst.chmod(0o755)
with os.fdopen(os.memfd_create("linux-qualification"), "w+b") as out:
    for path in images:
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
        "kvm" if kvm else "tcg",
        "-cpu",
        "host" if kvm else "max",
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
    print("Outer accelerator:", cmd[2], flush=True)
    t = time.monotonic()
    r = sp.run(cmd, pass_fds=(fd,), stdin=sp.DEVNULL, timeout=3600, check=False)
    print("Transport exit", r.returncode, "elapsed", round(time.monotonic() - t, 1))
    sys.exit(r.returncode)
