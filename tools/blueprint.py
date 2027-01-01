"""Rebuild fixed native AGT1 components from trusted local source, offline."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from runtime_elf import validate

ROOT = Path(__file__).resolve().parents[1]
ROLES = {'storage':'workspace', 'queue':'dispatch', 'sum':'sum', 'primes':'primes'}
PROFILE = {'kernel':'m1-agents@1', **{k:v+'@1' for k,v in ROLES.items()}}


def unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise SystemExit('duplicate key')
        obj[key] = value
    return obj


def bounded(path, limit):
    if path.is_symlink() or not path.is_file():
        raise SystemExit('expected regular file')
    with path.open('rb') as stream:
        data = stream.read(limit+1)
    if not data or len(data)>limit:
        raise SystemExit('invalid file length')
    return data


def compose(paths):
    merged = {}
    for path in paths:
        try:
            doc = json.loads(bounded(path,4096).decode('utf-8'),object_pairs_hook=unique)
        except (ValueError,RecursionError):
            raise SystemExit('invalid blueprint')
        if (not isinstance(doc,dict) or set(doc)!={'schema','components'} or
                doc['schema']!='native/v1' or not isinstance(doc['components'],dict)
                or not doc['components']):
            raise SystemExit('invalid blueprint')
        for role, version in doc['components'].items():
            if role not in PROFILE or not isinstance(version,str):
                raise SystemExit('unknown component')
            if role in merged and merged[role]!=version:
                raise SystemExit('component conflict')
            merged[role] = version
    if set(merged)!=set(PROFILE):
        raise SystemExit('incomplete blueprint')
    if merged!=PROFILE:
        raise SystemExit('unsupported version')
    return merged


def build_module(folder, role):
    output = folder/(role+'.elf')
    subprocess.run(['sh','tools/build-app.sh',output,role],cwd=ROOT,check=True)
    data = bounded(output,12288)
    validate(data)
    return data


def verify(role, path):
    data = bounded(path,12288)
    validate(data)
    with tempfile.TemporaryDirectory() as tmp:
        if build_module(Path(tmp),role)!=data:
            raise SystemExit('module mismatch')
    return {'role':role,'sha256':hashlib.sha256(data).hexdigest()}


def build(args):
    components = compose(args.fragments)
    target = args.destination.absolute()
    if os.path.lexists(target):
        raise SystemExit('destination exists')
    # Use only fixed local build variants. Never execute fragment values.
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        folder = Path(tmp)/'bundle'
        folder.mkdir()
        for role in ROLES.values():
            build_module(folder,role)
        subprocess.run(['sh','tools/build-kernel.sh',folder/'agents.iso','m1-agents'],
                       cwd=ROOT,check=True,env=dict(os.environ,RAOS_FIXED_ISO='1',TZ='UTC'))
        subprocess.run([sys.executable,'-B','tools/install-runtime.py','--agents',
                        '--bundle',folder,'--allow',args.allow,folder/'agents.raw'],cwd=ROOT,check=True)
        hashes = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
        report = dict(schema='native/v1',components=components,allow=args.allow,sha256=hashes)
        (folder/'manifest.json').write_text(json.dumps(report,sort_keys=True)+'\n')
        if os.path.lexists(target):
            raise SystemExit('destination exists')
        folder.rename(target)
    return report


if __name__=='__main__':
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action',required=True)
    create = commands.add_parser('build')
    create.add_argument('destination',type=Path)
    create.add_argument('fragments',nargs='+',type=Path)
    create.add_argument('--allow',choices=('none','sum','primes','both'),default='none')
    module = commands.add_parser('verify')
    module.add_argument('role',choices=tuple(ROLES.values()))
    module.add_argument('path',type=Path)
    args = parser.parse_args()
    print(json.dumps(build(args) if args.action=='build' else verify(args.role,args.path),sort_keys=True))
