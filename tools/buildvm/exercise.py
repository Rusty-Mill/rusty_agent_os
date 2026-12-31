"""Guest-only driver, invoked after identity drop."""
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys

status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
for field in ('Uid', 'Gid', 'Groups', 'CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb', 'NoNewPrivs'):
    value = status[field].strip()
    print(field + ':', value)
    if field.startswith('Cap'):
        assert int(value, 16) == 0
assert os.getresuid() == os.getresgid() == (1000,) * 3 and not os.getgroups()
assert status['NoNewPrivs'].strip() == '1'
net = Path('/proc/net/dev').read_text().splitlines()[2:]
print('interfaces:', net)
assert [line.split(':')[0].strip() for line in net] == ['lo']
if len(sys.argv) == 1:
    shutil.copytree('/source', 'workbench')
    for phase in ('build', 'test'):
        sp.run(['/guard/launch', phase], check=True)
    sys.exit(0)
assert int(status['Seccomp']) == 2
try:
    os.listdir('/tmp/state')
except PermissionError:
    pass
else:
    raise RuntimeError('state visible inside sandbox')
flags = ['--locked', '--offline']
if sys.argv[1] == 'test':
    print('cargo test --locked --offline', file=sys.stderr)
    sp.run(['cargo', 'test', *flags, '--', '--test-threads=1'], check=True)
    sys.exit(0)
assert sys.argv[1] == 'build'
sp.run(['rustc', '-V'], check=True)
sp.run(['cargo', '-V'], check=True)
cli = Path(os.environ['CARGO_TARGET_DIR']) / 'debug/raosd'


def build():
    sp.run(['cargo', 'build', *flags], check=True)


def reject(*args):
    p = sp.run([cli, *args], capture_output=True, timeout=10)
    assert p.returncode > 0 and not p.stdout and b'usage:' in p.stderr, p


if Path('/pilot').exists():
    build()
    reject('--version')
    print('baseline rejected --version')
    main = Path('src/main.rs')
    anchor = '    let op = args.next().ok_or_else(usage)?;\n'
    source = main.read_text()
    assert source.count(anchor) == 1
    main.write_text(source.replace(anchor, anchor + '''    if op == "--version" && args.len() == 0 {
        println!("raosd {}", env!("CARGO_PKG_VERSION"));
        return Ok(());
    }
'''))
    build()
    output = sp.check_output([cli, '--version'], timeout=10)
    assert output == b'raosd 0.1.0-dev\n'
    reject('-V')
    reject('--version', os.environ['HOME'])
    print('proposal:', output.decode().strip())
    p = sp.run(['rustc', '-'], input=b'compile_error!("buildvm negative"); fn main() {}', capture_output=True)
    assert p.returncode == 1 and b'error: buildvm negative' in p.stderr
    print('negative compile rejected', p.stderr.splitlines()[0])
else:
    build()
