"""Mock-only integration checks for direct launches, locking, and pause/resume."""

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


SOURCE = Path(os.environ.get("WORKFLOW_SOURCE_ROOT", Path(__file__).resolve().parent))
sys.path.insert(0, str(SOURCE))

import main
from mock_runner import MockRunner
from orchestrator import Orchestrator
from state_manager import StateManager
from workflow_lock import WorkflowLock
from codex_runner import UsageLimitError


PROJECT = "process_test_integration"
CONFIG = {"mode": "mock", "max_rounds": 5, "max_revisions_per_task": 2}


class PauseAfterReview(MockRunner):
    def __init__(self, workspace, pause_file):
        super().__init__(workspace)
        self.pause_file = pause_file
        self.requested = False

    def reviewer(self, state):
        result = super().reviewer(state)
        if not self.requested:
            self.pause_file.write_text("pause", encoding="utf-8")
            self.requested = True
        return result


class PauseAfterExecution(MockRunner):
    def __init__(self, workspace, pause_file):
        super().__init__(workspace)
        self.pause_file = pause_file
        self.requested = False

    def executor(self, task, state):
        result = super().executor(task, state)
        if not self.requested:
            self.pause_file.write_text("pause", encoding="utf-8")
            self.requested = True
        return result


class LimitOnReview(MockRunner):
    def reviewer(self, state):
        raise UsageLimitError("Mock usage limit")


class WorkflowIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        config_dir = self.root / "config"
        config_dir.mkdir()
        (config_dir / "config.json").write_text(json.dumps(CONFIG), encoding="utf-8")
        self.runtime = self.root / "runtime" / PROJECT
        self.workspace = self.root / "workspace" / PROJECT
        self.pause_file = self.runtime / "pause.request"

    def call_main(self, *args):
        output = io.StringIO()
        with patch.object(main, "ROOT", self.root), patch.object(
            sys, "argv", ["main.py", "--mode", "mock", "--project", PROJECT, *args]
        ), contextlib.redirect_stdout(output):
            result = main.main()
        return result, output.getvalue()

    def test_direct_launch_rejects_existing_os_lock_before_state_creation(self):
        self.runtime.mkdir(parents=True)
        code = (
            "import sys; from pathlib import Path; import main; "
            "main.ROOT = Path(sys.argv[1]); "
            "sys.argv = ['main.py', *sys.argv[2:]]; "
            "raise SystemExit(main.main())"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SOURCE) + os.pathsep + env.get("PYTHONPATH", "")
        with WorkflowLock(self.runtime):
            child = subprocess.run(
                [sys.executable, "-c", code, str(self.root), "--mode", "mock",
                 "--project", PROJECT],
                cwd=str(self.root), env=env, capture_output=True, text=True, timeout=15
            )
        self.assertEqual(child.returncode, 2, child.stdout + child.stderr)
        self.assertIn("workflow lock", child.stdout.lower())
        self.assertFalse((self.runtime / "state.json").exists())

    def test_direct_launch_respects_settings_gate(self):
        with WorkflowLock(self.root / "config" / "settings_control"):
            result, output = self.call_main()
        self.assertEqual(result, 2)
        self.assertIn("settings", output.lower())
        self.assertFalse((self.runtime / "state.json").exists())

    def test_status_is_read_only_even_when_lock_is_held(self):
        with WorkflowLock(self.runtime):
            result, output = self.call_main("--status")
        self.assertEqual(result, 0)
        self.assertIn("Project has not started.", output)
        self.assertFalse((self.runtime / "state.json").exists())

        other = "process_test_absent"
        with patch.object(main, "ROOT", self.root), patch.object(
            sys, "argv", ["main.py", "--mode", "mock", "--project", other, "--status"]
        ), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main.main(), 0)
        self.assertFalse((self.root / "runtime" / other).exists())

    def test_pause_after_review_preserves_execute_phase_and_resume_clears_request(self):
        sm = StateManager(self.runtime)
        runner = PauseAfterReview(self.workspace, self.pause_file)
        with contextlib.redirect_stdout(io.StringIO()):
            state = Orchestrator(runner, sm, CONFIG).run()
        self.assertEqual((state["status"], state["phase"], state["round"]),
                         ("paused", "execute", 0))
        self.assertEqual(state["current_task"]["task_id"], "TASK-001")
        self.assertEqual(sm.load()["status"], "paused")
        self.assertTrue(self.pause_file.exists())

        result, _ = self.call_main("--resume")
        self.assertEqual(result, 0)
        final = sm.load()
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["attempts"], {"TASK-001": 2, "TASK-002": 1})
        self.assertFalse(self.pause_file.exists())

    def test_pause_after_executor_preserves_review_phase_and_no_duplicate_attempt(self):
        sm = StateManager(self.runtime)
        runner = PauseAfterExecution(self.workspace, self.pause_file)
        with contextlib.redirect_stdout(io.StringIO()):
            state = Orchestrator(runner, sm, CONFIG).run()
        self.assertEqual((state["status"], state["phase"], state["round"]),
                         ("paused", "review", 1))
        self.assertEqual(state["attempts"], {"TASK-001": 1})
        self.assertEqual(len([x for x in state["history"] if x["type"] == "report"]), 1)

        result, _ = self.call_main("--resume")
        self.assertEqual(result, 0)
        final = sm.load()
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["attempts"], {"TASK-001": 2, "TASK-002": 1})
        self.assertEqual(len([x for x in final["history"] if x["type"] == "report"]), 3)
        self.assertFalse(self.pause_file.exists())

    def test_unsafe_executing_resume_preserves_pause_request(self):
        sm = StateManager(self.runtime)
        state = sm.load()
        state.update(status="paused", phase="executing")
        sm.save(state)
        self.pause_file.write_text("pause", encoding="utf-8")
        result, output = self.call_main("--resume")
        self.assertEqual(result, 1)
        self.assertIn("Unsafe to resume", output)
        self.assertEqual(sm.load()["status"], "paused")
        self.assertTrue(self.pause_file.exists())

    def test_pause_request_does_not_mask_interrupted_execution(self):
        sm = StateManager(self.runtime)
        state = sm.load()
        state["phase"] = "executing"
        sm.save(state)
        self.pause_file.write_text("pause", encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            final = Orchestrator(MockRunner(self.workspace), sm, CONFIG).run()
        self.assertEqual(final["status"], "needs_human")
        self.assertEqual(final["phase"], "executing")

    def test_usage_limit_can_resume_with_stale_pause_request(self):
        sm = StateManager(self.runtime)
        with contextlib.redirect_stdout(io.StringIO()):
            stopped = Orchestrator(LimitOnReview(self.workspace), sm, CONFIG).run()
        self.assertEqual((stopped["status"], stopped["phase"]),
                         ("usage_limit", "review"))
        self.pause_file.write_text("pause", encoding="utf-8")
        result, _ = self.call_main("--resume")
        self.assertEqual(result, 0)
        self.assertEqual(sm.load()["status"], "completed")
        self.assertFalse(self.pause_file.exists())

    def test_mock_project_restriction_remains_in_force(self):
        with patch.object(main, "ROOT", self.root), patch.object(
            sys, "argv", ["main.py", "--mode", "mock", "--project", "real_project"]
        ), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                main.main()
        self.assertEqual(error.exception.code, 2)
        self.assertFalse((self.root / "runtime" / "real_project").exists())


if __name__ == "__main__":
    unittest.main()
