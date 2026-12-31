"""Owner-only binding for fixed usage and version edits. Never execute or serve input bytes."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat


USAGE = b'usage: raosd serve|status|stop|list PRIVATE_DIR'
TITLE = b'Rusty Agent OS Workbench'
MAIN = Path('src/main.rs')
LINE = b'            "' + USAGE + b' or \\'
NEW_LINE = LINE.replace(USAGE, TITLE + br'\n' + USAGE)
CHECKS = dict(before_build=0, before_usage=1, before_matches=True,
              after_build=0, after_usage=1, after_matches=True, tests=0)


def require(condition):
    if not condition:
        raise ValueError('verification failed')


def digest(tree):
    h = hashlib.sha256()
    for path, data in sorted(tree.items(), key=lambda item: os.fsencode(item[0])):
        h.update((b'D' if data is None else b'F') + os.fsencode(path) + b'\0')
        if data is not None:
            h.update(len(data).to_bytes(8, 'big'))
            h.update(data)
    return h.hexdigest()


def private(folder, root):
    require(folder == folder.resolve(strict=True) and not folder.is_relative_to(root.resolve()))
    info = folder.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700)


def read(path, mode, limit):
    require(path == path.resolve(strict=True))
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == mode and info.st_size <= limit)
        data = stream.read(limit + 1)
        require(len(data) == info.st_size)
        return data


def image(root, workspace, revision, head):
    # history.rs preorder image. Only automated edits (1 MiB preflight plus framing/edit).
    raw = read(root / 'workspaces' / workspace / 'history' / revision, 0o400, 2 << 20)
    stream = io.BytesIO(raw)
    prefix = f'snapshot {workspace} {revision} {head} '.encode()
    require(re.fullmatch(prefix + rb'[0-9]+ [0-9]+\n', stream.readline(160)))

    def take(size):
        data = stream.read(size)
        require(len(data) == size)
        return data

    require(int.from_bytes(take(8), 'little') == len(raw))
    require(take(4) == b'D' + (0o700).to_bytes(2, 'little') + b'\0')  # unnamed root
    tree, stack = {}, []
    while True:
        tag = take(1)
        if tag == b'E':
            if not stack:
                require(stream.tell() == len(raw))
                return tree
            stack.pop()
            continue
        require(tag in (b'F', b'D') and len(stack) < 64 and len(tree) < 8191)
        size = take(3)[2]  # skip normalized permission bits
        name = take(size)
        require(name not in (b'', b'.', b'..') and b'/' not in name and b'\0' not in name)
        path = Path(*stack, os.fsdecode(name))
        require(path not in tree)
        if tag == b'D':
            stack.append(path.name)
            tree[path] = None
        else:
            tree[path] = take(int.from_bytes(take(4), 'little'))


FLAGS = ('--version', '-V')
ANCHOR = b'    let op = args.next().ok_or_else(usage)?;\n'


def proposal(baseline, flag):
    require(flag in FLAGS and baseline.get(MAIN))
    main = baseline[MAIN]
    require(main.count(ANCHOR) == 1)
    addition = (
        b'    if op == "' + flag.encode('ascii') + b'" && args.len() == 0 {\n'
        b'        println!("raosd {}", env!("CARGO_PKG_VERSION"));\n'
        b'        return Ok(());\n'
        b'    }\n'
    )
    return baseline | {MAIN: main.replace(ANCHOR, ANCHOR + addition)}


def expected(root, header, flag=None):
    require(re.fullmatch('preview' + ' [a-f0-9]{32}' * 9, header))
    _, run, parent, checkpoint, child, output, target, source, current, live = header.split()
    require(current == target and live == source)
    baseline = image(root, parent, checkpoint, target)
    candidate = image(root, child, output, source)
    if flag is not None:
        require(candidate == proposal(baseline, flag))
        checks = dict(before_build=0, before_usage=1, before_selected=1, before_other=1,
                      before_extra=1, before_matches=True, after_build=0, after_usage=1,
                      after_selected=0, after_other=1, after_extra=1, after_matches=True)
        return dict(verified=True, flag=flag, checks=checks, baseline_sha256=digest(baseline),
                    candidate_sha256=digest(candidate))
    main = baseline.get(MAIN)
    require(main and main.count(USAGE) == 1 and TITLE not in main and LINE in main.split(b'\n'))
    require(candidate == baseline | {MAIN: main.replace(LINE, NEW_LINE)})
    result = dict(verified=True, checks=CHECKS, baseline_sha256=digest(baseline),
                  candidate_sha256=digest(candidate))
    return result


def encode(header, report):
    return json.dumps(dict(preview=header, report=report), sort_keys=True).encode('ascii')


def attach(folder, root, rows, preview):
    flag = preview.get('flag')
    changes = ['M src/main.rs'] + (['version ' + flag] if flag is not None else [])
    if folder is None or rows[1:] != changes:
        return
    try:
        private(folder, root)
        saved = read(folder / (preview['run'] + '.json'), 0o600, 1024)
        result = expected(root, rows[0], flag)
        # Byte equality rejects unknown fields, duplicate keys and wrong JSON types.
        if saved == encode(rows[0], result):
            if flag is None:
                result['diff'] = (b'-' + LINE + b'\n+' + NEW_LINE).decode('ascii')
            preview['independent'] = result
    except (OSError, RuntimeError, ValueError):
        pass  # Optional evidence never replaces or blocks the daemon preview.
