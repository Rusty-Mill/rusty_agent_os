"""Materialize an owner-selected checkpoint for a private fixture view."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import stat
import subprocess

_ID = r"[0-9a-f]{32}"


@contextmanager
def _directory(parent, name):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def _read(parent, name, limit):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=parent), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            raise ValueError("unsupported checkpoint file")
        data = stream.read(limit + 1)
        if len(data) != info.st_size:
            raise ValueError("checkpoint file changed")
        return data


def _files(tree):
    files = {}
    remaining = 1 << 20

    def visit(directory, prefix):
        nonlocal remaining
        names = os.listdir(directory)
        if not names:
            raise ValueError("empty checkpoint directory")
        for name in names:
            if name in (".", "..") or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                raise ValueError("unsupported checkpoint path")
            path = prefix + name
            mode = os.stat(name, dir_fd=directory, follow_symlinks=False).st_mode
            if stat.S_ISDIR(mode):
                with _directory(directory, name) as child:
                    visit(child, path + "/")
            elif stat.S_ISREG(mode) and len(files) < 128:
                data = _read(directory, name, remaining)
                remaining -= len(data)
                files[path] = data
            else:
                raise ValueError("unsupported checkpoint entry or too many files")

    visit(tree, "")
    return files


def export(raosd: Path, root: Path, owner: bytes, workspace: str,
           revision: str) -> dict[str, bytes]:
    """Create a persistent branch; return independent bytes, never live paths."""
    if not (re.fullmatch(_ID, workspace) and re.fullmatch(_ID, revision)
            and re.fullmatch(rb"[0-9a-f]{64}\n?", owner)):
        raise ValueError("invalid checkpoint request")

    def request(command, *args):
        result = subprocess.run([raosd, command, root, *args], capture_output=True,
                                input=owner.removesuffix(b"\n") + b"\n", timeout=65)
        if result.returncode:
            raise ValueError("checkpoint request refused or failed")
        return result.stdout.decode("ascii")

    history = request("history", workspace)
    bases = re.findall(rf"^snapshot {workspace} {revision} ({_ID}) [1-9][0-9]* [0-9]+\n",
                       history, re.MULTILINE)
    if len(bases) != 1:
        raise ValueError("checkpoint not in workspace history")
    row = request("branch", workspace, revision)
    match = re.fullmatch(rf"workspace ({_ID}) ({_ID}) [A-Za-z0-9_-]{{1,32}}\n", row)
    if not match or match[1] == workspace:
        raise ValueError("invalid branch response")
    child, head = match.groups()
    receipt = f"{row[:-1]} branch {head}\n"
    origin = f"branch {child} {head} {workspace} {bases[0]} {revision}\n"
    try:
        with (_directory(None, root) as private,
              _directory(private, "workspaces") as store,
              _directory(store, child) as branch):
            if (_read(branch, "receipt", 256) != receipt.encode()
                    or _read(branch, "branch", 256) != origin.encode()):
                raise ValueError("branch receipt mismatch")
            with _directory(branch, "tree") as tree:
                return _files(tree)
    except OSError as exc:
        raise ValueError("cannot read checkpoint branch") from exc
