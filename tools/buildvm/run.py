"""Disposable offline Workbench experiment. Exit status is transport only."""
import argparse
from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import re
import selectors
import shutil
import socket
import stat
import subprocess as sp
import tempfile
import time

HERE = Path(__file__).resolve().parent
MAX_SOURCE = 4 << 20
MAX_ENTRIES = 512
HEADROOM = 256 << 20
TARGET = 'x86_64-unknown-linux-gnu'
PILOT = 'a98a487a9a4cf430d4a668fdbd2537c3292336072dfe3011a1d6ff26939266f9'
PINS = {'kernel': 'ed8f0dbdbefe3994093937f5ee934818ae902b88cb0b6bc423811c10d55b87b0',
        'base.cpio': 'b4126e19a809ca38f48cae8879e08c6accbf6627c3681975710f3308be82c14e'}


def snapshot(root):
    files = {}
    remaining = MAX_SOURCE
    entries = 0
    for folder, dirs, names, fd in os.fwalk(root, follow_symlinks=False):
        rel = Path(folder).relative_to(root)
        entries += len(dirs) + len(names)
        if entries > MAX_ENTRIES or len(rel.parts) > 12:
            raise ValueError('package too large')
        for name in dirs + names:
            if not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,119}', name) or name in ('target', '__pycache__'):
                raise ValueError('expected a clean package')
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if name in dirs and stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('not a plain file')
            with os.fdopen(os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), 'rb') as f:
                if not os.path.samestat(info, os.fstat(f.fileno())):
                    raise ValueError('package changed')
                data = f.read(remaining + 1)
            remaining -= len(data)
            if remaining < 0:
                raise ValueError('package too large')
            files[str(rel / name)] = data
    if not {'Cargo.toml', 'Cargo.lock', 'src/main.rs'} <= files.keys():
        raise ValueError('need Workbench package')
    digest = hashlib.sha256()
    for name, data in sorted(files.items(), key=lambda pair: Path(pair[0])):
        digest.update(name.encode() + b'\0' + hashlib.sha256(data).digest())
    return files, digest.hexdigest()


def sandbox_asset(assets):
    # Owner-provisioned pair, outside the candidate. Check the bytes we inject.
    data = (assets / 'raos-sandbox').read_bytes()
    if not data or (assets / 'raos-sandbox.sha256').read_bytes() != (
            hashlib.sha256(data).hexdigest() + '\n').encode():
        raise ValueError('unexpected sandbox helper')
    return data


def runtime_files(rust):
    for name in ('rustc', 'cargo', 'rustdoc'):
        yield ('rust/bin/' + name, rust / 'bin' / name, True)
    target = f'lib/rustlib/{TARGET}'
    for pattern in ('lib/libLLVM.so.*', 'lib/librustc_driver*.so', target + '/lib/*.*'):
        libraries = sorted(rust.glob(pattern))
        if not libraries:
            raise SystemExit('BuildVM preflight: Rust libraries')
        for lib in libraries:
            yield (Path('rust') / lib.relative_to(rust), lib, False)
    for name in ('rust-lld', 'gcc-ld/ld.lld'):
        linker = target + '/bin/' + name
        yield ('rust/' + linker, rust / linker, True)
    for name in ('libdl.so.2', 'librt.so.1', 'libpthread.so.0', 'libcap-ng.so.0', 'Scrt1.o', 'crti.o', 'crtn.o'):
        yield ('usr/lib64/' + name, Path('/usr/lib64') / name, False)
    yield ('usr/bin/drop', Path('/usr/bin/setpriv'), True)
    yield ('usr/bin/cc', HERE / 'cc', True)
    yield ('init', HERE / 'init', True)
    yield ('driver/exercise.py', HERE / 'exercise.py', False)


