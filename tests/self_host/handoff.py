"""Private review branch for the self-host fixture only, not an approval API."""

import os
import re
import subprocess as sp

from controller import _digest


def git(repo, *args, data=b""):
    env = {
        "PATH": os.defpath,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_TERMINAL_PROMPT": "0",
    }
    return sp.check_output(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "user.name=Workbench rehearsal",
            "-c",
            "user.email=offline@localhost",
            *args,
        ],
        cwd=repo,
        input=data,
        env=env,
        timeout=30,
    )


def export_review(repo, base, dest, record, original, candidate):
    # Only called with the installed reader's verified result, never user-supplied JSON.
    if (
        record.get("action") != "accept"
        or record.get("state") != "accepted"
        or record.get("observed") is not True
        or record.get("evidence") != "verified"
        or not re.fullmatch("[0-9a-f]{32}", record.get("run", ""))
        or not re.fullmatch("[0-9a-f]{32}", record.get("promoted_head", ""))
        or record.get("candidate") != _digest(candidate)
    ):
        raise ValueError("no verified acceptance")
    path = "src/main.rs"
    if candidate.keys() != original.keys() or {
        p for p in candidate if original[p] != candidate[p]
    } != {path}:
        raise ValueError("expected exactly one reviewed file")
    if git(repo, "rev-parse", "HEAD").decode().strip() != base:
        raise ValueError("source moved")
    prefix = "workbench/"
    files = git(
        repo,
        "ls-tree",
        "-rz",
        base,
        "--",
        "workbench/src",
        "workbench/Cargo.toml",
        "workbench/Cargo.lock",
    )
    names = set()
    for row in files.rstrip(b"\0").split(b"\0"):
        meta, name = row.decode("ascii").split("\t")
        short = name.removeprefix(prefix)
        if not meta.startswith("100644 blob ") or git(
            repo, "cat-file", "blob", base + ":" + name
        ) != original.get(short):
            raise ValueError("wrong baseline bytes or mode")
        names.add(short)
    if names != original.keys():
        raise ValueError("incomplete baseline")
    # A fresh bare object database: no checkout, attribute filters, remote or shared index.
    dest.mkdir(mode=0o700)
    git(dest, "init", "--bare", "--initial-branch=unborn", "--template=", ".")
    git(dest, "fetch", "--no-tags", "--no-write-fetch-head", str(repo), base)
    git(dest, "read-tree", base)
    blob = (
        git(dest, "hash-object", "-w", "--stdin", data=candidate[path]).decode().strip()
    )
    git(dest, "update-index", "--cacheinfo", "100644", blob, prefix + path)
    tree = git(dest, "write-tree").decode().strip()
    ref = "refs/heads/review/" + record["run"]
    commit = (
        git(
            dest,
            "commit-tree",
            tree,
            "-p",
            base,
            "-m",
            "Offline review " + record["run"] + " " + record["candidate"],
        )
        .decode()
        .strip()
    )
    if (
        git(dest, "diff-tree", "-r", "--name-only", "-z", base, commit)
        != b"workbench/src/main.rs\0"
        or git(dest, "cat-file", "blob", commit + ":" + prefix + path)
        != candidate[path]
        or git(dest, "remote")
    ):
        raise ValueError("unexpected review content")
    git(dest, "update-ref", ref, commit, "")
    if git(dest, "rev-parse", ref).decode().strip() != commit:
        raise ValueError("unconfirmed review ref")
    return ref, commit
