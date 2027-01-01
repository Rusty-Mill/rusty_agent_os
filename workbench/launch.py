#!/usr/bin/env -S python3 -IB
"""Foreground, single-owner Workbench session for the installed Linux package."""
import argparse
from contextlib import contextmanager, ExitStack
import fcntl
import os
from pathlib import Path
import secrets
import select
import signal
import stat
import subprocess
import sys
import tempfile


PREFIX = Path(__file__).resolve().parents[1]
BIN = PREFIX / 'bin'
DAEMON = BIN / 'raosd'


def private(path):
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError()
    return path


@contextmanager
def exclusive(state):
    # Match the daemon's trusted ancestry checks before creating anything.
    uid = os.getuid()
    if not uid or uid != os.geteuid() or not state.is_absolute() or '..' in state.parts:
        raise ValueError()
    for parent in reversed(state.parents):
        parent.mkdir(mode=0o700, exist_ok=True)
        info = parent.lstat()
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, uid)
                or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
            raise ValueError()
    fd = os.open(private(state), os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def seed(root, path, data):
    try:
        info = path.lstat()
    except FileNotFoundError:
        # Publish complete files only. Never truncate existing owner data.
        with tempfile.NamedTemporaryFile(dir=root, delete=False) as tmp:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.rename(tmp.name, path)
        return
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
        raise ValueError()


@contextmanager
def service(root, owner):
    def command(op, *args):
        return subprocess.check_output([DAEMON, op, root, *args], input=owner, timeout=10,
                                       stderr=subprocess.DEVNULL, start_new_session=True)

    # Only the launcher handles terminal signals. Let raosd drain and unlink its own socket.
    with subprocess.Popen([DAEMON, 'serve', root], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, start_new_session=True) as child:
        try:
            with child.stdin:
                child.stdin.write(owner)
            if not select.select([child.stdout], [], [], 10)[0] or os.read(child.stdout.fileno(), 6) != b'ready\n':
                raise RuntimeError()
            try:
                if command('status') != b'running\n':
                    raise RuntimeError()
                yield command, child
            finally:
                command('stop')
                if child.wait(10):
                    raise RuntimeError()
        finally:
            if child.poll() is None:
                child.kill()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', type=Path, default=Path.home() / '.local/state/raos')
    names = ('claude', 'codex', 'hermes')
    for name in names:
        parser.add_argument('--' + name, type=Path, help=f'enable {name} using a trusted absolute CLI path')
    args = parser.parse_args()
    state = args.state
    providers = {name: getattr(args, name) for name in names if getattr(args, name)}
    if not all(path.is_absolute() for path in providers.values()):
        parser.error('require absolute provider CLI paths')
    os.umask(0o077)
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT):
        signal.signal(sig, stop)

    sys.path.insert(0, str(PREFIX / 'console'))
    from serve import Console
    from control import Dashboard
    from ledger import Ledger

    with open('/dev/tty', 'w', encoding='ascii') as tty, exclusive(state):
        initialized = state / '.initialized'
        fresh = not os.path.lexists(initialized)
        if not fresh:
            private(initialized)
        root = private(state / 'service')
        dashboard = private(state / 'dashboard')
        ledger = Ledger(BIN / 'attest-cli', private(state / 'evidence'))
        seed(root, root / 'workbench.conf', b'request_timeout_ms=1000\n')
        if fresh:
            starter = private(private(root / 'approved') / 'starter')
            if any(item.name != 'note' for item in starter.iterdir()):
                raise ValueError()
            seed(root, starter / 'note', b'Welcome to Workbench.\n')
        owner = (secrets.token_hex(32) + '\n').encode('ascii')
        with service(root, owner) as (command, child), ExitStack() as cleanup:
            # A prior launch may have committed the import before it was interrupted.
            if fresh:
                if not command('list'):
                    command('create', 'starter')
                private(initialized)
            controller = Dashboard(DAEMON, root, owner, dashboard, ledger)
            if providers:
                from dispatch_providers import configured
                controller.enable_dispatch(configured(providers))
                cleanup.callback(controller.close)
            code = secrets.token_hex(32)
            with Console(root, owner, code, mux=BIN / 'raos-mux', dashboard=controller) as gateway:
                if not stopping:
                    tty.write(f'Open http://{gateway.host}/\nBrowser code: {code}\n')
                    tty.flush()
                gateway.timeout = 0.2
                while not stopping:
                    if child.poll() is not None:
                        raise RuntimeError()
                    gateway.handle_request()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        sys.exit('Workbench failed: check the terminal, private state directory and running sessions.')
