"""Host-only process fixtures; never proof of a boot."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from tools import k0


class Gate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.image = self.root / 'fixture.iso'
        self.image.write_bytes(b'not a guest')
        self.out = self.root / 'report'
        self.fake = self.root / 'qemu-system-x86_64'

    def gate(self, fixture, code=1, timeout=1):
        self.fake.write_text(f'#!{sys.executable}\nimport sys, time\n' + fixture)
        self.fake.chmod(0o700)
        result = subprocess.run(
            [sys.executable, 'tools/k0.py', self.image, self.out, '--timeout', str(timeout)],
            env={**os.environ, 'PATH': str(self.root)}, capture_output=True, timeout=12)
        self.assertEqual(result.returncode, code, result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report['incomplete'])
        self.assertEqual(json.loads((self.out / 'results.json').read_text()), report)
        return report['cases']

    def test_quiet_partial_record(self):
        case = self.gate("""
print('K0 READY Worker', flush=True)
print(input() + ' Worker executions=0', flush=True)
print('K0 READY', end='', flush=True)
time.sleep(4)
""")[0]
        self.assertEqual(case['result'], 'partial K0 record')

    def test_quiet_expiry_drains_queued_duplicate(self):
        # Simulate a descheduled reader: the first read consumes just READY
        # and the second just STATUS, leaving a duplicate in the real pipe.
        import select
        from io import BytesIO
        fixture = """
import time
print('K0 READY Worker', flush=True)
print(input() + ' Worker executions=0')
print('K0 READY Worker', flush=True)
time.sleep(4)
"""
        poll = select.select

        def delayed_poll(read, write, errors, timeout):
            if 0 < timeout < 0.1:
                time.sleep(timeout)
                return [], [], []
            return poll(read, write, errors, timeout)

        with subprocess.Popen([sys.executable, '-c', fixture], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, bufsize=0) as proc:
            try:
                read = os.read
                size = len(b'K0 STATUS 0123456789abcdef Worker executions=0\n')
                with patch('select.select', delayed_poll), \
                        patch('os.read', lambda fd, n: read(fd, min(size, n))):
                    result = k0.exchange(proc, BytesIO(), dict(timeout=2, profile=None))
                self.assertEqual(result, 'unexpected message')
            finally:
                proc.kill()

    def test_split_panic_retains_diagnostics(self):
        case = self.gate("""
print('Pa', end='', flush=True)
time.sleep(0.02)
print('NiC', end='', flush=True)
time.sleep(0.02)
print(': stack trace', flush=True)
print('K0 AGENT START', flush=True)
time.sleep(4)
""")[0]
        self.assertEqual(case['result'], 'panic')
        self.assertIn(b'PaNiC: stack trace', (self.out / 'worker-1.serial').read_bytes())

    def test_broken_input_waits_for_emulator_error(self):
        cases = self.gate("""
import os
os.close(0)
print('K0 READY Worker', flush=True)
time.sleep(0.03)
print('closing', flush=True)
os.close(1)
time.sleep(0.2)
sys.exit(7)
""", code=2)
        self.assertEqual(cases[0]['result'], 'emulator error')
        self.assertEqual(cases[0]['exit'], 7)
        self.assertIn(b'closing', (self.out / 'worker-1.serial').read_bytes())

    def test_sigterm_reaps_child(self):
        self.fake.write_text(f'#!{sys.executable}\n' + """
import os, time, signal
signal.signal(signal.SIGTERM, signal.SIG_IGN)
with open(__file__ + '.pid', 'w') as f:
    print(os.getpid(), file=f)
time.sleep(8)
""")
        self.fake.chmod(0o700)
        pidfile = self.fake.with_suffix('.pid')
        with subprocess.Popen([sys.executable, 'tools/k0.py', self.image, self.out],
                              env={'PATH': str(self.root)}) as gate:
            limit = time.monotonic() + 4
            while not (pidfile.exists() and pidfile.read_text()) and time.monotonic() < limit:
                time.sleep(0.01)
            gate.terminate()
            status = gate.wait(timeout=3)
            pid = int(pidfile.read_text())
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                self.assertEqual(status, 143)
                return
            os.kill(pid, 9)
            self.fail('emulator still present after SIGTERM')

    def test_partial_report_survives_later_launch_failure(self):
        self.fake.write_text(f'#!{sys.executable}\nimport os\nos.unlink(__file__)\n')
        self.fake.chmod(0o700)
        result = subprocess.run([sys.executable, 'tools/k0.py', self.image, self.out],
                                env={'PATH': str(self.root)}, capture_output=True, timeout=6)
        self.assertEqual(result.returncode, 2)
        path = self.out / 'results.json'
        self.assertTrue(path.exists())
        report = json.loads(path.read_text())
        self.assertTrue(report['incomplete'])
        self.assertEqual([c['name'] for c in report['cases']], ['worker-1'])
        self.assertEqual(report['cases'][0]['result'], 'missing readiness')

    def test_wrong_and_stale_ids(self):
        cases = self.gate("""
from pathlib import Path
saved = Path(__file__).with_suffix('.request')
print('K0 READY Worker', flush=True)
request = input()
if saved.exists():
    reply = saved.read_text()
else:
    saved.write_text(request)
    reply = request[:-1] + ('0' if request[-1] != '0' else '1')
