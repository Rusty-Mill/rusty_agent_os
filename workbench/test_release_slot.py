"""Exercise the stopped-copy selector with genuine private archive manifests."""
import fcntl
import hashlib
import os
import signal
import socket
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = Path(__file__).resolve().parent


class Selection(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.state = self.home / 'daemon'
        self.state.mkdir(mode=0o700)
        self.assets = self.home / 'assets'
        self.assets.mkdir(mode=0o700)
        (self.assets / 'raos-sandbox').write_bytes(b'fixture')
        self.first, self.second = [self.release(data) for data in (b'one', b'two')]
        self.marker = self.home / 'current'

    def release(self, data):
        slot = self.home / 'stage'
        entry = slot / 'app/tools/flow/start.py'
        for path in (slot, slot / 'app', slot / 'app/tools', entry.parent):
            path.mkdir(mode=0o700)
        entry.write_bytes(data)
        entry.chmod(0o600)
        archive = self.home / 'fixture.tar'
        with tarfile.open(archive, 'w') as tar:
            tar.add(slot / 'app/tools', arcname='tools')
        manifest = subprocess.check_output([sys.executable, '-ISB', HERE / 'installation.py',
                                            'create', archive, hashlib.sha256(b'fixture').hexdigest()])
        pin = hashlib.sha256(manifest).hexdigest()
        (slot / 'coding.json').write_bytes(manifest)
        slot.rename(self.home / pin)
        return pin

    def invoke(self, mode, *pins, refused=False):
        proc = subprocess.run([sys.executable, '-ISB', HERE / 'release_slot.py', mode,
                               self.home, self.assets, *pins], capture_output=True, timeout=10,
                              env={}, stdin=subprocess.DEVNULL)
        if refused:
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(proc.stdout)
        else:
            self.assertEqual(proc.returncode, 0, proc.stderr)
            return proc.stdout.decode().strip()

    def test_switch_is_conditional_and_inspection_is_read_only(self):
        self.assertEqual(self.invoke('init', self.first), self.first)
        self.invoke('init', self.second, refused=True)
        self.assertEqual(self.invoke('switch', self.first, self.second), self.second)
        self.invoke('switch', self.first, self.second, refused=True)
        before = self.marker.stat()
        self.assertEqual(self.invoke('inspect', self.first, self.second), self.second)
        self.assertEqual(self.marker.stat(), before)
        self.assertEqual(self.invoke('switch', self.second, self.first), self.first)

    def test_incomplete_target_or_invalid_marker_never_selects_a_fallback(self):
        self.invoke('init', self.first)
        (self.home / self.second / 'app/tools/flow/start.py').unlink()
        self.invoke('switch', self.first, self.second, refused=True)
        self.assertEqual(self.invoke('inspect', self.first), self.first)
        self.invoke('inspect', self.second, refused=True)
        self.marker.write_text(self.first[:32])
        self.invoke('inspect', self.first, self.second, refused=True)
        self.invoke('init', self.first, refused=True)
        self.assertEqual(self.marker.read_text(), self.first[:32])

    def test_startup_handoff_blocks_selection_before_daemon_locks_state(self):
        self.invoke('init', self.first)
        fd = os.open(self.home, os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.invoke('switch', self.first, self.second, refused=True)
            self.invoke('serve', self.first, refused=True)
        finally:
            os.close(fd)
        self.assertEqual(self.invoke('inspect', self.first, self.second), self.first)

    def test_copy_stopped_state_never_removes_socket(self):
        self.invoke('init', self.first)
        path = self.state / 'control.sock'
        record = self.state / 'record'
        record.write_bytes(b'original')
        target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        args = ('copy-state', self.first, '--destination', target)
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
            path.chmod(0o600)
            listener.listen()
            bound = path.lstat()
            self.invoke(*args, refused=True)
            self.assertTrue(os.path.samestat(bound, path.lstat()))
            self.assertFalse((target / 'daemon').exists())
        self.invoke('copy-state', self.second, '--destination', target, refused=True)
        self.assertEqual(self.invoke(*args), self.first)
        copied = target / 'daemon/record'
        self.assertEqual(copied.read_bytes(), record.read_bytes())
        self.assertFalse(copied.samefile(record))
        self.assertFalse((target / 'daemon/control.sock').exists())
        self.assertTrue(os.path.samestat(bound, path.lstat()))
        self.invoke(*args, refused=True)
        self.invoke('inspect', self.first, refused=True)

    def test_copy_state_rejects_unsafe_entries_and_partial_output(self):
        self.invoke('init', self.first)
        path = self.state / 'control.sock'
        with socket.socket(socket.AF_UNIX) as listener:
            listener.bind(str(path))
        path.chmod(0o600)
        target = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        args = ('copy-state', self.first, '--destination', target)
        bad = self.state / 'bad'
        bad.symlink_to(self.marker)
        self.invoke(*args, refused=True)
        bad.unlink()
        bad.hardlink_to(self.marker)
        self.invoke(*args, refused=True)
        bad.unlink()
        os.mkfifo(bad, 0o600)
        self.invoke(*args, refused=True)
        bad.unlink()
        self.assertFalse(list(target.iterdir()))
        (self.state / 'first').write_bytes(b'file')
        code = """
import os, runpy, shutil, signal, sys
sys.argv.pop(0)
copy = shutil.copyfile
def interrupt(*args, **kwargs):
    copy(*args, **kwargs)
    os.kill(os.getpid(), signal.SIGKILL)
shutil.copyfile = interrupt
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        proc = subprocess.run([sys.executable, '-ISB', '-c', code, HERE / 'release_slot.py',
                               args[0], self.home, self.assets, *args[1:]], capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, -signal.SIGKILL, proc.stderr)
        self.assertFalse(proc.stdout)
        self.assertTrue(path.is_socket())
        self.assertFalse((target / 'daemon').exists())
        self.assertFalse((target / 'current').exists())
        self.assertEqual(len(list(target.glob('.incomplete-*'))), 1)
        self.invoke(*args, refused=True)

    def test_live_lock_or_stale_socket_blocks_switch(self):
        self.invoke('init', self.first)
        fd = os.open(self.state, os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.invoke('switch', self.first, self.second, refused=True)
        finally:
            os.close(fd)
        socket = self.state / 'control.sock'
        socket.symlink_to(self.home / 'missing')
        self.invoke('switch', self.first, self.second, refused=True)
        self.assertTrue(socket.is_symlink())
        self.assertEqual(self.marker.read_text(), self.first + '\n')

    def test_process_loss_at_publication(self):
        self.invoke('init', self.first)
        for boundary, expected in [('before', self.first), ('after', self.second)]:
            with self.subTest(boundary=boundary):
                # Terminate a real child on either side of its actual rename.
                code = """
import os, runpy, signal, sys
boundary = sys.argv.pop(1)
sys.argv.pop(0)
replace = os.replace
def interrupt(source, target):
    if boundary == 'after':
        replace(source, target)
    os.kill(os.getpid(), signal.SIGKILL)
os.replace = interrupt
runpy.run_path(sys.argv[0], run_name='__main__')
"""
                proc = subprocess.run([sys.executable, '-ISB', '-c', code, boundary,
                                       HERE / 'release_slot.py', 'switch', self.home, self.assets,
                                       self.first, self.second], capture_output=True, timeout=10)
                self.assertEqual(proc.returncode, -signal.SIGKILL, proc.stderr)
                self.assertEqual(proc.stdout, b'')
                for _ in range(2):
                    self.assertEqual(self.invoke('inspect', self.first, self.second), expected)
        self.assertEqual(len(list(self.home.glob('.select-*'))), 1)

    def test_storage_faults_never_report_success(self):
        self.invoke('init', self.first)
        code = """
import errno, os, runpy, stat, sys, tempfile
fault = sys.argv.pop(1)
sys.argv.pop(0)
create, sync, replace = tempfile.NamedTemporaryFile, os.fsync, os.replace

def fail(number=errno.EIO):
    raise OSError(number, 'injected failure')

def open_file(*args, **kwargs):
    if fault == 'create':
        fail(errno.ENOSPC)
    stream = create(*args, **kwargs)
    write = stream.write
    if fault == 'short':
        stream.write = lambda data: write(data[:5])
    if fault == 'full':
        stream.write = lambda data: fail(errno.ENOSPC)
    return stream

def flush(fd):
    directory = stat.S_ISDIR(os.fstat(fd).st_mode)
    if fault == ('directory-sync' if directory else 'file-sync'):
        fail()
    if not directory and fault == 'damaged':
        os.ftruncate(fd, 3)
    sync(fd)

def rename(src, dst):
    if fault == 'rename':
        fail()
    replace(src, dst)
    if fault == 'lost-reply':
        fail()
    if fault == 'published-damage':
        os.truncate(dst, 4)

tempfile.NamedTemporaryFile = open_file
os.fsync = flush
os.replace = rename
runpy.run_path(sys.argv[0], run_name='__main__')
"""
        for fault in ('create', 'full', 'short', 'damaged', 'file-sync', 'rename',
                      'lost-reply', 'directory-sync', 'published-damage'):
            with self.subTest(fault=fault):
                self.marker.write_text(self.first + '\n')  # independent fault fixture
                proc = subprocess.run([sys.executable, '-ISB', '-c', code, fault,
                                       HERE / 'release_slot.py', 'switch', self.home, self.assets,
                                       self.first, self.second], capture_output=True, timeout=10)
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(proc.stdout, b'')
                if fault == 'published-damage':
                    self.invoke('inspect', self.first, self.second, refused=True)
                    self.assertEqual(self.marker.stat().st_size, 4)
                    continue
                expected = self.second if fault in ('lost-reply', 'directory-sync') else self.first
                self.assertEqual(self.invoke('inspect', self.first, self.second), expected)
                if expected == self.second:
                    self.invoke('switch', self.first, self.second, refused=True)

    def test_damaged_or_linked_marker_is_not_repaired(self):
        self.invoke('init', self.first)
        data = self.marker.read_bytes()
        for invalid in (b'', data[:-1], data + b'X', b'0' * 64 + b'\n', data[:-1] + b'!'):
            self.marker.write_bytes(invalid)
            self.invoke('inspect', self.first, self.second, refused=True)
            self.invoke('switch', self.first, self.second, refused=True)
            self.assertEqual(self.marker.read_bytes(), invalid)
        self.marker.write_bytes(data)
        copy = self.home / 'alias'
        copy.hardlink_to(self.marker)
        self.invoke('inspect', self.first, self.second, refused=True)
        self.marker.unlink()
        self.marker.symlink_to(copy)
        self.invoke('inspect', self.first, self.second, refused=True)
        self.assertTrue(self.marker.is_symlink())
        self.marker.unlink()
        os.mkfifo(self.marker, 0o600)
        self.invoke('inspect', self.first, self.second, refused=True)
