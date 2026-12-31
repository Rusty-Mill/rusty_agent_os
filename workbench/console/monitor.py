"""Read-only run projection and private, single-request-at-a-time mux peer."""
from collections import deque
import os
import re
import select
import subprocess
from time import monotonic


class Unavailable(ValueError):
    pass


class Denied(ValueError):
    def __init__(self, status, code):
        self.status, self.code = status, code


MAX_PAGES = 64
RESULTS = {'accepted', 'running', 'stopping', 'exited', 'failed', 'cancelled', 'revoked',
           'expired', 'timed_out', 'succeeded', 'verified', 'not_verified', 'captured',
           'committed', 'rejected'}


def snapshot(wid, run, query, timeline, limit):
    deadline = monotonic() + 3
    lines = deque(maxlen=limit)
    linked = False
    after = 0
    for _ in range(MAX_PAGES):
        rows = query(f'events {wid} {after}', deadline)
        page = timeline(rows, wid, after)
        for event in page['events']:
            # A checkpoint, child publication or review alone never establishes ownership.
            if (event.get('run') == run and event['kind'] == 'decision'
                    and event['op'] == 'start' and event.get('target') == wid):
                linked = True
            if run in (event.get('run'), event.get('job_id'), event.get('review_run')):
                if event['result'] not in RESULTS:
                    raise Unavailable()
                lines.append(f"#{event['seq']} {event['kind']} {event['result']}")
        if len(page['events']) < 64:
            break
        after = int(page['next'])
    else:
        raise Unavailable()
    if not linked:
        raise Denied(409, 'denied')
    rows = query(f'status-run {run}', deadline)
    states = 'accepted|running|stopping|unknown|completed|failed|cancelled|timed_out|denied'
    match = re.fullmatch(rf'status {run} ({states})', rows[0]) if len(rows) == 1 else None
    if not match:
        raise Unavailable()
    return match[1], list(lines)


class Companion:
    def __init__(self, path):
        self.path = path
        self.child = None

    def close(self):
        if self.child:
            child, self.child = self.child, None
            child.kill()
            child.stdin.close()
            child.stdout.close()
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                raise Unavailable() from None

    def request(self, wid, run, client, action, query, timeline):
        action = action or 'attach'
        state, lines = 'unknown', []
        if action not in ('revoke', 'detach'):
            state, lines = snapshot(wid, run, query, timeline, 40 if action == 'history' else 12)
            if action == 'status':
                lines = [f'state: {state}']
        try:
            result = self.exchange(wid, run, client, action)
        except (OSError, Unavailable):
            # Never reuse a stream after an ambiguous reply or replay an action.
            self.close()
            raise
        if action == 'detach':
            return {'detached': True}
        return dict(result, state=state, lines=lines)

    def exchange(self, wid, run, client, action):
        if self.child and self.child.poll() is not None:
            self.close()
        if not self.child:
            if client:
                raise Denied(409, 'denied')
            self.child = subprocess.Popen([self.path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, env={}, cwd='/', bufsize=0)
            os.set_blocking(self.child.stdin.fileno(), False)
        tail = f' {client}' if client else ''
        frame = f'{action} {wid} {run}{tail}\n'.encode('ascii')
        reader = select.poll()
        reader.register(self.child.stdout, select.POLLIN)
        # A frame is shorter than PIPE_BUF. Fail closed on backpressure or stale data.
        if reader.poll(0) or self.child.stdin.write(frame) != len(frame):
            raise Unavailable()
        deadline = monotonic() + 1
        reply = b''
        while b'\n' not in reply:
            remaining = deadline - monotonic()
            if remaining <= 0 or not reader.poll(remaining * 1000):
                raise Unavailable()
            chunk = os.read(self.child.stdout.fileno(), 128)
            if not chunk or len(reply) + len(chunk) > 80:
                raise Unavailable()
            reply += chunk
        if reply == b'denied\n':
            raise Denied(409, 'denied')
        if action == 'detach' and reply == b'detached\n':
            return None
        match = re.fullmatch(rb'ok ([a-f0-9]{32}) ([a-f0-9]{32}) ([0-9]|[12][0-9]|30)\n', reply)
        if not match or action == 'detach' or (client and client != match[1].decode()):
            raise Unavailable()
        seconds = int(match[3])
        if action in ('attach', 'revoke') and seconds:
            raise Unavailable()
        if action in ('grant', 'status', 'history') and not seconds:
            raise Denied(409, 'denied')
        return dict(client=match[1].decode(), block=match[2].decode(), seconds=seconds,
                    leased=bool(seconds))