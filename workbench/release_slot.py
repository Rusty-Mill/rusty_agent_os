"""Select or start a pinned Workbench package in a private rehearsal directory."""
import argparse
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile


VERIFY = Path(__file__).resolve().with_name('installation.py')
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def require(ok):
    if not ok:
        raise ValueError('unsafe or inconsistent release slot')


def private(path):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700)


def absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def selected(marker, pins):
    info = marker.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == 65
            and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o600)
    with os.fdopen(os.open(marker, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())))
        data = stream.read(66)
    for pin in pins:
        if data == (pin + '\n').encode('ascii'):
            return pin
    raise ValueError('selection not independently authorized')


def verify(home, assets, pin):
    slot = home / pin
    private(slot)
    subprocess.run([sys.executable, '-ISB', VERIFY, 'verify', slot / 'app', assets,
                    slot / 'coding.json', pin], env={}, stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=30)


def publish(home, marker, pin):
    # The sole commit point is the rename. Never promote a leftover temporary
    # file on recovery, even if its contents happen to be a valid release pin.
    directory = os.open(home, DIRECTORY)
    try:
        data = (pin + '\n').encode('ascii')
        with tempfile.NamedTemporaryFile(dir=home, prefix='.select-', delete=False) as pending:
            require(pending.write(data) == len(data))
            pending.flush()
            os.fsync(pending.fileno())
        # Check the closed file before publication, not just the write count.
        selected(Path(pending.name), (pin,))
        os.replace(pending.name, marker)
        # A failure from rename onward is ambiguous. Never attempt to undo it.
        os.fsync(directory)
        selected(marker, (pin,))
    finally:
        os.close(directory)


@contextmanager
def exclusive(path):
    fd = os.open(path, DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield fd
    finally:
        os.close(fd)


def launch(home, state, pin, handoff):
    require(stat.S_ISFIFO(os.fstat(0).st_mode))
    release = home / pin
    # Keep only the selection lock across both execs. The daemon must acquire
    # the service lock itself, so the state descriptor remains close-on-exec.
    # The private input pipe is untouched until the verified daemon reads it.
    os.set_inheritable(handoff, True)
    os.execve(sys.executable, [sys.executable, '-ISB', str(VERIFY), 'serve',
                               str(release / 'app'), str(release / 'coding.json'), pin,
                               str(state)], {})


def stopped_socket(path):
    info = path.lstat()
    require(stat.S_ISSOCK(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o600
            and info.st_uid == os.geteuid() and info.st_nlink == 1)
    # Neither refusal nor the locks alone prove process death. The owner must
    # first confirm termination. Never unlink, rename, or send a request.
    with socket.socket(socket.AF_UNIX) as probe:
        probe.setblocking(False)
        require(probe.connect_ex(str(path)) == errno.ECONNREFUSED)
    require(os.path.samestat(info, path.lstat()))
    return info


def inventory(root, omitted=None):
    entries = {}

    def visit(path):
        info = path.lstat()
        require(info.st_uid == os.geteuid())
        digest = None
        if stat.S_ISDIR(info.st_mode):
            for child in path.iterdir():
                if child != omitted:
                    visit(child)
        else:
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1)
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').digest()
        entries[path.relative_to(root)] = info.st_mode, digest

    visit(root)
    return entries


def copy_state(home, state, destination):
    private(destination)
    require(destination != home and home not in destination.parents)
    control = state / 'control.sock'
    with exclusive(destination):
        require(not any(destination.iterdir()))
        bound = stopped_socket(control)
        before = inventory(state, control)
        pending = Path(tempfile.mkdtemp(prefix='.incomplete-', dir=destination))
        # Preserve incomplete copies for inspection. Never publish a partial
        # tree as daemon/ or create a current marker in the new trial.
        shutil.copytree(state, pending, dirs_exist_ok=True, symlinks=True,
                        ignore=lambda parent, names: ['control.sock'] if Path(parent) == state else [])
        require(before == inventory(pending) == inventory(state, control))
        require(os.path.samestat(bound, stopped_socket(control)))
        require(absent(destination / 'daemon'))
        pending.rename(destination / 'daemon')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('mode', choices=('init', 'inspect', 'switch', 'serve', 'copy-state'))
    parser.add_argument('--destination', type=Path)
    parser.add_argument('home', type=Path)
    parser.add_argument('assets', type=Path)
    parser.add_argument('pins', nargs='+', help='independently trusted manifest SHA-256 values')
    args = parser.parse_args()
    require(os.getuid() == os.geteuid() != 0 and sys.flags.isolated and sys.flags.no_site)
    require(all(re.fullmatch('[0-9a-f]{64}', pin) for pin in args.pins))
    require(len(set(args.pins)) == len(args.pins))
    require((args.mode == 'copy-state') == (args.destination is not None))
    home = args.home
    state = home / 'daemon'
    private(home)
    private(state)
    os.umask(0o077)
    # Take both locks in a fixed order before reading the current selection.
    with exclusive(home) as handoff, exclusive(state):
        if args.mode != 'copy-state':
            require(absent(state / 'control.sock'))
        marker = home / 'current'
        if args.mode == 'init':
            require(len(args.pins) == 1 and absent(marker))
            pin = args.pins[0]
        else:
            pin = selected(marker, args.pins)
            if args.mode == 'switch':
                require(len(args.pins) == 2 and pin == args.pins[0])
                verify(home, args.assets, pin)
                pin = args.pins[1]
        verify(home, args.assets, pin)
        if args.mode == 'serve':
            require(len(args.pins) == 1)
            launch(home, state, pin, handoff)
        elif args.mode == 'copy-state':
            require(len(args.pins) == 1)
            copy_state(home, state, args.destination)
        elif args.mode != 'inspect':
            publish(home, marker, pin)
        print(pin)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt):
        sys.exit('Selection not confirmed. Inspect the stopped copy; do not replay the switch.')
