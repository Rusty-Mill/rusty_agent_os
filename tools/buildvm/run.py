"""Disposable offline Workbench experiment. Exit status is transport only."""
import argparse
import hashlib
import os
from pathlib import Path
import re
import selectors
import shutil
import stat
import subprocess as sp
import tempfile
import time

HERE = Path(__file__).resolve().parent
TARGET = 'x86_64-unknown-linux-gnu'
PILOT = 'a98a487a9a4cf430d4a668fdbd2537c3292336072dfe3011a1d6ff26939266f9'
PINS = {'kernel': 'ed8f0dbdbefe3994093937f5ee934818ae902b88cb0b6bc423811c10d55b87b0',
        'base.cpio': 'b4126e19a809ca38f48cae8879e08c6accbf6627c3681975710f3308be82c14e'}


def snapshot(root):
    files = {}
    remaining = 4 << 20
    entries = 0
    for folder, dirs, names, fd in os.fwalk(root, follow_symlinks=False):
        rel = Path(folder).relative_to(root)
        entries += len(dirs) + len(names)
        if entries > 512 or len(rel.parts) > 12:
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


def image(tmp, assets, rust, files, pilot):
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
    for name in ('rustc', 'cargo', 'rustdoc'):
        put('rust/bin/' + name, rust / 'bin' / name, True)
    target = f'lib/rustlib/{TARGET}'
    for pattern in ('lib/libLLVM.so.*', 'lib/librustc_driver*.so', target + '/lib/*.*'):
        for lib in rust.glob(pattern):
            put(Path('rust') / lib.relative_to(rust), lib)
    for name in ('rust-lld', 'gcc-ld/ld.lld'):
        linker = target + '/bin/' + name
        put('rust/' + linker, rust / linker, True)
    for name in ('libdl.so.2', 'librt.so.1', 'libpthread.so.0', 'libcap-ng.so.0', 'Scrt1.o', 'crti.o', 'crtn.o'):
        put('usr/lib64/' + name, Path('/usr/lib64') / name)
    put('usr/bin/drop', '/usr/bin/setpriv', True)
    put('usr/bin/cc', HERE / 'cc', True)
    put('init', HERE / 'init', True)
    put('driver/exercise.py', HERE / 'exercise.py')
    if pilot:
        put('pilot', b'')
    boot = tmp / 'boot.cpio'
    shutil.copyfile(assets / 'base.cpio', boot)
    names = []
    for p in sorted(tree.rglob('*')):
        if p.is_dir():
            p.chmod(0o755)
        names.append(str(p.relative_to(tree)))
    with boot.open('ab') as out:
        sp.run(['/usr/bin/cpio', '--quiet', '-o', '-H', 'newc', '--owner=0:0'], cwd=tree,
               input=('\n'.join(names) + '\n').encode(), stdout=out, check=True)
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
    for key in ('assets', 'scratch', 'package'):
        parser.add_argument(key, type=Path)
    parser.add_argument('--pilot', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    scratch = args.scratch.resolve(strict=True)
    if not os.getuid() or scratch.stat().st_uid != os.getuid() or scratch.stat().st_mode & 0o077:
        parser.error('need private scratch and non-root user')
    assets = args.assets.resolve(strict=True)
    for name, pin in PINS.items():
        if hashlib.sha256((assets / name).read_bytes()).hexdigest() != pin:
            parser.error('unexpected ' + name)
    files, digest = snapshot(args.package)
    if args.pilot and digest != PILOT:
        parser.error('pilot requires clean 9607b89 Workbench')
    rust = Path(os.environ['RUSTUP_HOME']).resolve() / 'toolchains' / ('stable-' + TARGET)
    qemu = Path(shutil.which('qemu-system-x86_64')).resolve()
    with tempfile.TemporaryDirectory(dir=scratch) as name:
        tmp = Path(name)
        boot = image(tmp, assets, rust, files, args.pilot)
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
