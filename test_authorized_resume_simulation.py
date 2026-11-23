"""Resume process simulation never calls Codex."""
import unittest
import os
from unittest.mock import patch
from resume_authorization import _read

from authorized_resume_simulation import simulate_resume
from resume_authorization import issue_resume
import test_resume_authorization as fixtures


class AuthorizedResumeSimulationTests(unittest.TestCase):
    setUp = fixtures.ResumeAuthorizationTests.setUp

    def test_paused_authorized_resume_finishes_without_repeating_history(self):
        original = self.state.load()["history"]
        grant = issue_resume(self.root, self.project, self.launch_id, self.manager)
        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": "mock-only"}):
            result = simulate_resume(self.root, self.project, self.launch_id, grant["token"], self.manager)
        self.assertEqual(result["exit_code"], 0)
        state = self.state.load()
        self.assertEqual(state["status"], "completed")
        self.assertEqual(state["history"], original)
        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": "mock-only"}):
            with self.assertRaises(RuntimeError):
                simulate_resume(self.root, self.project, self.launch_id, grant["token"], self.manager)

    def test_spawn_failure_keeps_resume_grant_used_and_audits(self):
        grant = issue_resume(self.root, self.project, self.launch_id, self.manager)
        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": "mock-only"}), \
                patch("authorized_resume_simulation.popen_in_job", side_effect=OSError("spawn failed")):
            with self.assertRaises(OSError):
                simulate_resume(self.root, self.project, self.launch_id, grant["token"], self.manager)
        self.assertEqual(_read(self.root, self.project)["status"], "used")
        audit = (self.root / "runtime/real_one/authorization_audit.jsonl").read_text()
        self.assertIn("resume_launch_failed", audit)


if __name__ == "__main__":
    unittest.main()
