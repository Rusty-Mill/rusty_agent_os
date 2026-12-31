"""Offline integration checks. Run with a local Mill repository and warm Cargo cache."""
import argparse
import os
from pathlib import Path
import subprocess as sp
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent


def check(root, mill):
    archive = root / 'sources.tar'
    for path in (archive, root / 'again.tar'):
        sp.run(['bash', HERE / 'pack.sh', mill, path], cwd=root, check=True)
    assert archive.read_bytes() == (root / 'again.tar').read_bytes()
    with tarfile.open(archive) as tar:
        names = set(tar.getnames())
        assert {'mill/LICENSE-MIT', 'mill/LICENSE-APACHE',
                'mill/crates/platform/rustils/LICENSE',
                'mill/crates/libs/rusty_sandbox/src/lib.rs'} <= names
        crates = {name for name in names if name.startswith('vendor/') and name.count('/') == 1}
        assert crates
        for crate in crates:
            assert any(name.startswith(crate + '/LICENSE') for name in names), crate

    output = root / 'result'
    altered = root / 'altered.tar'
    altered.write_bytes(archive.read_bytes() + b'extra')
    rejected = sp.run(['bash', HERE / 'build.sh', altered, output], cwd=root,
                      stderr=sp.PIPE, text=True)
    assert rejected.returncode != 0 and 'checksum mismatch' in rejected.stderr, rejected.stderr
    assert not output.exists()

    sp.run(['bash', HERE / 'build.sh', archive, output], cwd=root, check=True,
           env=dict(os.environ, CARGO_HOME=str(root / 'empty-cache')))
    binary = output / 'bin/raos-sandbox'
    assert set(output.rglob('*')) == {output / 'bin', binary}
    assert os.access(binary, os.X_OK) and binary.read_bytes().startswith(b'\x7fELF')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mill', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        check(Path(tmp), args.mill.resolve())
