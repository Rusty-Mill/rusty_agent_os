"""Build a private Workbench runtime archive without fetching dependencies."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile


HERE = Path(__file__).resolve().parent
ASSETS = (
    "mcp/adapter.py",
    "console/serve.py",
    "console/usage_receipt.py",
    "console/index.html",
    "console/console.css",
    "console/console.mjs",
    "console/model.mjs",
    "console/monitor.mjs",
    "console/monitor.py",
    "console/dashboard.mjs",
)


def build(output, mill_archive, mux_archive=None, attest_cli=None):
    if (mux_archive is None) != (attest_cli is None):
        raise ValueError('provide both --mux-archive and --attest-cli')
    # Keep build products out of both the checkout and any active installation.
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp).resolve()
        subprocess.run([
            "cargo", "build", "--offline", "--locked", "--release",
            "--target-dir", stage,
        ], cwd=HERE, check=True)
        subprocess.run([
            "rustc", "--edition=2024", "-O", "-Cpanic=abort",
            "src/execution/worker.rs", "-o", stage / "raos-edit",
        ], cwd=HERE, check=True)
        # Cargo hashes out-of-workspace dependency paths. Reserve a fixed,
        # fresh private path; never reuse or remove a pre-existing directory.
        reserved = stage.parent / ".raos-native-build"
        reserved.mkdir(mode=0o700)
        native = stage / "native"
        try:
            dest = reserved / "native"
            subprocess.run(["bash", HERE.parent / "tools/native-mcp/build.sh", mill_archive, dest],
                           check=True)
            (dest / "bin").rename(native)
            if mux_archive:
                subprocess.run(['bash', HERE.parent / 'tools/mux/build.sh', mux_archive,
                                reserved / 'mux'], check=True)
                (reserved / 'mux/bin').rename(stage / 'mux')
        finally:
            shutil.rmtree(reserved)
        files = {
            "bin/raos-mcp": native / "raos-mcp",
            "licenses/LICENSE-APACHE": native / "LICENSE-APACHE",
            "licenses/LICENSE-MIT": native / "LICENSE-MIT",
            "bin/raosd": stage / "release/raosd",
            "bin/raos-edit": stage / "raos-edit",
            **{name: HERE / name for name in ASSETS},
        }
        if mux_archive:
            flow = HERE.parent / 'tools/flow'
            files.update({
                'bin/workbench': HERE / 'launch.py',
                'bin/dispatch-bridge': HERE / 'console/dispatch_bridge.py',
                'console/claude_dispatch.py': HERE / 'console/claude_dispatch.py',
                'console/dispatch_providers.py': HERE / 'console/dispatch_providers.py',
                'console/decision.py': HERE / 'console/decision.py',
                'bin/raos-mux': stage / 'mux/raos-mux',
                'bin/attest-cli': attest_cli,
                'console/control.py': HERE / 'console/control.py',
                'console/ledger.py': flow / 'ledger.py',
                'console/attest_events.py': flow / 'attest_events.py',
                'licenses/mux-MIT': stage / 'mux/LICENSE-MIT',
                'licenses/mux-APACHE': stage / 'mux/LICENSE-APACHE',
            })
        archive = stage / "workbench.tar"
        with tarfile.open(archive, "x", format=tarfile.USTAR_FORMAT) as tar:
            # Fresh headers give fixed ownership and time, independent of source metadata.
            for name in ("bin", "mcp", "console", "licenses"):
                entry = tarfile.TarInfo(name)
                entry.type = tarfile.DIRTYPE
                entry.mode = 0o700
                tar.addfile(entry)
            for name, path in files.items():
                entry = tarfile.TarInfo(name)
                entry.mode = 0o700 if name.startswith("bin/") else 0o600
                with path.open("rb") as stream:
                    entry.size = os.fstat(stream.fileno()).st_size
                    tar.addfile(entry, stream)
        # Publish only the complete archive, never replace an earlier release.
        os.link(archive, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new .tar in a private build directory")
    parser.add_argument("--mill-archive", type=Path, default=os.environ.get("RAOS_MILL_ARCHIVE"),
                        help="trusted pinned Rusty Mill source tar (or RAOS_MILL_ARCHIVE)")
    parser.add_argument('--mux-archive', type=Path, help='pinned Mux tar for the full owner runtime')
    parser.add_argument('--attest-cli', type=Path, help='trusted absolute Rusty Attest executable to bundle')
    args = parser.parse_args()
    if bool(args.mux_archive) != bool(args.attest_cli):
        parser.error('provide both --mux-archive and --attest-cli')
    if args.attest_cli:
        binary = args.attest_cli
        if (not binary.is_absolute() or binary.is_symlink() or not binary.is_file()
                or binary.stat().st_uid not in (0, os.geteuid()) or binary.stat().st_mode & 0o022
                or not os.access(binary, os.X_OK)):
            parser.error('expected a trusted absolute Attest executable')
    if not args.mill_archive or not args.mill_archive.is_file():
        parser.error("provide --mill-archive or RAOS_MILL_ARCHIVE pointing to the pinned source tar")
    os.umask(0o077)
    build(args.output, args.mill_archive, args.mux_archive, args.attest_cli)
