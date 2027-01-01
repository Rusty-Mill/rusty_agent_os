"""Opt-in integration test: only use the pinned, clean Workbench fixture."""
import os
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
import hashlib
import tempfile
sys.path.insert(0, str(Path(__file__).resolve().parent))
import run


class SandboxAsset(unittest.TestCase):
    def test_missing_or_changed_helper_refused(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with self.assertRaises(FileNotFoundError):
                run.sandbox_asset(root)
            binary = root / 'raos-sandbox'
            binary.write_bytes(b'fixture')
            pin = root / 'raos-sandbox.sha256'
            pin.write_text(hashlib.sha256(b'fixture').hexdigest() + '\n')
            self.assertEqual(run.sandbox_asset(root), b'fixture')
            binary.write_bytes(b'changed')
            with self.assertRaises(ValueError):
                run.sandbox_asset(root)


class Preflight(unittest.TestCase):
    def test_competing_runner_rejected_before_capacity_check(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            other = home / 'other'
            other.mkdir(mode=0o700)
            args = ['run.py', str(home), str(home), '--check-only']
            self.addCleanup(os.umask, os.umask(0o077))
            with patch.object(sys, 'argv', args), patch.object(run, 'PINS', {}), \
                    patch.object(run, 'prerequisites', return_value=(home, home)) as check:
                def competing(*unused):
                    args[2] = str(other)
                    check.side_effect = None
                    with self.assertRaisesRegex(SystemExit, 'scratch filesystem busy'):
                        run.main()
                    return home, home

                check.side_effect = competing
                run.main()
                check.assert_called_once()
                run.main()
                self.assertEqual(check.call_count, 2)
                self.assertEqual(list(other.iterdir()), [])

    def test_slot_survives_writer_and_releases_after_process_death(self):
        runner = Path(run.__file__).resolve()
        with tempfile.TemporaryDirectory() as d:
            scratch = Path(d)
            other = scratch / 'other'
            other.mkdir(mode=0o700)
            with run.staging_slot(scratch) as fd:
                writer = subprocess.Popen([sys.executable, '-ISB', '-c',
                                           'import sys; sys.stdin.buffer.read()'],
                                          stdin=subprocess.PIPE, pass_fds=(fd,))
            try:
                with self.assertRaisesRegex(SystemExit, 'scratch filesystem busy'):
                    with run.staging_slot(other):
                        self.fail('archive writer lost exclusion')
                for tail in ('--check-only', str(other)):
                    result = subprocess.run([sys.executable, '-ISB', runner, scratch, other, tail],
                                            capture_output=True, timeout=10)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(result.stdout, b'')
                    self.assertEqual(result.stderr, b'BuildVM preflight: scratch filesystem busy\n')
            finally:
                writer.kill()
                writer.wait(timeout=5)
                writer.stdin.close()
            with run.staging_slot(other):
                self.assertEqual(list(other.iterdir()), [])

    def test_space_checked_before_dispatch_and_again_before_staging(self):
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            scratch = home / 'scratch'
            scratch.mkdir(mode=0o700)
            (home / 'base.cpio').write_bytes(b'base')
            (home / 'raos-sandbox').write_bytes(b'guard')
            (home / 'raos-sandbox.sha256').write_text(hashlib.sha256(b'guard').hexdigest() + '\n')
            runtime = home / 'rustc'
            # Sparse file: both copies need the logical length, not allocated blocks.
            with runtime.open('wb') as f:
                f.truncate(100 << 20)
            args = ['run.py', str(home), str(scratch), '--check-only']
            def space(mib):
                return SimpleNamespace(f_bavail=mib * 256, f_bfree=1 << 30, f_frsize=4096,
                                       f_files=10000, f_favail=5000)
            self.addCleanup(os.umask, os.umask(0o077))
            with patch.object(run, 'PINS', {}), patch.object(sys, 'argv', args), \
                    patch.object(run, 'runtime_files', return_value=[('rust/bin/rustc', runtime, True)]), \
                    patch.object(run.shutil, 'which', return_value=str(runtime)), \
                    patch.dict(os.environ, {'RUSTUP_HOME': d}), patch.object(run, 'image') as image, \
                    patch.object(run.sp, 'Popen') as boot, patch.object(os, 'statvfs') as capacity:
                capacity.return_value = space(400)
                with self.assertRaisesRegex(SystemExit, 'scratch space'):
                    run.main()
                capacity.assert_called_with(scratch)
                capacity.return_value = space(600)
                capacity.return_value.f_favail = 8
                with self.assertRaisesRegex(SystemExit, 'inodes'):
                    run.main()
                capacity.side_effect = OSError('private detail')
                with self.assertRaisesRegex(SystemExit, 'scratch capacity'):
                    run.main()
                capacity.side_effect = [space(600), space(400)]
                args[-1] = str(home)
                with patch.object(run, 'snapshot', return_value=({}, 'digest')) as snapshot:
                    with self.assertRaisesRegex(SystemExit, 'scratch space'):
                        run.main()
                    snapshot.assert_called_once()
                image.assert_not_called()
                boot.assert_not_called()
                self.assertEqual(list(scratch.iterdir()), [])

    def test_overlay_present_only_charges_for_remaining_archive(self):
        from types import SimpleNamespace
        budget = (128 << 20, 160 << 20, 640)
        info = SimpleNamespace(f_frsize=4096, f_bavail=0, f_files=1000, f_favail=1)
        info.f_bavail = (budget[1] + run.HEADROOM) // info.f_frsize + 1
        with patch.object(os, 'statvfs', return_value=info):
            run.check_space(Path('.'), budget, overlay_present=True)
            info.f_bavail -= 1
            with self.assertRaisesRegex(SystemExit, 'scratch space'):
                run.check_space(Path('.'), budget, overlay_present=True)

    def test_check_only_rejects_bad_inputs_without_boot(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            scratch = home / 'scratch'
            scratch.mkdir(mode=0o700)
            binary = home / 'raos-sandbox'
            binary.write_bytes(b'altered')
            pin = home / 'raos-sandbox.sha256'
            pin.write_text(hashlib.sha256(b'original').hexdigest() + '\n')
            cmd = ['run.py', str(home), str(scratch), '--check-only']
            with patch.object(sys, 'argv', cmd), patch.object(run, 'PINS', {}), \
                    patch.dict(os.environ, {'PATH': d, 'RUSTUP_HOME': d}), \
                    patch.object(run.sp, 'Popen') as boot:
                previous = os.umask(0o077)
                self.addCleanup(os.umask, previous)
                with self.assertRaisesRegex(SystemExit, 'sandbox'):
                    run.main()
                binary.write_bytes(b'original')
                with self.assertRaisesRegex(SystemExit, 'QEMU'):
                    run.main()
                (home / 'qemu-system-x86_64').write_text('not launched')
                (home / 'qemu-system-x86_64').chmod(0o700)
                with self.assertRaisesRegex(SystemExit, 'Rust'):
                    run.main()
                boot.assert_not_called()
                self.assertEqual(list(scratch.iterdir()), [])


class Pilot(unittest.TestCase):
    @unittest.skipUnless(os.getenv('BUILDVM_ASSETS'), 'requires private VM assets')
    def test_disposable_build(self):
        runner = Path(__file__).with_name('run.py')
        self.assertTrue(runner.is_file(), 'no build VM runner')
        p = subprocess.run([sys.executable, '-I', runner, os.environ['BUILDVM_ASSETS'],
                            os.environ['BUILDVM_SCRATCH'], os.environ['BUILDVM_FIXTURE'], '--pilot'],
                           stdout=subprocess.PIPE, text=True, timeout=950)
        print(p.stdout)
        self.assertEqual(p.returncode, 0)
        for line in ['CapBnd: 0000000000000000', 'baseline rejected --version',
                     'proposal: raosd 0.1.0-dev', 'negative compile rejected',
                     'rusty_sandbox build NoEndpoints', 'rusty_sandbox test NoInternet',
                     'test result: ok.', 'guest process status 0']:
            self.assertIn(line, p.stdout)


if __name__ == '__main__':
    unittest.main()
