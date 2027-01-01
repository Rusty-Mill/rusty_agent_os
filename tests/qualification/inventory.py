"""Independent archive inventory against the external launcher manifest."""

import hashlib
import json
import os
import tarfile
import unittest
from pathlib import Path


class Inventory(unittest.TestCase):
    def test_complete_archive(self):
        archive = Path("coding.tar")
        manifest = json.loads(Path("coding.json").read_bytes())
        files = {}
        with tarfile.open(archive, "r:") as stream:
            for member in stream:
                name = member.name
                self.assertNotIn(name, files)
                self.assertEqual((member.uid, member.gid), (0, 0))
                self.assertEqual(
                    member.mode,
                    0o700 if member.isdir() or name.startswith("bin/") else 0o600,
                )
                if member.isdir():
                    files[name] = None
                else:
                    self.assertTrue(member.isfile())
                    data = stream.extractfile(member).read()
                    files[name] = [len(data), hashlib.sha256(data).hexdigest()]
        self.assertEqual(len(files), 63)
        self.assertEqual(
            manifest,
            {
                "format": "workbench-install-1",
                "files": files,
                "sandbox": os.environ["SANDBOX_PIN"],
            },
        )
        for binary in ("raosd", "raos-mcp", "workbench", "attest-cli", "patchlab"):
            self.assertIsNotNone(files["bin/" + binary])


if __name__ == "__main__":
    unittest.main()
