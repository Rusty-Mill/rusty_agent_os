"""Owner-only, single-review loopback console. No daemon credentials here."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
from threading import Lock


def _hex(value, size=64):
    return isinstance(value, str) and re.fullmatch("[a-f0-9]+", value) and len(value) == size


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError
    return obj


_IDS = ("run", "workspace", "target", "candidate")


def _view(data):
    if (set(data) != {*_IDS, "diff", "diagnostics", "files", "observed", "state"}
            or not all(_hex(data[k], 64 if k == "candidate" else 32) for k in _IDS)
            or type(data["observed"]) is not bool
            or data["state"] not in ("pending", "accepted", "rejected", "stale", "unknown")
            or not isinstance(data["diff"], str) or not data["diff"]
            or not isinstance(data["diagnostics"], str)
            or not isinstance(data["files"], list) or not data["files"]
            or not all(isinstance(path, str) and path for path in data["files"])):
        raise ValueError("invalid review")
    # Compare the full original before limiting the browser display.
    diagnostics = data["diagnostics"]
    if len(diagnostics) > 65536:
        diagnostics = diagnostics[:65536] + "\n[display truncated]"
    return dict(data, diagnostics=diagnostics)


class Review(ThreadingHTTPServer):
    # Browsers may pre-open idle sockets. Serialize authority, not socket reads.
    daemon_threads = False

    def __init__(self, flow, code):
        if not _hex(code):
            raise ValueError("invalid browser code")
        self.flow = flow
        self.code = code
        self.guard = Lock()
        self.token = None
        self.ticket = self.snapshot = None
        self.closed_review = False
        super().__init__(("127.0.0.1", 0), _Handler)
        self.host = "%s:%d" % self.server_address

    def serve_forever(self, poll_interval=0.05):
        super().serve_forever(poll_interval)

    def handle_error(self, request, client_address):
        # Never log request data or controller exceptions.
        pass

    def dispatch(self, path, body):
        with self.guard:
            if path == "/unlock" and set(body) == {"code"}:
                if _hex(body["code"]) and secrets.compare_digest(body["code"], self.code):
                    self.ticket = None
                    self.token = secrets.token_hex(32)
                    return 200, {"token": self.token}
            token = body.get("token")
            if not self.token or not _hex(token) or not secrets.compare_digest(token, self.token):
                return 403, {}
            if path == "/lock" and set(body) == {"token"}:
                self.token = None
                return 200, {}
            if path == "/preview" and set(body) == {"token"}:
                return self._preview()
            if path == "/decide" and set(body) == {*_IDS, "token", "ticket", "action"}:
                return self._decide(body)
            return 400, {}

    def _preview(self):
        previous, self.ticket = self.ticket, None
        data = self.flow.preview()
        review = _view(data)
        if data["state"] != "pending":
            self.closed_review = True
        else:
            snapshot = json.dumps(data, sort_keys=True)
            if self.closed_review or self.snapshot not in (None, snapshot):
                self.closed_review = True
                return 409, {}
            self.snapshot = snapshot
            self.ticket = previous or secrets.token_hex(32)
        return 200, {"review": review, "ticket": self.ticket}

    def _decide(self, body):
        action = body["action"]
        if (not self.ticket or self.closed_review or body["ticket"] != self.ticket
                or action not in ("accept", "reject")):
            return 409, {}
        reviewed = json.loads(self.snapshot)
        if (any(body[k] != reviewed[k] for k in _IDS)
                or (action == "accept" and not reviewed["observed"])):
            return 409, {}
        # Consume before calling the controller, even on an uncertain outcome.
        self.closed_review = True
        self.ticket = None
        if json.dumps(self.flow.preview(), sort_keys=True) != self.snapshot:
            return 409, {}
        result = self.flow.decide(action, body["run"], body["target"], body["candidate"])
        if result["state"] == "pending" or any(result[k] != reviewed[k] for k in _IDS):
            return 409, {}
        return 200, {"review": _view(result), "ticket": None}


class _Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def _send(self, status, data=b"", mime="application/json"):
        self.send_response_only(status)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'self'; "
                         "style-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def send_error(self, code, *args):
        self._send(code)

    def _local(self):
        origin = self.headers.get_all("Origin")
        return (self.headers.get_all("Host") == [self.server.host]
                and (origin == ["http://" + self.server.host]
                     or (self.command == "GET" and origin is None))
                and self.requestline.split()[1] == self.path)

    def do_POST(self):
        if not self._local():
            return self._send(403)
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get_all("Content-Type") != ["application/json"]
                or "Transfer-Encoding" in self.headers or "Content-Encoding" in self.headers
                or len(lengths) != 1 or not re.fullmatch(r"[1-9][0-9]{0,3}", lengths[0])
                or int(lengths[0]) > 1024):
            return self._send(400)
        raw = self.rfile.read(int(lengths[0]))
        try:
            body = json.loads(raw.decode("ascii"), object_pairs_hook=_unique)
            if not isinstance(body, dict) or len(raw) != int(lengths[0]):
                raise ValueError
        except (ValueError, RecursionError):
            return self._send(400)
        try:
            status, result = self.server.dispatch(self.path, body)
            data = json.dumps(result).encode()
        except Exception:
            return self._send(503)
        self._send(status, data)

    def do_GET(self):
        if not self._local():
            return self._send(403)
        assets = {"/": ("index.html", "text/html"),
                  "/review.css": ("review.css", "text/css"),
                  "/review.js": ("review.js", "text/javascript")}
        if self.path not in assets:
            return self._send(404)
        name, mime = assets[self.path]
        self._send(200, (Path(__file__).parent / "ui" / name).read_bytes(), mime)