def scratch_budget(assets, rust):
    # The source isn't known at SEND. Budget the full accepted package, both
    # guard copies and the logical size of every runtime file (including links).
    runtime = list(runtime_files(rust))
    payload = MAX_SOURCE + 2 * (assets / 'raos-sandbox').stat().st_size
    payload += sum(source.stat().st_size for _, source, _ in runtime)
    # Count parent directories conservatively, plus scratch/overlay, guard,
    # pilot, source and the boot file. Allow 4 KiB per newc header and path.
    entries = MAX_ENTRIES + 9 + sum(len(Path(name).parts) for name, _, _ in runtime)
    archive = (assets / 'base.cpio').stat().st_size + payload + 4096 * entries
    return payload, archive, entries


def check_space(scratch, budget, *, overlay_present=False):
    payload, archive, entries = budget
    try:
        info = os.statvfs(scratch)
    except OSError:
        raise SystemExit('BuildVM preflight: scratch capacity unavailable') from None
    unit = info.f_frsize
    if unit <= 0:
        raise SystemExit('BuildVM preflight: scratch capacity unavailable')
    needed = archive + HEADROOM + unit
    if not overlay_present:
        needed += payload + entries * unit
    available = info.f_bavail * unit
    if available < needed:
        mib = 1 << 20
        raise SystemExit(f'BuildVM preflight: scratch space need {(needed + mib - 1) // mib} MiB '
                         f'have {available // mib} MiB')
    if info.f_files and info.f_favail < (1 if overlay_present else entries):
        raise SystemExit('BuildVM preflight: scratch inodes insufficient')


def prerequisites(assets, scratch):
    try:
        if not all((assets / name).is_file() for name in ('raos-sandbox', 'raos-sandbox.sha256')):
            raise ValueError
        sandbox_asset(assets)
    except (OSError, ValueError):
        raise SystemExit('BuildVM preflight: sandbox helper or checksum') from None
    qemu = shutil.which('qemu-system-x86_64')
    if not qemu or not Path(qemu).is_file():
        raise SystemExit('BuildVM preflight: QEMU')
    home = os.environ.get('RUSTUP_HOME')
    if not home or not Path(home).is_absolute():
        raise SystemExit('BuildVM preflight: Rust RUSTUP_HOME')
    rust = Path(home).resolve() / 'toolchains' / ('stable-' + TARGET)
    for name, source, _ in runtime_files(rust):
        if not source.is_file() or not source.stat().st_size or not os.access(source, os.R_OK):
            label = 'Rust toolchain' if str(name).startswith('rust/') else 'guest runtime'
            raise SystemExit('BuildVM preflight: ' + label)
    if not Path('/usr/bin/cpio').is_file() or not os.access('/usr/bin/cpio', os.X_OK):
        raise SystemExit('BuildVM preflight: cpio')
    if not os.access(scratch, os.W_OK | os.X_OK) or not scratch.is_dir():
        raise SystemExit('BuildVM preflight: scratch')
    check_space(scratch, scratch_budget(assets, rust))
    return rust, Path(qemu).resolve()


@contextmanager
def staging_slot(scratch):
    # One Linux abstract name per device, even across installations and scratch
    # directories. Never listen, send data or leave a lock file behind.
    try:
        device = scratch.stat().st_dev
        guard = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    except OSError:
        raise SystemExit('BuildVM preflight: scratch lock unavailable') from None
    with guard:
        try:
            guard.bind(f'\0raos-buildvm-stage-v1-{device}')
        except OSError as error:
            if error.errno == errno.EADDRINUSE:
                raise SystemExit('BuildVM preflight: scratch filesystem busy') from None
            raise SystemExit('BuildVM preflight: scratch lock unavailable') from None
        yield guard.fileno()


