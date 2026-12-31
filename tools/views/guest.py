"""Trusted fixture processes only. This driver runs exclusively in the guest."""
import hashlib
import os
from pathlib import Path
import subprocess as sp
import sys


def require(value):
    if not value:
        raise RuntimeError('view check failed')


def reader(slot):
    uid = 1001 if slot == 'a' else 1002
    require(os.getresuid() == (uid,) * 3 and not os.getgroups())
    base = Path('/views') / slot
    other = 'b' if slot == 'a' else 'a'
    for path in ('/backing', '/views/' + other):
        try:
            os.listdir(path)
        except PermissionError:
            continue
        raise RuntimeError('private data visible')
    files = sorted((str(p.relative_to(base)), p) for p in base.rglob('*') if p.is_file())
    h = hashlib.sha256()
    for name, p in files:
        h.update(name.encode('ascii') + b'\0' + hashlib.sha256(p.read_bytes()).digest())
    first = files[0][1]
    for operation in (lambda: first.open('ab'), first.unlink, lambda: (base / 'new').touch()):
        try:
            operation()
        except OSError as exc:
            if exc.errno in (13, 30):
                continue
            raise
        raise RuntimeError('writable view')
    with first.open('rb') as held:
        print(h.hexdigest(), flush=True)
        if sys.stdin.readline() == 'CHECK\n':
            require(first.read_bytes() == held.read())
            try:
                os.listdir('/views/a')
            except PermissionError:
                pass
            else:
                require(not os.listdir('/views/a'))
            print('RETAINED', flush=True)
            sys.stdin.readline()


def start(*args, **kwargs):
    return sp.Popen(args, stdin=sp.PIPE, stdout=sp.PIPE, text=True, **kwargs)


def exercise():
    servers, clients = {}, {}
    try:
        for slot in 'ab':
            server = servers[slot] = start('/guard/raos-view', slot)
            require(server.stdout.readline() == 'READY\n')
        for slot, uid in zip('ab', (1001, 1002)):
            client = clients[slot] = start(sys.executable, '-IBu', __file__, slot,
                                            user=uid, group=uid, extra_groups=[])
            digest = client.stdout.readline().strip()
            require(len(digest) == 64)
            print('VIEW mounted', slot, digest)
        # Terminate the only holder of the open file before revoking its view.
        for slot in 'ab':
            client = clients[slot]
            client.kill()
            require(client.wait(timeout=5) == -9)
            server = servers[slot]
            out, _ = server.communicate('REVOKE\n' if slot == 'a' else '', timeout=10)
            cause = 'revoke' if slot == 'a' else 'owner_eof'
            require(server.returncode == 0 and out == f'UNMOUNTED {cause}\n')
            require(not os.listdir('/views/' + slot))
            require(f' /views/{slot} ' not in Path('/proc/self/mountinfo').read_text())
            if slot == 'a':
                print('VIEW revoked a')
                clients['b'].stdin.write('CHECK\n')
                clients['b'].stdin.flush()
                require(clients['b'].stdout.readline() == 'RETAINED\n')
                print('VIEW retained b')
            else:
                print('VIEW closed b')
    finally:
        for proc in [*clients.values(), *servers.values()]:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


if __name__ == '__main__':
    if len(sys.argv) == 2:
        reader(sys.argv[1])
    else:
        exercise()
