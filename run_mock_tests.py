"""Run the complete unittest suite with real Codex disabled in every child."""
import os
import unittest
from pathlib import Path

os.environ["DUAL_AGENT_TEST_MODE"] = "mock-only"
os.environ.pop("DUAL_AGENT_ALLOW_CODEX", None)

if __name__ == "__main__":
    raise SystemExit(not unittest.TextTestRunner(verbosity=1).run(
        unittest.defaultTestLoader.discover(str(Path(__file__).resolve().parent), pattern="test*.py")
    ).wasSuccessful())
