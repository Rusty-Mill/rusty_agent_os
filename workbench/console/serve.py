"""Single-owner loopback gateway to the Workbench Unix service."""
import argparse
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import sys
from threading import Timer
from time import monotonic

sys.path.insert(0, str(Path(__file__).resolve().parent))
import monitor
from monitor import Denied, Unavailable
import usage_receipt


LOOPBACK = '127.0.0.1'
ID = r'[a-f0-9]{32}'
LABEL = r'[a-zA-Z0-9_-]{1,32}'
AGENT = r'[A-Za-z][A-Za-z0-9_-]{0,23}'
PROVIDER = r'(?:claude|codex|hermes|mcp)'
DASHBOARD = re.compile(rf'/api/dashboard/(register/{AGENT}|(?:grant|revoke)/{AGENT}/{ID}|'
                       rf'(?:external|forget)/{PROVIDER}/{AGENT}|run/{AGENT}/{ID}/{ID}|sync/{ID})')
CURSOR = r'0|[1-9][0-9]{0,19}'
MAX_SEQ = (1 << 64) - 1
MAX_REPLY = 70 * 1024
ASSETS = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/console.css': ('console.css', 'text/css; charset=utf-8'),
    '/console.mjs': ('console.mjs', 'text/javascript; charset=utf-8'),
    '/monitor.mjs': ('monitor.mjs', 'text/javascript; charset=utf-8'),
    '/dashboard.mjs': ('dashboard.mjs', 'text/javascript; charset=utf-8'),
    '/model.mjs': ('model.mjs', 'text/javascript; charset=utf-8'),
}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
       "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
EVENT_FIELDS = set('''workspace seq time_ms request_id subject grant target op kind result
    revision source parent checkpoint input backup child run job_id review_run tool wall_ms start_request_id
    cause status output_revision verifier stream bytes truncated redacted'''.split())


