"""Check for a committed coding promotion. Does not submit or retry decisions."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from controller import _ID, _digest, _directory, _read, _require, _tree
from start import open_ledger


class NoCommit(Exception):
    """A complete event scan did not identify a unique matching promotion."""


def intent(session, ledger, *, incomplete=False):
    saved = _directory(_directory(session) / 'review')
    run = _read(saved / 'run', 32).decode('ascii')
    _require(re.fullmatch(_ID, run))
    prefix = 'flow:' + run + ':'
    events = ('proposal', 'build_test', 'decision', 'promotion_intent')
    absent = (prefix + 'outcome',) if incomplete else ()
    records = ledger.observations((prefix + event for event in events), absent=absent)
    proposal, build, decision, pending = (records[prefix + event] for event in events)
    for name, facts in zip(events, (proposal, build, decision, pending)):
        _require(facts['event'] == name and facts['run'] == run)
        for key in ('workspace', 'target', 'proposal_sha256'):
            _require(facts[key] == pending[key])
    for key in ('workspace', 'target', 'child', 'revision', 'checkpoint'):
        _require(re.fullmatch(_ID, pending[key]))
    _require(proposal['provider'] in ('claude', 'codex', 'hermes'))
    _require(decision['action'] == pending['action'] == 'accept' and build['observed'] is True)
    _require(decision['candidate'] == pending['candidate'] == build['candidate'])
    _require(re.fullmatch('[0-9a-f]{64}', pending['candidate']))
    raw = _read(saved / 'review.json', 64 << 20)
    _require(sha256(raw).hexdigest() == build['review_sha256'] == decision['review_sha256']
             == pending['review_sha256'])
    local = {key: decision[key] for key in ('run', 'workspace', 'target', 'action',
                                           'candidate', 'review_sha256')}
    _require(_read(saved / 'decision.json', 1024) == json.dumps(local).encode())
    _require(_read(saved / 'promotion', 66) ==
             f"{pending['child']} {pending['revision']}\n".encode())
    _require(sha256(_read(saved / 'proposal', 1 << 20)).hexdigest() == pending['proposal_sha256'])
    return dict(pending, provider=proposal['provider'])


def matches_workspace(root, workspace, inspection, promoted, candidate):
    kind, wid, head, _ = inspection.split()
    _require(kind == 'workspace' and wid == workspace and re.fullmatch(_ID, head))
    if head != promoted:
        return False
    live = _directory(_directory(root / 'workspaces') / workspace) / 'tree'
    return _digest(_tree(live)) == candidate


def accepted_current(binary, root, owner, record):
    workspace = record['workspace']
    result = subprocess.run([binary, 'inspect', root, workspace], input=owner, env={},
                            capture_output=True, check=True, timeout=15)
    return matches_workspace(root, workspace, result.stdout.decode('ascii'),
                             record['promoted_head'], record['candidate'])


def check(binary, root, owner, pending):
    workspace = pending['workspace']
    deadline = time.monotonic() + 20

    def query(op, *args):
        _require(op in ('events', 'inspect'))
        result = subprocess.run([binary, op, root, workspace, *args], input=owner,
                                capture_output=True, check=True, env={},
                                timeout=max(0, deadline - time.monotonic()))
        return result.stdout.decode('ascii')

    match = dict(workspace=workspace, target=workspace, kind='publication', result='committed',
                 op='promote', input=pending['target'], child=pending['child'],
                 checkpoint=pending['revision'])
    found = []
    cursor = 0
    while True:
        *rows, end = query('events', str(cursor)).splitlines()
        for row in rows:
            cursor += 1
            fields = dict(pair.split('=', 1) for pair in row.split())
            _require(len(fields) == len(row.split()) and fields['seq'] == str(cursor))
            if match.items() <= fields.items():
                found.append(fields['revision'])
        _require(end == f'next {cursor}')
        if not rows:
            break
    if len(found) != 1:
        raise NoCommit
    _require(re.fullmatch(_ID, found[0]) and found[0] != pending['target'])
    current = matches_workspace(root, workspace, query('inspect'), found[0], pending['candidate'])
    return dict(status='committed', current=current, promoted_head=found[0],
                **{k: pending[k] for k in ('run', 'workspace', 'target', 'candidate', 'checkpoint')})


def trusted_root(binary, directory, sessions):
    _require(os.getuid() and not sys.stdin.isatty())
    root = _directory(directory)
    info = binary.lstat()
    _require(binary == binary.resolve(strict=True) and stat.S_ISREG(info.st_mode)
             and info.st_uid in (0, os.getuid()) and not info.st_mode & 0o6022
             and not binary.is_relative_to(root) and all(not binary.is_relative_to(path) for path in sessions))
    return root


def main(*, app=None, verify_install=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    names = ['session', 'attest-dir', 'root']
    if app is None:
        names.extend(['attest-cli', 'raosd'])
    else:
        parser.set_defaults(attest_cli=app / 'bin/attest-cli', raosd=app / 'bin/raosd')
    for name in names:
        parser.add_argument('--' + name, type=Path, required=True)
    args = parser.parse_args()
    try:
        root = trusted_root(args.raosd, args.root, [args.session])
        ledger = open_ledger(args.attest_cli, args.attest_dir, (root, args.session))
        pending = intent(args.session, ledger)
        owner = sys.stdin.buffer.readline(66)
        _require(re.fullmatch(rb'[a-fA-F0-9]{64}\n', owner))
        if verify_install:
            verify_install()
        report = check(args.raosd, root, owner, pending)
        if verify_install:
            verify_install()
    except Exception:
        print(json.dumps(dict(status='unknown')))
        sys.exit(1)
    print(json.dumps(report, sort_keys=True))


if __name__ == '__main__':
    main()
