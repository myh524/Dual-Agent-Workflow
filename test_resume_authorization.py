"""Purpose-bound resume authorization tests; no real agent execution."""
import hashlib
import json
import tempfile
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from launch_safety import effective_config, write_snapshot
from private_runtime_acl import ensure_private_runtime
from managed_launch_credential import prepare_credential, verify_and_consume_credential
from process_manager import ProcessManager
from resume_authorization import issue_resume, consume_resume, revoke_resume
from state_manager import StateManager


class ResumeAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = "real_one"
        for folder in ("config", "projects/real_one", "workspace/real_one", "agents", "schemas"):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        source = Path(__file__).resolve().parent
        (self.root / "config/config.json").write_bytes((source / "config/config.json").read_bytes())
        for name in ("objective.md", "master_plan.md"):
            (self.root / "projects/real_one" / name).write_text("small project", encoding="utf-8")
        for name in ("reviewer.md", "executor.md"):
            (self.root / "agents" / name).write_text("role", encoding="utf-8")
        for name in ("review.schema.json", "report.schema.json"):
            (self.root / "schemas" / name).write_text("{}", encoding="utf-8")
        self.manager = ProcessManager(self.root)
        self.launch_id = "20261123_010101_000001"
        ensure_private_runtime(self.root, self.project)
        config = effective_config(self.root, self.project, "codex", 3)
        snapshot = write_snapshot(self.root, self.project, self.launch_id, config)
        self.state = StateManager(self.root / "runtime/real_one")
        self.state.save({"status": "paused", "phase": "review", "round": 1,
                         "launch_id": self.launch_id, "run_id": "original-run",
                         "snapshot_sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest(),
                         "history": [{"task_id": "done", "status": "completed"}]})

    def test_issue_consume_once_and_separate_from_initial_authorization(self):
        grant = issue_resume(self.root, self.project, self.launch_id, self.manager)
        self.assertEqual(grant["purpose"], "resume")
        self.assertTrue(consume_resume(self.root, self.project, self.launch_id,
                                       grant["token"], self.manager))
        with self.assertRaises(RuntimeError):
            consume_resume(self.root, self.project, self.launch_id, grant["token"], self.manager)

    def test_state_drift_revocation_and_expiry_rejected(self):
        grant = issue_resume(self.root, self.project, self.launch_id, self.manager)
        state = self.state.load()
        state["phase"] = "execute"
        self.state.save(state)
        with self.assertRaises(RuntimeError):
            consume_resume(self.root, self.project, self.launch_id, grant["token"], self.manager)
        state["phase"] = "review"
        self.state.save(state)
        grant = issue_resume(self.root, self.project, self.launch_id, self.manager)
        revoke_resume(self.root, self.project)
        with self.assertRaises(RuntimeError):
            consume_resume(self.root, self.project, self.launch_id, grant["token"], self.manager)
        grant = issue_resume(self.root, self.project, self.launch_id, self.manager)
        with patch("resume_authorization.time.time", return_value=10**12):
            with self.assertRaises(RuntimeError):
                consume_resume(self.root, self.project, self.launch_id, grant["token"], self.manager)

    def test_executing_cannot_issue_resume(self):
        state = self.state.load()
        state["phase"] = "executing"
        self.state.save(state)
        with self.assertRaises(RuntimeError):
            issue_resume(self.root, self.project, self.launch_id, self.manager)

    def test_broad_existing_runtime_cannot_issue_resume_grant(self):
        target = self.root / "runtime/real_one"
        subprocess.run(["icacls", str(target), "/grant", "*S-1-5-11:(M)"],
                       capture_output=True, check=True)
        with self.assertRaisesRegex(RuntimeError, "migration"):
            issue_resume(self.root, self.project, self.launch_id, self.manager)

    def test_resume_credential_binds_new_launch_to_used_resume_grant(self):
        grant = issue_resume(self.root, self.project, self.launch_id, self.manager)
        consume_resume(self.root, self.project, self.launch_id, grant["token"], self.manager)
        next_launch = "20261123_020202_000002"
        write_snapshot(self.root, self.project, next_launch,
                       effective_config(self.root, self.project, "codex", 3))
        credential = prepare_credential(self.root, self.project, next_launch, purpose="resume")
        self.assertTrue(verify_and_consume_credential(self.root, self.project, next_launch,
                        credential["run_id"], credential["secret"], purpose="resume", max_rounds=3))
        with self.assertRaises(RuntimeError):
            verify_and_consume_credential(self.root, self.project, next_launch,
                                          credential["run_id"], credential["secret"], purpose="resume", max_rounds=3)

    def test_cross_process_resume_grant_has_one_winner(self):
        grant = issue_resume(self.root, self.project, self.launch_id, self.manager)
        probe = Path(__file__).resolve().parent / "test_support" / "resume_consume_attempt.py"
        def attempt(_):
            return subprocess.run([sys.executable, str(probe), str(self.root), self.project,
                                   self.launch_id, grant["token"]], capture_output=True,
                                  text=True, timeout=10).returncode
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), [0, 2])


if __name__ == "__main__":
    unittest.main()
