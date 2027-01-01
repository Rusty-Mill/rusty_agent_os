"""Checkpoint or initialize a private, offline coding recovery trial."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

# Importing a sibling without -B would change the installation under inspection.
if __name__ == '__main__' and not (sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode):
    raise SystemExit('Run recovery.py with python3 -ISB')

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_slot import (absent, exclusive, inventory, private, publish, require,
                          selected, stopped_socket, verify)


def fingerprint(home, pin, sessions, omitted=None):
    digest = hashlib.sha256(b'workbench-recovery-1\0' + pin.encode())
    for name in ('daemon', 'evidence', *sorted(sessions)):
        private(home / name)
        if name in sessions:
            require({entry.name for entry in (home / name).iterdir()} == {'proposal.bin', 'review'})
        entries = inventory(home / name, omitted)
        for path, (mode, content) in sorted(entries.items()):
            row = [name, str(path), mode, content.hex() if content is not None else None]
            digest.update(json.dumps(row).encode('ascii') + b'\n')
    return digest.hexdigest()


def reviews(home, pin, sessions):
    # Called only after the independent manifest and installed tree check.
    app = home / pin / 'app'
    sys.path.insert(0, str(app / 'tools/flow'))
    from coding_history import history, open_ledger, _digest, _read, _tree, _view
    from check_promotion import intent
    roots = [home / name for name in sessions]
    ledger = open_ledger(app / 'bin/attest-cli', home / 'evidence', [home / 'daemon', *roots])
    runs = set()
    for root in roots:
        saved = root / 'review'
        incomplete = absent(saved / 'outcome')
        record = None if incomplete else history(root, ledger)
        if incomplete or record['state'] == 'unknown':
            # Validate the intent, not the result. No daemon or promotion replay.
            record = intent(root, ledger, incomplete=incomplete)
            proposal = _read(root / 'proposal.bin', 1 << 20)
            require(hashlib.sha256(proposal).hexdigest() == record['proposal_sha256'])
            review = json.loads(_read(saved / 'review.json', 64 << 20))
            _view(review)
            for field in ('workspace', 'run', 'target', 'candidate'):
                require(review[field] == record[field])
            output = saved / 'output'
            require(_digest(_tree(output / 'candidate')) == record['candidate'])
            require(_read(output / 'review.diff', 8 << 20) == review['diff'].encode('ascii'))
        require(re.fullmatch('[0-9a-f]{32}', record['workspace']))
        require((home / 'daemon/workspaces' / record['workspace']).is_dir())
        require(record['run'] not in runs)
        runs.add(record['run'])


def recover(args, control):
    home, pin, dest = args.home, args.pin, args.destination
    private(dest)
    require(dest != home and home not in dest.parents and args.assets.resolve() != dest)
    with exclusive(dest):
        require(not any(dest.iterdir()))
        bound = stopped_socket(control)
        require(fingerprint(home, pin, args.sessions, control) == args.checkpoint)
        stage = Path(tempfile.mkdtemp(prefix='.incomplete-', dir=dest))
        for name in ('daemon', 'evidence', *args.sessions):
            shutil.copytree(home / name, stage / name, symlinks=True,
                            ignore=lambda parent, names: ['control.sock']
                            if Path(parent) == home / 'daemon' else [])
        release = stage / pin
        release.mkdir()
        shutil.copytree(home / pin / 'app', release / 'app', symlinks=True)
        shutil.copyfile(home / pin / 'coding.json', release / 'coding.json')
        verify(stage, args.assets, pin)
        require(fingerprint(stage, pin, args.sessions) == args.checkpoint)
        reviews(stage, pin, args.sessions)
        require(fingerprint(stage, pin, args.sessions) == args.checkpoint)
        require(fingerprint(home, pin, args.sessions, control) == args.checkpoint)
        require(os.path.samestat(bound, stopped_socket(control)))
        selected(home / 'current', [pin])
        verify(stage, args.assets, pin)
        require(absent(dest / 'trial'))
        publish(stage, stage / 'current', pin)
        stage.rename(dest / 'trial')
        print(pin)


def inspect_publication(args):
    # Observe only the final name, never promote or trust a staging directory.
    # The independently retained checkpoint already binds the verified ledger
    # and reviews. Do not open the ledger for writes or run installed code.
    require(args.destination is None and re.fullmatch('[0-9a-f]{64}', args.checkpoint or ''))
    parent = args.home
    trial = parent / 'trial'
    state = trial / 'daemon'
    release = trial / args.pin
    with exclusive(parent):
        require(list(parent.iterdir()) == [trial])
        private(trial)
        private(state)
        with exclusive(trial), exclusive(state):
            require(absent(state / 'control.sock'))
            require({p.name for p in trial.iterdir()} ==
                    {'current', 'daemon', 'evidence', args.pin, *args.sessions})
            private(release)
            require({p.name for p in release.iterdir()} == {'app', 'coding.json'})
            selected(trial / 'current', [args.pin])
            verify(trial, args.assets, args.pin)
            require(fingerprint(trial, args.pin, args.sessions) == args.checkpoint)
            selected(trial / 'current', [args.pin])
            require(absent(state / 'control.sock') and list(parent.iterdir()) == [trial])
            print('published-match')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('mode', choices=('checkpoint', 'recover-init', 'inspect'))
    parser.add_argument('home', type=Path)
    parser.add_argument('assets', type=Path)
    parser.add_argument('pin')
    parser.add_argument('sessions', nargs='+')
    parser.add_argument('--destination', type=Path)
    parser.add_argument('--checkpoint')
    args = parser.parse_args()
    require(sys.flags.isolated and sys.flags.no_site and os.getuid() == os.geteuid() != 0)
    require(re.fullmatch('[0-9a-f]{64}', args.pin))
    require(len(set(args.sessions)) == len(args.sessions))
    for name in args.sessions:
        require(re.fullmatch('[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}', name))
        require(name not in ('daemon', 'evidence', 'current', args.pin))
    home = args.home
    private(home)
    if args.mode == 'inspect':
        inspect_publication(args)
        return
    private(home / 'daemon')
    os.umask(0o077)
    control = home / 'daemon/control.sock'
    with exclusive(home), exclusive(home / 'daemon'):
        selected(home / 'current', [args.pin])
        verify(home, args.assets, args.pin)
        if args.mode == 'checkpoint':
            require(args.destination is None and args.checkpoint is None and absent(control))
            before = fingerprint(home, args.pin, args.sessions)
            reviews(home, args.pin, args.sessions)
            require(before == fingerprint(home, args.pin, args.sessions))
            verify(home, args.assets, args.pin)
            print(before)
        else:
            require(args.destination and re.fullmatch('[0-9a-f]{64}', args.checkpoint or ''))
            recover(args, control)


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt):
        sys.exit('Recovery not confirmed. Inspect private copies; do not start or retry.')
