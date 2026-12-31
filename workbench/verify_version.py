"""Evidence only: check one proposed raosd version switch against trusted source."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verify_candidate import MAIN, USAGE, digest, directory, require, snapshot


FLAGS = ('--version', '-V')
ANCHOR = b'    let op = args.next().ok_or_else(usage)?;\n'


def trusted_package(baseline):
    # Even a mistaken baseline selection cannot introduce build inputs.
    package = {Path(name): (HERE / name).read_bytes() for name in ('Cargo.toml', 'Cargo.lock')}
    package[Path('src')] = None
    with directory(HERE / 'src') as fd:
        package.update(snapshot(fd, prefix=Path('src')))
    require(Path('build.rs') not in baseline and Path('.cargo') not in baseline)
    require(package == {path: data for path, data in baseline.items()
                        if path.parts[0] in ('Cargo.toml', 'Cargo.lock', 'src')})
    return package


def proposal(baseline, flag):
    main = baseline[MAIN]
    require(main.count(ANCHOR) == 1)
    addition = (
        b'    if op == "' + flag.encode('ascii') + b'" && args.len() == 0 {\n'
        b'        println!("raosd {}", env!("CARGO_PKG_VERSION"));\n'
        b'        return Ok(());\n'
        b'    }\n'
    )
    return baseline | {MAIN: main.replace(ANCHOR, ANCHOR + addition)}


def exercise(root, tree, flag, version, checks, before=None):
    stage = 'before_' if before is None else 'after_'
    root.mkdir(mode=0o700)
    src = root / 'source'
    src.mkdir()
    for path, data in tree.items():
        if data is None:
            (src / path).mkdir()
        else:
            (src / path).write_bytes(data)

    cargo = shutil.which('cargo')
    require(cargo and os.path.isabs(cargo))
    env = {'PATH': os.path.dirname(cargo) + ':/usr/bin:/bin', 'HOME': str(root),
           'TMPDIR': str(root), 'CARGO_HOME': str(root / 'cargo'),
           'CARGO_NET_OFFLINE': 'true', 'RUSTUP_AUTO_INSTALL': '0',
           'RUSTUP_HOME': os.environ.get('RUSTUP_HOME', str(Path.home() / '.rustup'))}
    target = root / 'target'
    build = subprocess.run([cargo, 'build', '--locked', '--offline', '--target-dir', target],
                           cwd=src, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=120)
    checks[stage + 'build'] = build.returncode
    require(build.returncode == 0)

    def probe(key, *args):
        proc = subprocess.run([target / 'debug/raosd', *args], cwd=root, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
        checks[stage + key] = proc.returncode
        return proc.returncode, proc.stdout, proc.stderr

    usage = probe('usage')
    selected = probe('selected', flag)
    other = probe('other', next(choice for choice in FLAGS if choice != flag))
    extra = probe('extra', flag, root)  # valid private directory, not a bad-path error
    expected = usage if before is None else (0, version, b'')
    checks[stage + 'matches'] = (
        usage[:2] == (1, b'') and usage[2].startswith(b'raosd: ' + USAGE)
        and (before is None or usage == before)
        and selected == expected and other == extra == usage
    )
    require(checks[stage + 'matches'])
    return usage


def verify(source, candidate, flag, report):
    require(flag in FLAGS)
    temp = Path(os.environ.get('TMPDIR', '/tmp')).resolve(strict=True)
    for tree in (source, candidate):
        require(not temp.is_relative_to(tree.resolve(strict=True)))
    with directory(source) as fd:
        baseline = snapshot(fd)
    package = trusted_package(baseline)
    variant = proposal(package, flag)
    changed = baseline | {MAIN: variant[MAIN]}
    with directory(candidate) as fd:
        require(snapshot(fd, changed) == changed)
    manifest = tomllib.loads(package[Path('Cargo.toml')].decode())
    version = b'raosd ' + manifest['package']['version'].encode('ascii') + b'\n'
    report.update(flag=flag, baseline_sha256=digest(baseline), candidate_sha256=digest(changed))
    with tempfile.TemporaryDirectory(dir=temp) as name:
        scratch = Path(name)
        for parent in scratch.parents:
            for path in ('.cargo/config', '.cargo/config.toml', 'Cargo.toml'):
                require(not os.path.lexists(parent / path))
        before = exercise(scratch / 'base', package, flag, version, report['checks'])
        exercise(scratch / 'variant', variant, flag, version, report['checks'], before)


if __name__ == '__main__':
    result = {'verified': False, 'checks': {}}
    try:
        require(len(sys.argv) == 4)
        verify(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], result)
        result['verified'] = True
    except (OSError, RuntimeError, ValueError, KeyError, TypeError, AttributeError,
            subprocess.TimeoutExpired):
        pass
    print(json.dumps(result))
    sys.exit(0 if result['verified'] else 1)
