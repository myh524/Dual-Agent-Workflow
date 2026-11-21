"""Safety gates and snapshots; real Codex is never invoked."""
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from launch_safety import effective_config, load_snapshot, validate_real_project
from process_manager import ProcessManager
from workflow_lock import WorkflowLock


class SafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "config").mkdir()
        (self.root / "config" / "config.json").write_text(json.dumps({
            "mode": "mock", "max_rounds": 5,
            "reviewer": {"model": "safe-r", "reasoning_effort": "high", "role_file": "agents/reviewer.md",
                         "schema_file": "schemas/review.schema.json", "sandbox": "read-only"},
            "executor": {"model": "safe-e", "reasoning_effort": "medium", "role_file": "agents/executor.md",
                         "schema_file": "schemas/report.schema.json", "sandbox": "workspace-write"}
        }), encoding="utf-8")

    def test_mock_test_mode_blocks_real_start_even_with_opt_in(self):
        manager = ProcessManager(self.root)
        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": "mock-only", "DUAL_AGENT_ALLOW_CODEX": "1"}), \
                patch("process_manager.popen_in_job") as spawn:
            with self.assertRaisesRegex(RuntimeError, "disabled"):
                manager.start("real_project", mode="codex")
            spawn.assert_not_called()

    def test_cross_service_gate_rejects_start_before_spawn(self):
        manager = ProcessManager(self.root)
        with WorkflowLock(self.root / "config" / "settings_control"), \
                patch("process_manager.popen_in_job") as spawn:
            with self.assertRaisesRegex(RuntimeError, "in progress"):
                manager.start("process_test_gate", mode="mock")
            spawn.assert_not_called()

    def test_real_project_integrity_checks_inputs_and_role_files(self):
        project = "real_project"
        metadata = self.root / "projects" / project
        metadata.mkdir(parents=True)
        (metadata / "objective.md").write_text("Objective", encoding="utf-8")
        (metadata / "master_plan.md").write_text("Plan", encoding="utf-8")
        (self.root / "agents").mkdir()
        (self.root / "schemas").mkdir()
        for name in ("reviewer", "executor"):
            (self.root / "agents" / f"{name}.md").write_text("Role", encoding="utf-8")
        (self.root / "schemas" / "review.schema.json").write_text("{}", encoding="utf-8")
        (self.root / "schemas" / "report.schema.json").write_text("{}", encoding="utf-8")
        config = effective_config(self.root, project, "codex", 3)
        validate_real_project(self.root, project, config)
        (metadata / "objective.md").write_text(" ", encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "Empty"):
            validate_real_project(self.root, project, config)
        (metadata / "objective.md").write_text("Objective", encoding="utf-8")
        config["executor"]["schema_file"] = "../outside.json"
        with self.assertRaisesRegex(RuntimeError, "path"):
            validate_real_project(self.root, project, config)
        config["executor"]["schema_file"] = "schemas/report.schema.json"
        config["reviewer"]["sandbox"] = "workspace-write"
        with self.assertRaisesRegex(RuntimeError, "sandbox"):
            validate_real_project(self.root, project, config)

    def test_managed_mock_launch_uses_recorded_snapshot(self):
        root = Path(__file__).resolve().parent
        project = "process_test_snapshot_" + uuid4().hex[:10]
        manager = ProcessManager(root)
        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": "mock-only"}):
            launched = manager.start(project, mode="mock", max_rounds=5)
            try:
                launch_id = launched["command"][-1]
                snapshot = load_snapshot(root, project, launch_id)
                self.assertEqual(snapshot["mode"], "mock")
                self.assertEqual(snapshot["max_rounds"], 5)
                self.assertIn("reviewer", snapshot)
                deadline = time.monotonic() + 15
                while manager.status(project)["managed_running"] and time.monotonic() < deadline:
                    time.sleep(.05)
                self.assertEqual(manager.status(project)["saved_status"], "completed")
            finally:
                manager.close()


if __name__ == "__main__":
    unittest.main()
