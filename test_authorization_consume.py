import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from workflow_lock import WorkflowLock
from run_authorization import (
    issue,
    consume,
    revoke,
    _consume_locked,
)


class AuthorizationConsumeTests(unittest.TestCase):

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)

        self.root = Path(self.temp.name)
        (self.root / "config").mkdir()
        self.project = "test_authorization"
        self.manager = object()

        self.preflight = patch(
            "run_authorization.dry_run",
            return_value={
                "ready": True,
                "fingerprint": "test-fingerprint",
                "max_rounds": 3
            }
        )
        self.preflight.start()
        self.addCleanup(self.preflight.stop)

    def new_token(self):
        result = issue(
            self.root,
            self.project,
            "test-fingerprint",
            self.manager
        )
        return result["token"]

    def test_valid_token_consumed_once(self):
        token = self.new_token()

        self.assertTrue(
            consume(self.root, self.project, token, self.manager)
        )

        with self.assertRaises(RuntimeError):
            consume(self.root, self.project, token, self.manager)

    def test_invalid_token_rejected(self):
        self.new_token()

        with self.assertRaises(RuntimeError):
            consume(
                self.root,
                self.project,
                "incorrect-token",
                self.manager
            )

    def test_revoked_token_rejected(self):
        token = self.new_token()

        revoke(self.root, self.project)

        with self.assertRaises(RuntimeError):
            consume(self.root, self.project, token, self.manager)

    def test_round_mismatch_rejected_without_consuming(self):
        token = self.new_token()

        with self.assertRaises(RuntimeError):
            consume(
                self.root,
                self.project,
                token,
                self.manager,
                max_rounds=10
            )

        # A rejected request must not consume the valid authorization.
        self.assertTrue(
            consume(
                self.root,
                self.project,
                token,
                self.manager,
                max_rounds=3
            )
        )

    def test_locked_entry_point(self):
        token = self.new_token()

        with WorkflowLock(
            self.root / "config" / "settings_control"
        ):
            result = _consume_locked(
                self.root,
                self.project,
                token,
                self.manager
            )

        self.assertTrue(result)


if __name__ == "__main__":
    unittest.main()
