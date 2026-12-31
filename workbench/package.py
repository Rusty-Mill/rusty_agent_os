"""Build a private Workbench runtime archive without fetching dependencies."""

import argparse
import os
from pathlib import Path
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
)


def build(output):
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
        files = {
            "bin/raosd": stage / "release/raosd",
            "bin/raos-edit": stage / "raos-edit",
            **{name: HERE / name for name in ASSETS},
        }
        archive = stage / "workbench.tar"
        with tarfile.open(archive, "x", format=tarfile.USTAR_FORMAT) as tar:
            # Fresh headers give fixed ownership and time, independent of source metadata.
            for name in ("bin", "mcp", "console"):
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
    os.umask(0o077)
    build(parser.parse_args().output)
