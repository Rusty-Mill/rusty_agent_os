import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from check_log import EXPECTED, check


class Completion(unittest.TestCase):
    def test_conflicting_transport_is_not_success(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "log"
            rows = [
                EXPECTED[0] + " linux",
                *EXPECTED[1:],
                "QUALIFICATION_EXIT=0",
                "Transport exit 0 elapsed 12.0",
            ]
            path.write_text("\r\n".join(rows))
            check(path)
            for i in range(len(rows)):
                for broken in (
                    rows[:i] + rows[i + 1 :],
                    rows[:i] + [rows[i]] + rows[i:],
                ):
                    path.write_text("\n".join(broken))
                    with self.assertRaises(SystemExit):
                        check(path)