def image(tmp, assets, rust, files, pilot, guard):
    tree = tmp / 'overlay'
    tree.mkdir()

    def put(name, source, executable=False):
        path = tree / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(source, bytes):
            path.write_bytes(source)
        else:
            shutil.copyfile(source, path)
        path.chmod(0o755 if executable else 0o644)

    sandbox = sandbox_asset(assets)
    put('guard/launch', sandbox, True)
    put('guard/helper', sandbox, True)
    for name, data in files.items():
        put('source/' + name, data)
    for name, source, executable in runtime_files(rust):
        put(name, source, executable)
    if pilot:
        put('pilot', b'')
    check_space(tmp, scratch_budget(assets, rust), overlay_present=True)
    boot = tmp / 'boot.cpio'
    shutil.copyfile(assets / 'base.cpio', boot)
    names = []
    for p in sorted(tree.rglob('*')):
        if p.is_dir():
            p.chmod(0o755)
        names.append(str(p.relative_to(tree)))
    with boot.open('ab') as out:
        sp.run(['/usr/bin/cpio', '--quiet', '-o', '-H', 'newc', '--owner=0:0'], cwd=tree,
               input=('\n'.join(names) + '\n').encode(), stdout=out, check=True,
               pass_fds=(guard,))  # An orphaned archive writer must still exclude peers.
    return boot


def collect(vm, deadline):
    # Do not let a blocked consumer of our stdout stall the VM deadline.
    transcript = bytearray()
    with selectors.DefaultSelector() as sel:
        sel.register(vm.stdout, selectors.EVENT_READ)
        while (left := deadline - time.monotonic()) > 0 and sel.select(left):
            data = os.read(vm.stdout.fileno(), 4096)
            if not data:
                return vm.wait(timeout=max(0, deadline - time.monotonic())), transcript
            transcript.extend(data)
            if len(transcript) > 256 << 10:
                raise SystemExit('serial limit')
    raise SystemExit('VM timeout')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('assets', 'scratch'):
        parser.add_argument(key, type=Path)
    parser.add_argument('package', type=Path, nargs='?')
    parser.add_argument('--pilot', action='store_true')
    parser.add_argument('--check-only', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    if args.check_only == (args.package is not None) or args.check_only and args.pilot:
        parser.error('provide a package or --check-only')
    scratch = args.scratch.resolve(strict=True)
    if not os.getuid() or scratch.stat().st_uid != os.getuid() or scratch.stat().st_mode & 0o077:
        parser.error('need private scratch and non-root user')
    assets = args.assets.resolve(strict=True)
    with staging_slot(scratch) as guard:
        run_locked(args, parser, scratch, assets, guard)


def run_locked(args, parser, scratch, assets, guard):
    for name, pin in PINS.items():
        path = assets / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != pin:
            raise SystemExit('BuildVM preflight: ' + name)
    rust, qemu = prerequisites(assets, scratch)
    if args.check_only:
        print('BuildVM ready')
        return
    files, digest = snapshot(args.package)
    if args.pilot and digest != PILOT:
        parser.error('pilot requires clean 9607b89 Workbench')
    check_space(scratch, scratch_budget(assets, rust))
    with tempfile.TemporaryDirectory(dir=scratch) as name:
        tmp = Path(name)
        boot = image(tmp, assets, rust, files, args.pilot, guard)
        print('package sha256', digest, 'files', len(files), flush=True)
        print('UNTRUSTED guest output (not a verdict):', flush=True)
        start = time.monotonic()
        cmd = [qemu, '-accel', 'tcg', '-cpu', 'max', '-m', '3072', '-smp', '2',
               '-nodefaults', '-no-user-config', '-display', 'none', '-monitor', 'none',
               '-serial', 'stdio', '-nic', 'none', '-no-reboot', '-sandbox',
               'on,obsolete=deny,elevateprivileges=deny,spawn=deny,resourcecontrol=deny',
               '-kernel', assets / 'kernel', '-initrd', boot,
               '-append', 'console=ttyS0 quiet panic=1 rdinit=/init']
        with sp.Popen(cmd, cwd=tmp, env={'PATH': '/usr/bin:/bin', 'HOME': name, 'TMPDIR': name},
                      stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT) as vm:
            try:
                code, transcript = collect(vm, start + 900)
            finally:
                if vm.poll() is None:
                    vm.kill()
        elapsed = round(time.monotonic() - start, 2)
        text = transcript.decode('ascii', 'replace').replace('\r', '').replace('\t', ' ')
        print(re.sub('[^ -~\n]', '?', text))
        print('QEMU exit', code, 'elapsed seconds', elapsed)
        raise SystemExit(code)


if __name__ == '__main__':
    main()