print(reply + ' Worker executions=0')
""")
        for case in cases[:2]:
            self.assertEqual(case['result'], 'expected ' + case['request'] + ' Worker executions=0')

    def test_exit_during_quiet(self):
        for status, reason in [(0, 'guest did not stay available'), (7, 'emulator error')]:
            with self.subTest(status=status):
                self.out = self.root / str(status)
                case = self.gate(f"""
print('K0 READY Worker', flush=True)
print(input() + ' Worker executions=0', flush=True)
time.sleep(0.02)
sys.exit({status})
""", code=2 if status else 1)[0]
                self.assertEqual(case['exit'], status)
                self.assertEqual(case['result'], reason)

    def test_invalid_error_requires_recovery(self):
        for reply, reason in [('', 'missing readiness'),
                              ('K0 READY Worker', 'expected K0 READY Recovery')]:
            with self.subTest(reply=reply):
                self.out = self.root / reason
                case = self.gate(f"print('K0 ERROR invalid-profile'); print('{reply}')")[2]
                self.assertEqual(case['result'], reason)

    def test_banner_is_not_worker(self):
        case = self.gate('print("kernel banner")')[0]
        self.assertEqual(case['result'], 'missing readiness')
        self.assertIsNone(case['profile'])
        self.assertEqual(case['image_id'], hashlib.sha256(self.image.read_bytes()).hexdigest())
        self.assertEqual((self.out / 'worker-1.serial').read_bytes(), b'kernel banner\n')

    def test_fresh_workers_and_recovery(self):
        cases = self.gate("""
sys.stdout.reconfigure(newline='\\r\\n')
args = sys.argv
assert '-nodefaults' in args and args[args.index('-nic')+1] == 'none'
assert 'readonly=on' in args[args.index('-drive')+1]
if '-fw_cfg' in args:
    assert args[args.index('-fw_cfg')+1] == 'name=opt/raos/profile,string=INVALID'
    print('K0 ERROR invalid-profile')
    mode = 'Recovery'
else:
    mode = 'Worker'
print('K0 READY ' + mode, flush=True)
request = input().split()
assert request[:2] == ['K0', 'STATUS']
print(f'K0 STATUS {request[2]} {mode} executions=0', flush=True)
time.sleep(4)
""", code=0)
        self.assertEqual([c['profile'] for c in cases], [None, None, 'INVALID'])
        self.assertEqual(len({c['request'] for c in cases}), 3)
        self.assertEqual([c['status'] for c in cases],
                         ['Worker executions=0'] * 2 + ['Recovery executions=0'])

    def test_fatal_events_even_after_valid_reply(self):
        for event, reason in [('thread panicked at boot', 'panic'),
                              ('K0 AGENT START', 'unexpected agent start')]:
            with self.subTest(event=event):
                self.out = self.root / reason
                case = self.gate(f"""
print('K0 READY Worker', flush=True)
print(input() + ' Worker executions=0', flush=True)
time.sleep(0.02)
print('{event}', flush=True)
time.sleep(4)
""")[0]
                self.assertEqual(case['result'], reason)

    def test_worker_red_gate_no_status(self):
        case = self.gate("print('K0 READY Worker', flush=True); input() ")[0]
        self.assertEqual(case['result'], 'missing status')

    def test_timeout_kills_even_with_partial_line(self):
        case = self.gate("print('K0 READY', end='', flush=True); time.sleep(8)",
                         timeout=1)[0]
        self.assertEqual(case['result'], 'timeout: missing readiness')
        self.assertEqual((self.out / 'worker-1.serial').read_bytes(), b'K0 READY')

    def test_invalid_cannot_fall_back_to_worker(self):
        case = self.gate("print('K0 READY Worker', flush=True); input()")[2]
        self.assertEqual(case['result'], 'expected K0 ERROR invalid-profile')

    def test_prerequisites_not_guest_failures(self):
        for arg, reason in [(self.image, 'qemu-system-x86_64'),
                            (self.root / 'missing.iso', 'missing.iso')]:
            result = subprocess.run([sys.executable, 'tools/k0.py', arg, self.out],
                                    env={'PATH': str(self.root)}, capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn(reason, result.stderr.decode())
            self.assertFalse(self.out.exists())

    def test_emulator_error_not_guest_failure(self):
        cases = self.gate("sys.exit('bad firmware')", code=2)
        self.assertEqual(cases[0]['result'], 'emulator error')
        self.assertEqual((self.out / 'worker-1.stderr').read_text(), 'bad firmware\n')

    def test_reject_unbounded_timeout(self):
        self.fake.write_text('#!/bin/sh\nexit 0\n')
        self.fake.chmod(0o700)
        for value in ('nan', 'inf', '0', '-1'):
            result = subprocess.run([sys.executable, 'tools/k0.py', self.image, self.out,
                                     '--timeout', value], env={'PATH': str(self.root)},
                                    capture_output=True, timeout=2)
            self.assertEqual(result.returncode, 2)
            self.assertFalse(self.out.exists())

    def test_oversized_serial(self):
        case = self.gate("print('x' * 100000)")[0]
        self.assertEqual(case['result'], 'serial limit exceeded')
        self.assertEqual((self.out / 'worker-1.serial').stat().st_size, 65536)

    def test_reused_report_not_overwritten(self):
        self.out.mkdir()
        result = subprocess.run([sys.executable, 'tools/k0.py', self.image, self.out],
                                capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn('File exists', result.stderr.decode())

    def test_nonzero_execution_count(self):
        case = self.gate("print('K0 READY Worker', flush=True); "
                         "print(input() + ' Worker executions=1')")[0]
        self.assertEqual(case['result'], 'unexpected agent start')
