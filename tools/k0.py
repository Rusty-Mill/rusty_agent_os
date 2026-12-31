"""K0 host gate. Run from a disposable Linux test environment."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import signal
import subprocess
import time


SERIAL_LIMIT = 65536
cancelled = False


def cancel(signum, frame):
    # Never raise between spawning a child and installing its cleanup, or
    # interrupt kill/wait. Blocking observation checks this flag every 100 ms.
    global cancelled
    cancelled = True


def check_cancelled():
    if cancelled:
        raise SystemExit(128 + signal.SIGTERM)


def drain_fatal(stream, serial, deadline, verdict):
    # Capture trailing diagnostics only; no more protocol decisions.
    end = min(deadline, time.monotonic() + 0.1)
    while serial.tell() < SERIAL_LIMIT:
        wait = end - time.monotonic()
        if wait <= 0 or not select.select([stream], [], [], wait)[0]:
            break
        chunk = os.read(stream.fileno(), min(4096, SERIAL_LIMIT - serial.tell()))
        if not chunk:
            break
        serial.write(chunk)
    return verdict


def exchange(proc, serial, case):
    deadline = time.monotonic() + case['timeout']
    mode = 'Recovery' if case['profile'] else 'Worker'
    expected = [f'K0 READY {mode}']
    if mode == 'Recovery':
        expected.insert(0, 'K0 ERROR invalid-profile')
    failure = 'missing readiness'
    quiet_until = None
    broken_input = False
    pending = b''
    while True:
        check_cancelled()
        now = time.monotonic()
        remaining = deadline - now
        if remaining <= 0:
            return 'timeout: ' + failure
        # Even after a quiet timer wakeup, poll with zero timeout until empty.
        wait = min(deadline, quiet_until or deadline) - now
        if not select.select([proc.stdout], [], [], max(0, min(wait, 0.1)))[0]:
            if wait > 0:
                continue
            if proc.poll() is not None:
                case['exit'] = proc.returncode
                return 'emulator error' if proc.returncode else failure
            if pending.startswith(b'K0 ') or pending in (b'K', b'K0'):
                return 'partial K0 record'
            return 'pass' if time.monotonic() < deadline else 'timeout: ' + failure
        chunk = os.read(proc.stdout.fileno(), 4096)
        if not chunk:
            while proc.poll() is None:
                check_cancelled()
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return 'timeout: ' + failure
                try:
                    proc.wait(timeout=min(0.1, remaining))
                except subprocess.TimeoutExpired:
                    continue
            case['exit'] = proc.returncode
            return 'emulator error' if case['exit'] else failure
        room = SERIAL_LIMIT - serial.tell()
        serial.write(chunk[:room])
        if len(chunk) > room:
            return 'serial limit exceeded'
        pending += chunk
        if b'panic' in pending.lower():
            return drain_fatal(proc.stdout, serial, deadline, 'panic')
        if b'K0 AGENT START' in pending:
            return drain_fatal(proc.stdout, serial, deadline, 'unexpected agent start')
        while b'\n' in pending:
            raw, pending = pending.split(b'\n', 1)
            line = raw.removesuffix(b'\r').decode('ascii', 'replace')
            if broken_input or not line.startswith('K0 '):
                continue
            if re.search(r' executions=[1-9][0-9]*$', line):
                return drain_fatal(proc.stdout, serial, deadline, 'unexpected agent start')
            if not expected:
                return 'unexpected message'
            wanted = expected.pop(0)
            if line != wanted:
                return 'expected ' + wanted
            if expected:
                continue
            if 'request' in case:
                case['status'] = f'{mode} executions=0'
                failure = 'guest did not stay available'
                quiet_until = time.monotonic() + 0.1
                continue
            request = case['request'] = 'K0 STATUS ' + secrets.token_hex(8)
            failure = 'missing status'
            try:
                proc.stdin.write((request + '\n').encode())
            except BrokenPipeError:
                broken_input = True
                del case['request']
                continue
            expected.append(f'{request} {mode} executions=0')


def boot(args, name, profile, digest):
    check_cancelled()
    image = str(args.image.resolve()).replace(',', ',,')
    cmd = ['qemu-system-x86_64', '-machine', 'pc,accel=tcg', '-m', '128M',
           '-smp', '1', '-nodefaults', '-no-user-config', '-no-reboot',
           '-display', 'none', '-monitor', 'none', '-nic', 'none', '-serial', 'stdio',
           '-boot', 'order=d,strict=on', '-drive',
           f'file={image},format=raw,media=cdrom,if=ide,readonly=on']
    if profile:
        cmd += ['-fw_cfg', f'name=opt/raos/profile,string={profile}']
    case = dict(name=name, image_id=digest, profile=profile, timeout=args.timeout, argv=cmd)
    with (args.out / f'{name}.serial').open('wb') as serial, \
            (args.out / f'{name}.stderr').open('wb') as errors, \
            subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=errors, bufsize=0) as proc:
        try:
            case['result'] = exchange(proc, serial, case)
        finally:
            proc.kill()
    check_cancelled()
    return case


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('image', type=Path)
    parser.add_argument('out', type=Path)
    parser.add_argument('--timeout', type=float, default=15)
    args = parser.parse_args()
    if not 0 < args.timeout <= 300:
        parser.error('timeout must be in (0, 300] seconds')
    if args.out.exists():
        parser.error(f'File exists: {args.out}')
    if not args.image.is_file():
        parser.error(f'missing image: {args.image}')
    if not shutil.which('qemu-system-x86_64'):
        parser.error('qemu-system-x86_64 not on PATH')
    try:
        return run(args)
    except OSError as exc:
        parser.error(str(exc))


def run(args):
    with args.image.open('rb') as image:
        digest = hashlib.file_digest(image, 'sha256').hexdigest()
    args.out.mkdir()
    cases = []
    runs = [('worker-1', None), ('worker-2', None), ('invalid', 'INVALID')]
    temp = args.out / 'results.tmp'
    for name, profile in runs:
        cases.append(boot(args, name, profile, digest))
        report = json.dumps(dict(incomplete=len(cases) < len(runs), cases=cases), indent=2)
        temp.write_text(report + '\n')
        temp.replace(args.out / 'results.json')
    print(report)
    if any(case['result'] == 'emulator error' for case in cases):
        return 2
    return int(any(case['result'] != 'pass' for case in cases))


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, cancel)
    raise SystemExit(main())
