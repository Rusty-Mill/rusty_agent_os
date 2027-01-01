"""Verify coding reviews without restoring execution authority."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from controller import _digest, _directory, _read, _require, _tree, outcome_facts
from review import _view
from start import open_ledger


def history(session, ledger):
    root = _directory(session)
    saved = _directory(root / 'review')
    outcome = outcome_facts(saved)
    prefix = 'flow:' + outcome['run'] + ':'
    events = ('proposal', 'build_test', 'decision', 'outcome')
    records = ledger.observations(prefix + event for event in events)
    proposal, build, decision, final = (records[prefix + event] for event in events)
    _require(final == outcome)
    refs = {k: outcome[k] for k in ('checkpoint', 'promoted_head') if k in outcome}
    expected = {k: v for k, v in outcome.items() if k not in refs and k != 'state'}
    _require(decision == dict(expected, event='decision'))
    for event, facts in zip(events, (proposal, build, decision, final)):
        _require(facts['event'] == event)
        for field in ('run', 'workspace', 'target', 'proposal_sha256'):
            _require(facts[field] == outcome[field])
    provider = proposal['provider']
    _require(provider in ('claude', 'codex', 'hermes'))
    _require(re.fullmatch('[0-9a-f]{64}', proposal['baseline_sha256']))
    _require(sha256(_read(root / 'proposal.bin', 1 << 20)).hexdigest() == outcome['proposal_sha256'])
    raw = _read(saved / 'review.json', 64 << 20)
    _require(sha256(raw).hexdigest() == build['review_sha256'] == outcome['review_sha256'])
    review = json.loads(raw)
    _view(review)
    _require(review['state'] == 'pending' and review['observed'] is build['observed'])
    _require(outcome['action'] != 'accept' or review['observed'])
    _require(sha256(review['diagnostics'].encode()).hexdigest() == build['diagnostics_sha256'])
    for field in ('run', 'workspace', 'target', 'candidate'):
        _require(review[field] == outcome[field])
    output = _directory(saved / 'output')
    _require(_digest(_tree(output / 'candidate')) == build['candidate'] == review['candidate'])
    _require(_read(output / 'review.diff', 8 << 20) == review['diff'].encode('ascii'))
    return dict(provider=provider, observed=review['observed'], evidence='verified', **refs,
                **{key: outcome[key] for key in ('run', 'workspace', 'target', 'candidate',
                                                'action', 'state', 'proposal_sha256')})


def reconcile(session, ledger, binary, daemon, owner):
    from check_promotion import NoCommit, accepted_current, check, intent
    saved = _directory(_directory(session) / 'review')
    try:
        (saved / 'outcome').lstat()
    except FileNotFoundError:
        incomplete = True
    else:
        record = history(session, ledger)
        if record['state'] == 'accepted' and 'promoted_head' in record:
            record['current'] = accepted_current(binary, daemon, owner, record)
        if record['state'] != 'unknown':
            return record
        incomplete = False
    pending = intent(session, ledger, incomplete=incomplete)
    _require(sha256(_read(session / 'proposal.bin', 1 << 20)).hexdigest() == pending['proposal_sha256'])
    review = json.loads(_read(saved / 'review.json', 64 << 20))
    _view(review)
    output = _directory(saved / 'output')
    _require(_digest(_tree(output / 'candidate')) == review['candidate'] == pending['candidate'])
    _require(_read(output / 'review.diff', 8 << 20) == review['diff'].encode('ascii'))
    row = {k: pending[k] for k in ('run', 'provider', 'workspace', 'target', 'candidate',
                                  'proposal_sha256', 'action')}
    row.update(observed=True, state='unresolved', interrupted=True)
    try:
        result = check(binary, daemon, owner, pending)
    except NoCommit:
        return row
    return dict(row, state='committed', current=result['current'],
                checkpoint=result['checkpoint'], promoted_head=result['promoted_head'])


def main(*, app=None, verify_install=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--html', action='store_true', help='export a read-only HTML snapshot')
    parser.add_argument('--fixtures', action='store_true', help='label HTML as offline fixture runs')
    parser.add_argument('--reconcile', action='store_true', help='check interrupted promotions for HTML')
    if app is None:
        parser.add_argument('--raosd', type=Path)
        parser.add_argument('--attest-cli', type=Path, required=True)
    else:
        parser.set_defaults(attest_cli=app / 'bin/attest-cli', raosd=None)
    parser.add_argument('--root', type=Path)
    parser.add_argument('--session', type=Path, action='append', required=True)
    parser.add_argument('--attest-dir', type=Path, required=True)
    args = parser.parse_args()
    try:
        _require(os.getuid() and all(path.is_absolute() for path in args.session))
        _require(args.html or (len(args.session) == 1 and not args.fixtures))
        if args.reconcile:
            from check_promotion import trusted_root
            if app is not None:
                args.raosd = app / 'bin/raosd'
            _require(args.html and args.raosd and args.root)
            daemon = trusted_root(args.raosd, args.root, args.session)
            ledger = open_ledger(args.attest_cli, args.attest_dir, [daemon, *args.session])
            owner = sys.stdin.buffer.readline(66)
            _require(re.fullmatch(rb'[a-fA-F0-9]{64}\n', owner))
            if verify_install:
                verify_install()
            records = [reconcile(path, ledger, args.raosd, daemon, owner) for path in args.session]
        else:
            _require(not args.raosd and not args.root)
            ledger = open_ledger(args.attest_cli, args.attest_dir, args.session)
            records = [history(path, ledger) for path in args.session]
        _require(len({record['run'] for record in records}) == len(records))
        if args.html:
            from history_view import render
            output = render(records, args.fixtures).encode('utf-8')
        else:
            output = (json.dumps(records[0], sort_keys=True) + '\n').encode('utf-8')
        if verify_install:
            verify_install()
        sys.stdout.buffer.write(output)
    except Exception:
        sys.exit('History unavailable or inconsistent. Do not retry an action.')


if __name__ == '__main__':
    main()
