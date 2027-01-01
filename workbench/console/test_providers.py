import json
from pathlib import Path
import tempfile
from threading import Event
import unittest
import dispatch_providers as providers


class Providers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.probe = self.root / 'probe'
        self.probe.write_text('''#!/usr/bin/python3 -I
import sys, pathlib
pathlib.Path(__file__).with_name('received').write_bytes(sys.stdin.buffer.read())
sys.exit(1)
''')
        self.probe.chmod(0o700)
        self.received = self.root / 'received'
        self.stop = Event()

    def invoke(self, answer):
        def decide(*args):
            self.assertEqual(args, ('codex', self.probe, 'one edit', self.stop))
            return answer
        handler = providers.adapter('codex', decide)
        return handler(self.probe, self.probe, self.probe, self.root, 'Visitor', 'a'*32, 'b'*32, 'one edit', self.stop)

    def test_decline_or_stop_never_starts_mcp(self):
        for value in (False, 'EDIT_NOTE', None):
            self.assertFalse(self.invoke(value))
        self.stop.set()
        self.assertFalse(self.invoke(True))
        self.assertFalse(self.received.exists())

    def test_approved_request_pins_all_arguments_and_does_not_retry(self):
        self.assertFalse(self.invoke(True))
        frames = list(map(json.loads, self.received.read_text().splitlines()))
        self.assertEqual([f['method'] for f in frames], ['initialize','notifications/initialized','tools/call'])
        self.assertEqual(frames[-1]['params'], dict(name='run', arguments=dict(workspace='a'*32,head='b'*32,wall_ms=5000)))

    def test_unknown_adapter_rejected(self):
        with self.assertRaises(ValueError):
            providers.adapter('mcp', lambda: True)
