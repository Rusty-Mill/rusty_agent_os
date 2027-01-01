import http.client
import json
from pathlib import Path
import secrets
import tempfile
import threading
import unittest
from unittest.mock import Mock

import serve


class DashboardAPI(unittest.TestCase):
    def setUp(self):
        self.code = secrets.token_hex(32)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dashboard = Mock()
        self.dashboard.snapshot.return_value = {'enabled': True}
        self.dashboard.action.return_value = {'ok': True}
        self.server = serve.Console(Path(temp.name).resolve(), (secrets.token_hex(32)+'\n').encode(),
                                    self.code, dashboard=self.dashboard)
        worker = threading.Thread(target=self.server.serve_forever, args=(.01,))
        worker.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(self.server.shutdown)

    def send(self, suffix='', auth=True, origin=True, body=None, mime=None):
        conn = http.client.HTTPConnection(self.server.host, timeout=3)
        try:
            headers = {}
            if mime:
                headers['Content-Type'] = mime
            if auth:
                headers['Authorization'] = 'Bearer ' + self.code
            if origin:
                headers['Origin'] = 'http://' + self.server.host
            conn.request('POST' if suffix else 'GET', '/api/dashboard'+suffix, body, headers)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def test_dispatch_only_accepts_authenticated_bounded_json(self):
        send = lambda body, **kw: self.send('/dispatch', body=body, mime='application/json', **kw)[0]
        self.assertEqual(send(b'{}', auth=False), 401)
        self.assertEqual(send(b'{}', origin=False), 403)
        self.assertEqual(self.send('/dispatch', body=b'{}')[0], 400)
        for raw in (b'{}'*3000, b'{', b'[]', b'{"task":"a","task":"b"}', b'\xff'):
            self.assertEqual(send(raw), 400)
        self.dashboard.dispatch.assert_not_called()
        self.dashboard.dispatch.return_value = {'ok': True}
        self.assertEqual(send(b'{"task":"sample"}'), 200)
        self.dashboard.dispatch.assert_called_once_with({'task': 'sample'})

    def test_private_and_optional(self):
        self.assertEqual(self.send(auth=False)[0], 401)
        self.dashboard.snapshot.assert_not_called()
        self.assertEqual(json.loads(self.send()[1]), {'enabled': True})
        self.server.dashboard = None
        self.assertEqual(json.loads(self.send()[1]), {'enabled': False})
        self.assertEqual(self.send('/register/A')[0], 503)

    def test_exact_commands_only(self):
        wid = 'a'*32
        for path in ('/run/A/'+wid, '/register/A%20B', '/start/A', '/register/../', '/sync/xyz'):
            self.assertEqual(self.send(path)[0], 405)
        self.assertEqual(self.send('/register/A', origin=False)[0], 403)
        self.assertEqual(self.send('/register/A', auth=False)[0], 401)
        self.assertEqual(self.send('/register/A', body=b'no')[0], 400)
        self.dashboard.action.assert_not_called()
        for path in ('/register/A', '/grant/A/'+wid, '/run/A/'+wid+'/'+wid, '/revoke/A/'+wid, '/sync/'+wid):
            self.assertEqual(self.send(path)[0], 200)
            self.dashboard.action.assert_called_once_with(path[1:].split('/'))
            self.dashboard.action.reset_mock()

    def test_external_routes(self):
        for verb in ('external', 'forget'):
            prefix = '/' + verb + '/'
            for suffix in ('Claude/A', 'other/A', 'mcp/a%20b', 'codex/1', 'hermes/A/',
                           'mcp/A?x', 'mcp/' + 'A'*25):
                self.assertEqual(self.send(prefix + suffix)[0], 405)
            path = prefix + 'mcp/A'
            self.assertEqual(self.send(path, auth=False)[0], 401)
            self.assertEqual(self.send(path, origin=False)[0], 403)
            self.assertEqual(self.send(path, body=b'{}')[0], 400)
            self.dashboard.action.assert_not_called()
            for provider in ('claude', 'codex', 'hermes', 'mcp'):
                self.assertEqual(self.send(prefix + provider + '/Ada_1')[0], 200)
                self.dashboard.action.assert_called_once_with([verb, provider, 'Ada_1'])
                self.dashboard.action.reset_mock()

    def test_no_error_detail_or_replay(self):
        for fault, status in [(ValueError, 409), (RuntimeError, 503)]:
            self.dashboard.action.side_effect = fault('private')
            code, body = self.send('/register/A')
            self.assertEqual(code, status)
            self.assertNotIn(b'private', body)
            self.dashboard.action.assert_called_once()
            self.dashboard.action.reset_mock()
