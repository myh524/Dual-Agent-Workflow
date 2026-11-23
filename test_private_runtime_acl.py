"""Live ACL test operates only within a temporary test directory."""
import subprocess
import tempfile
import unittest
from pathlib import Path

from private_runtime_acl import ensure_private_runtime


class PrivateRuntimeAclTests(unittest.TestCase):
    def test_existing_broad_runtime_requires_migration(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "runtime/real_one"
            target.mkdir(parents=True)
            subprocess.run(["icacls", str(target), "/grant", "*S-1-5-11:(M)"],
                           capture_output=True, check=True)
            with self.assertRaisesRegex(RuntimeError, "migration"):
                ensure_private_runtime(root, "real_one")

    def test_new_project_runtime_has_private_inherited_acl_and_is_writable(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = ensure_private_runtime(root, "real_one")
            self.assertTrue(result["created"])
            child = root / "runtime/real_one/authorization.json"
            child.write_text("{}", encoding="utf-8")
            self.assertEqual(child.read_text(encoding="utf-8"), "{}")
            output = subprocess.run(["icacls", str(child)], capture_output=True,
                                    text=True, check=True).stdout.lower()
            self.assertNotIn("authenticated users", output)
            self.assertNotIn("builtin\\users", output)
            self.assertTrue(result["backup"].is_file())
            self.assertFalse(ensure_private_runtime(root, "real_one")["created"])


if __name__ == "__main__":
    unittest.main()
