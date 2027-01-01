"""Trusted interactive controller for one disposable Workbench proposal."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import stat
import subprocess
import sys


def run(args, tty, flow, inbox, review):
    if args.coding is not None:
        from coding_cli import run_coding
        return run_coding(args, tty, flow, inbox, preflight=lambda: check_coding(args))
    try:
        print('Single-use MCP command (trusted launcher only):', shlex.join(inbox.command),
              file=tty, flush=True)
        patch = inbox.receive(timeout=args.ttl)
    finally:
        inbox.close()
    review_patch(args.session, tty, flow, review, patch)


def review_patch(session, tty, flow, review, patch, *, provider=None, preflight=None):
    if provider is None:
        flow.ingest(patch)
    else:
        flow.ingest(patch, provider=provider)
    path = session / 'proposal.bin'
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
        f.write(patch)
    print('Proposal saved for inspection:', json.dumps(str(path)),
          '\nSHA-256:', hashlib.sha256(patch).hexdigest(), file=tty)
    print('Review as data only. Trusted fixtures only. Type BUILD to run in the disposable VM:',
          file=tty, flush=True)
    if tty.readline(32) != 'BUILD\n':
        return
    if preflight is not None:
        preflight()
    flow.prepare(patch)
    code = secrets.token_hex(32)
    with review(flow, code) as web:
        print(f'Open http://{web.host}/ locally. Browser code: {code}',
              '\nCtrl-C closes the review; no automatic promotion.', file=tty, flush=True)
        web.serve_forever()


def open_ledger(binary, directory, reserved):
    info = directory.lstat()
    if (directory != directory.resolve(strict=True) or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError('Expected a private absolute Attest directory.')
    info = binary.lstat()
    if (binary != binary.resolve(strict=True) or not stat.S_ISREG(info.st_mode)
            or info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022
            or not os.access(binary, os.X_OK) or binary.is_relative_to(directory)):
        raise ValueError('Expected a trusted absolute Attest executable.')
    for path in reserved:
        path = path.resolve()
        if (directory.is_relative_to(path) or path.is_relative_to(directory)
                or binary.is_relative_to(path)):
            raise ValueError('Keep Attest separate from workflow paths.')
    from ledger import Ledger
    return Ledger(binary, directory)


class CodingRoute(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        if namespace.coding is not None:
            parser.error('Specify only one coding CLI.')
        namespace.coding = (option_string.removeprefix('--coding-'), values)


def check_coding(args):
    if args.verify_install is not None:
        args.verify_install()
    for label, path in (('Patchlab', args.patchlab), ('daemon', args.raosd)):
        if not path.is_file() or not os.access(path, os.X_OK):
            raise SystemExit('Coding preflight: missing or non-executable ' + label)
    runner = Path(__file__).resolve().parents[1] / 'buildvm/run.py'
    env = {key: os.environ[key] for key in ('PATH', 'RUSTUP_HOME') if key in os.environ}
    try:
        result = subprocess.run([sys.executable, '-ISB', runner, args.assets.resolve(),
                                 args.scratch.resolve(), '--check-only'], cwd=args.scratch,
                                stdin=subprocess.DEVNULL, env=env,
                                capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        raise SystemExit('BuildVM preflight: runner unavailable') from None
    if result.returncode or result.stdout != b'BuildVM ready\n':
        if re.fullmatch(rb'BuildVM preflight: [a-zA-Z0-9_. /-]{1,80}\n', result.stderr):
            raise SystemExit(result.stderr.decode('ascii').strip())
        raise SystemExit('BuildVM preflight: check runner, assets and private scratch')


def main(*, verify_install=None, installation=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ('raosd', 'root', 'baseline', 'patchlab', 'assets', 'scratch', 'session'):
        parser.add_argument('--' + name, required=True, type=Path)
    parser.add_argument('--workspace', required=True)
    parser.add_argument('--allow', required=True, action='append')
    parser.add_argument('--ttl', type=int, default=300)
    routes = parser.add_mutually_exclusive_group()
    for name in ('codex', 'hermes', 'claude'):
        routes.add_argument('--coding-' + name, dest='coding', metavar='CLI',
                            type=Path, action=CodingRoute,
                            help=f'trusted absolute {name} CLI; one Rust span instead of MCP')
    parser.add_argument('--python-mcp', action='store_true', help='explicit legacy patch adapter')
    parser.add_argument('--attest-cli', type=Path)
    parser.add_argument('--attest-dir', type=Path)
    args = parser.parse_args()
    args.verify_install = verify_install
    if installation is not None:
        app, assets = installation
        if (args.coding is None or args.assets != assets or args.raosd != app / 'bin/raosd'
                or args.patchlab != app / 'bin/patchlab'
                or args.attest_cli not in (None, app / 'bin/attest-cli')):
            parser.error('Verified coding requires the checked assets and installed tools.')
    if (args.attest_cli is None) != (args.attest_dir is None):
        parser.error('Supply --attest-cli and --attest-dir together.')
    if os.getuid() == 0 or not 1 <= args.ttl <= 3600 or sys.stdin.isatty():
        parser.error('Use an unprivileged account, TTL 1..3600 and owner key via private stdin.')
    if args.coding is not None:
        if not args.coding[1].is_absolute() or len(args.allow) != 1 or args.python_mcp:
            parser.error('Coding requires one --allow, an absolute CLI and no MCP options.')
    elif not args.python_mcp and not shutil.which('raos-patch-mcp'):
        parser.error('Build raos-patch-mcp and add its bin directory to the trusted PATH.')
    os.umask(0o077)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from controller import Flow
    from proposal import Inbox
    from review import Review
    root = args.session
    if not root.is_absolute() or '..' in root.parts or root.parent.resolve(strict=True) != root.parent:
        parser.error('Use a fresh absolute session path below a private, trusted directory.')
    parent = root.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        parser.error('Session parent must be private.')
    for other in (args.root, args.baseline, args.scratch, args.assets):
        if root.is_relative_to(other.resolve(strict=True)):
            parser.error('Session must be outside the service, baseline, scratch and assets.')
    if args.coding is not None:
        check_coding(args)
    ledger = None
    if args.attest_dir is not None:
        ledger = open_ledger(args.attest_cli, args.attest_dir,
                             (args.root, args.baseline, args.scratch, args.assets, root))
    owner = sys.stdin.buffer.readline(66)
    if not re.fullmatch(b'[0-9a-f]{64}\n', owner):
        parser.error('Expected one owner key on stdin.')
    with open('/dev/tty', 'r', encoding='utf-8') as reader, open('/dev/tty', 'w', encoding='utf-8') as writer:
        class Terminal:
            write = staticmethod(writer.write)
            flush = staticmethod(writer.flush)
            readline = staticmethod(reader.readline)
        root.mkdir(mode=0o700)
        for name in ('review', 'inbox'):
            (root / name).mkdir(mode=0o700)
        flow = Flow(raosd=args.raosd, root=args.root, owner=owner[:-1], workspace=args.workspace,
                    baseline=args.baseline, allow=args.allow, patchlab=args.patchlab,
                    assets=args.assets, scratch=args.scratch, session=root / 'review', ledger=ledger)
        inbox = Inbox(baseline=args.baseline, allow=args.allow, target=flow.target,
                      session=root / 'inbox', ttl=args.ttl,
                      python_mcp=args.python_mcp or args.coding is not None)
        run(args, Terminal(), flow, inbox, Review)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:
        sys.exit(f'Workflow stopped ({type(exc).__name__}). Inspect private state before retrying.')
