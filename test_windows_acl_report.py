import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from windows_acl_report import inspect_runtime_acl


class AclReportTests(unittest.TestCase):
    def test_unrecognized_principal_is_not_reported_safe(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "runtime/example").mkdir(parents=True)
            (root / "config").mkdir()
            (root / "config/config.json").write_text("{}")
            with patch("windows_acl_report.subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stdout = "path LOCAL\\SomeOtherUser:(F)\n"
                result = inspect_runtime_acl(root, "example")
            self.assertFalse(result["ready"])
            self.assertIn("acl_unreviewed", result["findings"])

    def test_flags_broad_inherited_read_and_write_without_modifying_acl(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "runtime/example").mkdir(parents=True)
            (root / "config").mkdir()
            (root / "config/config.json").write_text("{}")
            output = ("path BUILTIN\\Administrators:(I)(F)\n"
                      "     NT AUTHORITY\\SYSTEM:(I)(F)\n"
                      "     BUILTIN\\Users:(I)(RX)\n"
                      "     NT AUTHORITY\\Authenticated Users:(I)(M)\n")
            with patch("windows_acl_report.subprocess.run") as run:
                run.return_value.returncode = 0
                run.return_value.stdout = output
                result = inspect_runtime_acl(root, "example")
            self.assertFalse(result["ready"])
            self.assertIn("broad_read", result["findings"])
            self.assertIn("broad_write", result["findings"])
            self.assertEqual(run.call_count, 5)


if __name__ == "__main__":
    unittest.main()
