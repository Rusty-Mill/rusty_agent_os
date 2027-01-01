"""Trusted external launcher for an owner-pinned Workbench coding installation."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys
import tarfile


ENTRY = 'tools/flow/start.py'
READERS = {'history': 'tools/flow/coding_history.py', 'recover': 'tools/flow/check_promotion.py'}
DIRECTORY = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY


def require(ok):
    if not ok:
        raise ValueError('installation mismatch')


def create(archive, sandbox):
    # Only read a trusted build output, never learn expectations from an install.
    require(re.fullmatch('[0-9a-f]{64}', sandbox))
    files = {}
    with tarfile.open(archive, 'r:') as tar:
        for item in tar:
            path = Path(item.name)
            require(not path.is_absolute() and '..' not in path.parts and path.parts
                    and str(path) == item.name and item.name not in files)
            require(item.mode == (0o700 if item.isdir() or path.parent == Path('bin') else 0o600))
            if item.isdir():
                files[item.name] = None
            else:
                require(item.isfile() and not item.issparse())
                with tar.extractfile(item) as stream:
                    files[item.name] = [item.size, hashlib.file_digest(stream, 'sha256').hexdigest()]
    require(files.get(ENTRY) and all(str(p) in files and files[str(p)] is None
                                    for name in files for p in Path(name).parents if p.parts))
    return dict(format='workbench-install-1', sandbox=sandbox, files=files)


@contextmanager
def checked_file(parent, name, size=None, prefix=''):
    before = os.stat(name, dir_fd=parent, follow_symlinks=False)
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(name, flags, dir_fd=parent), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(os.path.samestat(before, info) and info.st_nlink == 1)
        if size is not None:
            require(info.st_uid == os.geteuid() and info.st_size == size)
            require(stat.S_IMODE(info.st_mode) == (0o700 if prefix == 'bin/' else 0o600))
        yield stream


def digest(parent, name, size=None, prefix=''):
    with checked_file(parent, name, size, prefix) as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify(app, assets, manifest):
    require(app == app.resolve(strict=True))
    expected = manifest['files']
    seen = set()

    def visit(fd, prefix):
        info = os.fstat(fd)
        require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
        with os.scandir(fd) as entries:
            for entry in entries:
                name = prefix + entry.name
                require(name in expected and name not in seen)
                seen.add(name)
                if expected[name] is None:
                    child = os.open(entry.name, DIRECTORY, dir_fd=fd)
                    try:
                        visit(child, name + '/')
                    finally:
                        os.close(child)
                else:
                    size, pin = expected[name]
                    require(digest(fd, entry.name, size, prefix) == pin)

    root = os.open(app, DIRECTORY)
    try:
        visit(root, '')
    finally:
        os.close(root)
    require(seen == expected.keys())
    # Neither the daemon nor the evidence readers need guest assets.
    if assets is None:
        return
    require(assets == assets.resolve(strict=True))
    directory = os.open(assets, DIRECTORY)
    try:
        require(digest(directory, 'raos-sandbox') == manifest['sandbox'])
    finally:
        os.close(directory)


def serve(app, state, manifest):
    # Never read or forward the key in Python. Only the verified process image
    # consumes the inherited private pipe, with the same PID and ready protocol.
    require(os.execve in os.supports_fd and stat.S_ISFIFO(os.fstat(0).st_mode))
    require(state == state.resolve(strict=True) and state.is_dir())
    require(not state.is_relative_to(app) and not app.is_relative_to(state))
    info = state.stat()
    require(info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)
    size, expected = manifest['files']['bin/raosd']
    require(manifest['files'].get('bin/raos-edit'))
    directory = os.open(app / 'bin', DIRECTORY)
    try:
        with checked_file(directory, 'raosd', size, 'bin/') as binary:
            require(hashlib.file_digest(binary, 'sha256').hexdigest() == expected)
            os.umask(0o077)
            os.execve(binary.fileno(), [str(app / 'bin/raosd'), 'serve', str(state)], {})
    finally:
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest='mode', required=True)
    issue = commands.add_parser('create')
    issue.add_argument('archive', type=Path)
    issue.add_argument('sandbox_sha256')
    for mode in ('verify', 'start', 'serve', *READERS):
        command = commands.add_parser(mode, allow_abbrev=False)
        command.add_argument('app', type=Path)
        if mode == 'serve' or mode in READERS:
            command.set_defaults(assets=None)
        else:
            command.add_argument('assets', type=Path)
        command.add_argument('manifest', type=Path)
        command.add_argument('pin')
        if mode == 'serve':
            command.add_argument('state', type=Path)
        elif mode != 'verify':
            command.add_argument('options', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.mode == 'create':
        print(json.dumps(create(args.archive, args.sandbox_sha256), sort_keys=True, separators=(',', ':')))
        return
    require(os.geteuid() != 0 and sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode)
    require(not args.manifest.resolve().is_relative_to(args.app.resolve()))
    require(stat.S_ISREG(args.manifest.lstat().st_mode))
    with args.manifest.open('rb') as stream:
        data = stream.read(65537)
    require(len(data) <= 65536 and hashlib.sha256(data).hexdigest() == args.pin)
    manifest = json.loads(data)
    require(manifest['format'] == 'workbench-install-1' and manifest['files'].get(ENTRY))

    def recheck():
        try:
            verify(args.app, args.assets, manifest)
        except (OSError, ValueError):
            raise SystemExit('Installation verification failed; stop and inspect the trusted inputs.') from None

    recheck()
    if args.mode == 'serve':
        serve(args.app, args.state, manifest)
        return
    if args.mode == 'verify':
        print('Verified installation and sandbox:', len(manifest['files']), 'entries')
        return
    relative = READERS.get(args.mode, ENTRY)
    require(manifest['files'].get(relative))
    entry = args.app / relative
    sys.argv = [str(entry), *args.options]
    launch = runpy.run_path(str(entry))['main']
    if args.mode in READERS:
        launch(app=args.app, verify_install=recheck)
    else:
        launch(verify_install=recheck, installation=(args.app, args.assets))


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        sys.exit('Verification or workflow stopped. Inspect private state before retrying.')
