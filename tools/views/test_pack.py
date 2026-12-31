import argparse
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
MILL = os.environ.get("MILL_REPO")


class Packaging(unittest.TestCase):
    def setUp(self):
        if not MILL:
            self.skipTest("set MILL_REPO to the local upstream repository")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.archive = self.root / "views.tar"
        self.script("pack.sh", MILL, self.archive)

    def script(self, name, *args, success=True):
        result = subprocess.run(["bash", HERE / name, *args], capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result.stderr

    def test_pinned_sources_only(self):
        other = self.root / "other.tar"
        self.script("pack.sh", MILL, other)
        self.assertEqual(self.archive.read_bytes(), other.read_bytes())
        self.script("pack.sh", MILL, other, success=False)
        with tarfile.open(other) as archive:
            for prefix in ("mill/", "mill/crates/foundation/rusty_libc/"):
                for license in ("LICENSE-MIT", "LICENSE-APACHE"):
                    self.assertGreater(archive.getmember(prefix + license).size, 0)
            manifests = {Path(n).parent.name for n in archive.getnames() if n.endswith("/Cargo.toml")}
            self.assertEqual(manifests, {
                "mill", "rusty_libc", "rusty_fuse", "rusty_fuse_linux", "rusty_fuse_passthrough",
            })

    def test_build_offline(self):
        out = self.root / "output"
        self.script("build.sh", self.archive, out)
        binary = out / "bin/raos-view"
        self.assertEqual(set(out.rglob("*")), {out / "bin", binary})
        self.assertTrue(os.access(binary, os.X_OK))
        with binary.open("rb") as stream:
            self.assertEqual(stream.read(4), b"\x7fELF")
        self.script("build.sh", self.archive, out, success=False)

    def test_changed_archive_is_rejected_before_extraction(self):
        out = self.root / "output"
        with self.archive.open("ab") as stream:
            stream.write(b"changed")
        error = self.script("build.sh", self.archive, out, success=False)
        self.assertIn("checksum mismatch", error)
        self.assertFalse(out.exists())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check offline view packaging without running the binary.")
    parser.add_argument("mill", type=Path)
    MILL = parser.parse_args().mill.resolve()
    unittest.main(argv=[__file__], verbosity=2)
