#!/usr/bin/python3 -IB
"""One approved edit-note session, between native MCP and the sibling raosd."""
import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path


DAEMON = Path(__file__).resolve().with_name('raosd')


def private(path, limit):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (info.st_uid != os.geteuid() or info.st_mode != stat.S_IFREG | 0o600
                or info.st_nlink != 1 or info.st_size > limit):
            raise ValueError
        return stream.read(limit + 1)


def exact_request(pairs):
    request = dict(pairs)
    if len(pairs) != 3 or request.keys() != {'root', 'workspace', 'head'}:
        raise ValueError
    return request


def dispatch(op, directory, *args):
    session = Path(directory)
    info = session.lstat()
    if (not session.is_absolute() or info.st_uid != os.geteuid()
            or info.st_mode != stat.S_IFDIR | 0o700):
        raise ValueError
    request = json.loads(private(session / 'request.json', 32768).decode(),
                         object_pairs_hook=exact_request)
    root, wid, head = request['root'], request['workspace'], request['head']
    if (not isinstance(root, str) or not root.startswith('/')
            or not all(re.fullmatch('[a-f0-9]{32}', value) for value in (wid, head))):
        raise ValueError
    key = sys.stdin.buffer.read(66)
    if not re.fullmatch(rb'[a-f0-9]{64}\n', key) or key != private(session / 'key', 65):
        raise ValueError

    def cli(command, *fields):
        return subprocess.run([DAEMON, command, root, *fields], env={}, input=key,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=4, check=True).stdout

    if op == 'status-run' and len(args) == 1:
        rid = args[0]
        if (not re.fullmatch('[a-f0-9]{32}', rid)
                or private(session / 'accepted', 33) != f'{rid}\n'.encode()):
            raise ValueError
        reply = cli(op, rid)
        states = 'accepted|running|stopping|unknown|completed|failed|cancelled|timed_out|denied'
        if not re.fullmatch(f'status {rid} ({states})\n'.encode(), reply):
            raise ValueError
        return reply

    if (op, args) not in [('scope', ()), ('run', (wid, head, '5000'))]:
        raise ValueError
    scope = f'scope {wid} {head} edit-note\n'.encode()
    if cli('scope') != scope:
        raise ValueError
    if op == 'scope':
        return scope

    # A lost response can still mean a live run. Never release this claim.
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    os.close(os.open(session / 'claimed', flags, 0o600))
    reply = cli('run', *args)
    match = re.fullmatch(rb'run ([a-f0-9]{32}\n)', reply)
    if not match:
        raise ValueError
    pending = session / 'accepted.tmp'
    with os.fdopen(os.open(pending, flags, 0o600), 'wb') as stream:
        stream.write(match[1])
    pending.rename(session / 'accepted')
    return reply


if __name__ == '__main__':
    try:
        sys.stdout.buffer.write(dispatch(*sys.argv[1:]))
    except (OSError, ValueError, TypeError, KeyError, RecursionError, subprocess.SubprocessError):
        sys.exit(1)