def check_peer(conn, root, daemon):
    pid, uid, _ = struct.unpack('iII', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if pid <= 0 or uid != os.geteuid():
        raise Unavailable()
    process = Path('/proc') / str(pid)
    try:
        if not daemon.samefile(process / 'exe'):
            raise Unavailable()
        # The running daemon retains the private state directory lock.
        state = root.stat()
        with os.scandir(process / 'fd') as entries:
            for entry in entries:
                try:
                    if not os.path.samestat(state, entry.stat()):
                        continue
                    info = (process / 'fdinfo' / entry.name).read_bytes()
                    for line in info.splitlines():
                        fields = line.split()
                        if (len(fields) == 9 and fields[0] == b'lock:'
                                and fields[2:6] == [b'FLOCK', b'ADVISORY', b'WRITE', str(pid).encode()]
                                and fields[-2:] == [b'0', b'EOF']):
                            return
                except FileNotFoundError:
                    continue  # A transient descriptor closed during enumeration.
    except OSError:
        pass
    raise Unavailable()


def service(socket_path, key, command, *, deadline=None, daemon=None):
    if deadline is None:
        deadline = monotonic() + 6
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        budget = deadline - monotonic()
        if budget <= 0:
            raise Unavailable()
        conn.settimeout(budget)
        conn.connect(os.fspath(socket_path))
        check_peer(conn, socket_path.parent, daemon or Path(__file__).resolve().parents[1] / 'bin/raosd')
        conn.sendall(key + command.encode('ascii'))
        conn.shutdown(socket.SHUT_WR)
        raw = bytearray()
        while True:
            budget = deadline - monotonic()
            if budget <= 0:
                raise Unavailable()
            conn.settimeout(budget)
            chunk = conn.recv(min(8192, MAX_REPLY + 1 - len(raw)))
            if not chunk:
                break
            raw.extend(chunk)
            if len(raw) > MAX_REPLY:
                raise Unavailable()
    if raw == b'forbidden\n':
        raise Denied(403, 'forbidden')
    if raw == b'invalid_request\n':
        raise Denied(400, 'invalid_request')
    for conflict in ('stale_revision', 'busy', 'commit_unknown'):
        if raw == conflict.encode('ascii') + b'\n':
            raise Denied(503 if conflict == 'commit_unknown' else 409, conflict)
    if raw == b'unauthenticated\n':
        raise Denied(503, 'service_denied')
    if not raw.endswith(b'\n'):
        raise Unavailable()
    rows = raw[:-1].decode('ascii').split('\n')
    if rows.pop() != 'ok':
        raise Unavailable()
    return rows


def inventory(rows):
    result, seen = [], set()
    if len(rows) > 512:
        raise Unavailable()
    for row in rows:
        match = re.fullmatch(rf'workspace ({ID}) ({ID}) ({LABEL})', row)
        if not match or match[1] in seen:
            raise Unavailable()
        seen.add(match[1])
        result.append(dict(zip(('id', 'head', 'source'), match.groups())))
    return {'workspaces': result}


def added_comment(row):
    match = re.fullmatch(r'\+// Workbench: ([A-Z][A-Za-z]*( [A-Za-z]+)+\.)', row)
    if not match or len(match[1]) > 48:
        raise Unavailable()
    return row[1:]


def run_preview(rows, run):
    if len(rows) < 2 or rows[1] not in ('M note', 'M src/main.rs', 'M src/config.rs'):
        raise Unavailable()
    names = ('parent', 'checkpoint', 'child', 'output', 'target', 'source_head',
             'parent_head', 'child_head')
    match = re.fullmatch(f'preview {run}' + f' ({ID})' * len(names), rows[0])
    if not match:
        raise Unavailable()
    result = dict(zip(names, match.groups()), run=run, changes=rows[1:2])
    tail = rows[2:]
    if rows[1] == 'M src/config.rs':
        if len(tail) < 3 or tail[0] != 'M src/main.rs':
            raise Unavailable()
        result['changes'] = rows[1:3]
        result['pair'] = dict(config=added_comment(tail[1]), main=added_comment(tail[2]))
        tail = tail[3:]
    elif rows[1] == 'M src/main.rs' and tail and tail[0].startswith('+// Workbench: '):
        result['added'] = added_comment(tail[0])
        tail = tail[1:]
    elif rows[1] == 'M src/main.rs' and tail and tail[0] in ('version --version', 'version -V'):
        result['flag'] = tail[0].removeprefix('version ')
        tail = tail[1:]
    if tail == ['review rejected']:
        result['rejected'] = True
    elif tail:
        raise Unavailable()
    return result


def timeline(rows, wid, after):
    if not 1 <= len(rows) <= 65:
        raise Unavailable()
    next_row = rows[-1]
    events = []
    for seq, row in enumerate(rows[:-1], after + 1):
        if len(row) > 1024:
            raise Unavailable()
        fields = {}
        for item in row.split(' '):
            key, sep, value = item.partition('=')
            if (not sep or key in fields or not re.fullmatch(r'[a-z_]+', key)
                    or not re.fullmatch(r'[!-~]+', value)):
                raise Unavailable()
            fields[key] = value
        if (fields.get('workspace') != wid or fields.get('seq') != str(seq)
                or not {'time_ms', 'request_id', 'subject', 'grant', 'op', 'kind', 'result'} <= fields.keys()
                or fields['kind'] not in {'publication', 'decision', 'lifecycle', 'exit', 'output', 'verification', 'review'}
                or (fields['kind'] == 'decision' and fields['result'] != 'accepted')
                or any(key in fields and not re.fullmatch(ID, fields[key]) for key in ('run', 'review_run'))):
            raise Unavailable()
        events.append({key: value for key, value in fields.items() if key in EVENT_FIELDS})
    cursor = after + len(events)
    if cursor > MAX_SEQ or next_row != f'next {cursor}':
        raise Unavailable()
    return {'next': str(cursor), 'events': events}


class Console(HTTPServer):
    def __init__(self, root, owner_key, browser_code, *, receipts=None, mux=None, dashboard=None, daemon=None):
        self.daemon = daemon
        self.dashboard = dashboard
        if os.geteuid() == 0 or not root.is_absolute() or '..' in root.parts:
            raise ValueError('use a non-root service account and an absolute private directory')
        if (not re.fullmatch(rb'[a-fA-F0-9]{64}\n', owner_key)
                or not re.fullmatch('[a-f0-9]{64}', browser_code)):
            raise ValueError('invalid local authentication configuration')
        if receipts is not None:
            usage_receipt.private(receipts, root)
        if mux is not None and (not mux.is_absolute() or '..' in mux.parts):
            raise ValueError('use an absolute companion path')
        self.mux = monitor.Companion(mux) if mux else None
        self.receipts = receipts
        self.socket_path = root / 'control.sock'
        self.owner_key = owner_key
        self.authorization = ('Bearer ' + browser_code).encode('ascii')
        super().__init__((LOOPBACK, 0), Handler)
        self.host = f'{LOOPBACK}:{self.server_port}'

    def query(self, command, *, deadline=None):
        return service(self.socket_path, self.owner_key, command, deadline=deadline, daemon=self.daemon)

    def server_close(self):
        if self.mux:
            self.mux.close()
        super().server_close()

    def handle_error(self, request, client_address):
        # Never log a request or its headers.
        pass


class Handler(BaseHTTPRequestHandler):
    def handle(self):
        # HTTPServer has one active handler. Bound idle waits and total time,
        # including a connection that trickles request headers or stops reading.
        self.connection.settimeout(2)

        def expire():
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = Timer(9, expire)
        timer.start()
        try:
            super().handle()
        finally:
            timer.cancel()
            timer.join()

    def log_message(self, *_args):
        pass

    def reply(self, status, body, mime='application/json'):
        self.close_connection = True
        self.send_response_only(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Connection', 'close')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', CSP)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Frame-Options', 'DENY')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def send_error(self, code, *_args, **_kwargs):
        self.json_reply(code, {'error': 'method_not_allowed' if code == 405 else 'invalid_request'})

    def json_reply(self, code, value):
        self.reply(code, json.dumps(value, separators=(',', ':')).encode('ascii'))

    def unsupported(self):
        self.send_error(405)

    do_HEAD = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_TRACE = do_CONNECT = unsupported

    def authorized(self, *, require_origin=False):
        origin = [f'http://{self.server.host}']
        allowed = (origin,) if require_origin else ([], origin)
        if (self.headers.get_all('Origin', []) not in allowed
                or self.headers.get_all('Sec-Fetch-Site', []) not in ([], ['same-origin'])):
            self.json_reply(403, {'error': 'forbidden'})
            return False
        supplied = self.headers.get_all('Authorization', [])
        if len(supplied) != 1 or not compare_digest(supplied[0].encode('latin-1'), self.server.authorization):
            self.json_reply(401, {'error': 'unauthenticated'})
            return False
        return True

    def dispatch_body(self):
        sizes = self.headers.get_all('Content-Length', [])
        if (len(sizes) != 1 or not re.fullmatch('[1-9][0-9]{0,3}', sizes[0])
                or int(sizes[0]) > 4096 or 'Transfer-Encoding' in self.headers
                or 'Content-Encoding' in self.headers
                or self.headers.get_all('Content-Type', []) != ['application/json']):
            raise ValueError()
        def unique(pairs):
            if len(dict(pairs)) != len(pairs):
                raise ValueError()
            return dict(pairs)
        raw = self.rfile.read(int(sizes[0]))
        if len(raw) != int(sizes[0]):
            raise ValueError()
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique)
        if not isinstance(value, dict):
            raise ValueError()
        return value

    def do_POST(self):
        if self.headers.get_all('Host', []) != [self.server.host]:
            self.json_reply(403, {'error': 'forbidden'})
            return
        route = re.fullmatch(rf'/api/runs/({ID})/cancel', self.path)
        review = re.fullmatch(rf'/api/runs/({ID})/(accept|reject)/({ID})/({ID})', self.path)
        watch = re.fullmatch(rf'/api/monitor/({ID})/({ID})/(?:attach|({ID})/'
                             r'(poll|grant|revoke|detach|status|history))', self.path)
        dashboard = DASHBOARD.fullmatch(self.path)
        dispatch = self.path == '/api/dashboard/dispatch'
        if not (route or review or watch or dashboard or dispatch):
            self.send_error(405)
            return
        if not self.authorized(require_origin=True):
            return
        if dispatch:
            try:
                payload = self.dispatch_body()
            except (ValueError, OSError, RecursionError):
                self.json_reply(400, {'error': 'invalid_request'})
                return
        elif self.headers.get_all('Content-Length', []) not in ([], ['0']) or 'Transfer-Encoding' in self.headers:
            self.json_reply(400, {'error': 'invalid_request'})
            return
        try:
            if dashboard or dispatch:
                if self.server.dashboard is None:
                    raise Unavailable()
                try:
                    value = (self.server.dashboard.dispatch(payload) if dispatch else
                             self.server.dashboard.action(dashboard[1].split('/')))
                except ValueError:
                    raise Denied(409, 'denied') from None
                except Exception:
                    raise Unavailable() from None
            elif watch:
                if not self.server.mux:
                    raise Unavailable()

                def query(command, deadline):
                    return self.server.query(command, deadline=deadline)

                value = self.server.mux.request(*watch.groups(), query, timeline)
            elif review:
                run, decision, target, output = review.groups()
                rows = self.server.query(f'{decision} {run} {target} {output}')
                if decision == 'reject':
                    if rows != [f'review {run} rejected']:
                        raise Unavailable()
                    value = {'run': run, 'state': 'rejected'}
                else:
                    workspaces = inventory(rows)['workspaces']
                    if len(workspaces) != 1 or workspaces[0]['head'] == target:
                        raise Unavailable()
                    value = {'run': run, 'state': 'accepted', 'parent': workspaces[0]['id'],
                             'head': workspaces[0]['head']}
            else:
                run = route[1]
                rows = self.server.query(f'cancel {run}')
                states = 'stopping|completed|failed|cancelled|timed_out|denied'
                result = re.fullmatch(rf'status {run} ({states})', rows[0]) if len(rows) == 1 else None
                if not result:
                    raise Unavailable()
                value = {'run': run, 'state': result[1]}
        except Denied as error:
            self.json_reply(error.status, {'error': error.code})
        except (OSError, UnicodeError, Unavailable):
            self.json_reply(503, {'error': 'unavailable'})
        else:
            self.json_reply(200, value)

    def do_GET(self):
        if self.headers.get_all('Host', []) != [self.server.host]:
            self.json_reply(403, {'error': 'forbidden'})
            return
        if self.path in ASSETS:
            name, mime = ASSETS[self.path]
            try:
                content = Path(__file__).with_name(name).read_bytes()
            except OSError:
                self.json_reply(503, {'error': 'unavailable'})
            else:
                self.reply(200, content, mime)
            return
        page = re.fullmatch(rf'/api/events/({ID})/({CURSOR})', self.path)
        preview = re.fullmatch(rf'/api/runs/({ID})/preview', self.path)
        if self.path not in ('/api/workspaces', '/api/monitor', '/api/dashboard') and not page and not preview:
            self.json_reply(404, {'error': 'not_found'})
            return
        if not self.authorized():
            return
        try:
            if self.path == '/api/dashboard':
                try:
                    value = (self.server.dashboard.snapshot() if self.server.dashboard is not None
                             else {'enabled': False})
                except Exception:
                    raise Unavailable() from None
            elif self.path == '/api/monitor':
                value = {'enabled': self.server.mux is not None}
            elif page:
                wid, after = page[1], int(page[2])
                if after > MAX_SEQ:
                    raise Denied(400, 'invalid_request')
                rows = self.server.query(f'events {wid} {after}')
                value = timeline(rows, wid, after)
            elif preview:
                run = preview[1]
                rows = self.server.query(f'preview {run}')
                value = run_preview(rows, run)
                usage_receipt.attach(self.server.receipts, self.server.socket_path.parent, rows, value)
            else:
                value = inventory(self.server.query('list'))
        except Denied as error:
            self.json_reply(error.status, {'error': error.code})
        except (OSError, UnicodeError, Unavailable):
            self.json_reply(503, {'error': 'unavailable'})
        else:
            self.json_reply(200, value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('private_dir', type=Path)
    # Only a source checkout needs an external Cargo installation. Packages
    # always use the sibling bin/raosd, never an environment or PATH lookup.
    parser.set_defaults(daemon=None)
    if (Path(__file__).resolve().parents[1] / 'Cargo.toml').is_file():
        parser.add_argument('--daemon', type=Path, required=True,
                            help='absolute path to the trusted running raosd executable')
    parser.add_argument('--receipts', type=Path, help='private external usage or version verifier directory')
    parser.add_argument('--mux', type=Path, help='absolute path to the optional raos-mux companion')
    args = parser.parse_args()
    if args.daemon is not None and not (args.daemon.is_absolute() and args.daemon.is_file()
                                        and os.access(args.daemon, os.X_OK)):
        parser.error('--daemon must name an absolute executable file')
    key = sys.stdin.buffer.read(66)
    code = secrets.token_hex(32)
    try:
        with Console(args.private_dir, key, code, receipts=args.receipts, mux=args.mux,
                     daemon=args.daemon) as console:
            with open('/dev/tty', 'w', encoding='ascii') as tty:
                tty.write(f'Open http://{console.host}/\nBrowser code: {code}\n')
            console.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError):
        parser.exit(1, 'Console startup failed: need private stdin, a controlling terminal and a local bind.\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
