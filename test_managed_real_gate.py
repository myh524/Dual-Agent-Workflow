"""No test here invokes Codex CLI or a model."""
import os
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from launch_safety import require_codex_opt_in
from codex_runner import CodexRunner
from process_manager import ProcessManager
from preflight import dry_run
from run_authorization import issue, inspect
from launch_safety import write_snapshot
import main


class ManagedRealGateTests(unittest.TestCase):
    def test_only_managed_non_test_launch_may_pass_entry_gate(self):
        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": ""}):
            with self.assertRaises(RuntimeError):
                require_codex_opt_in("codex")
            require_codex_opt_in("codex", managed=True)
        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": "mock-only"}):
            with self.assertRaises(RuntimeError):
                require_codex_opt_in("codex", managed=True)

    def test_codex_runner_without_verified_permit_rejected_before_cli_lookup(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": ""}), \
                    patch("codex_runner.shutil.which") as lookup:
                with self.assertRaises(RuntimeError):
                    CodexRunner(root, root / "workspace", root / "runtime", {}, object())
                lookup.assert_not_called()

    def test_standalone_runner_does_not_inherit_desktop_tool_routing(self):
        with patch.dict(os.environ, {"CODEX_WINDOWS_REGISTERED_CORE": "1",
                                     "CODEX_APP_TOOLS_PIPE_PATH": "inherited-pipe",
                                     "CODEX_THREAD_ID": "parent-thread",
                                     "DUAL_AGENT_TEST_MODE": ""}):
            child = CodexRunner._standalone_env()
        self.assertNotIn("CODEX_WINDOWS_REGISTERED_CORE", child)
        self.assertNotIn("CODEX_APP_TOOLS_PIPE_PATH", child)
        self.assertNotIn("CODEX_THREAD_ID", child)
        self.assertEqual(child["PATH"], os.environ["PATH"])

    def test_direct_main_without_managed_credential_cannot_start(self):
        root = Path(__file__).resolve().parent
        env = {**os.environ, "DUAL_AGENT_TEST_MODE": "", "DUAL_AGENT_ALLOW_CODEX": "1"}
        result = subprocess.run([sys.executable, str(root / "main.py"), "--mode", "codex",
                                 "--project", "acceptance_cli_20261122", "--max-rounds", "3"],
                                cwd=root, env=env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("disabled", result.stderr)

    def test_runner_initialization_failure_does_not_create_running_state(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "runtime/real_one").mkdir(parents=True)
            launch_id = "20261123_010101_000001"
            write_snapshot(root, "real_one", launch_id, {"mode": "codex", "max_rounds": 3})
            args = SimpleNamespace(resume=False, launch_id=launch_id,
                                   managed_run_id="run-id", mock_delay_seconds=0)
            with patch.object(main, "ROOT", root), \
                    patch.object(main, "CodexRunner", side_effect=RuntimeError("CLI unavailable")):
                with self.assertRaisesRegex(RuntimeError, "CLI unavailable"):
                    main.run_locked(args, {"max_rounds": 3}, "codex", "real_one",
                                    root / "workspace/real_one", root / "runtime/real_one",
                                    runner_permit=object())
            self.assertFalse((root / "runtime/real_one/state.json").exists())

    def test_authorized_manager_reaches_managed_child_spawn_without_model(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for folder in ("config", "projects/real_one", "workspace/real_one", "agents", "schemas"):
                (root / folder).mkdir(parents=True)
            source = Path(__file__).resolve().parent
            (root / "config/config.json").write_bytes((source / "config/config.json").read_bytes())
            for name in ("objective.md", "master_plan.md"):
                (root / "projects/real_one" / name).write_text("Small project", encoding="utf-8")
            for name in ("reviewer.md", "executor.md"):
                (root / "agents" / name).write_text("Role", encoding="utf-8")
            for name in ("review.schema.json", "report.schema.json"):
                (root / "schemas" / name).write_text("{}", encoding="utf-8")
            manager = ProcessManager(root)
            report = dry_run(root, "real_one", manager, max_rounds=3)
            self.assertTrue(report["ready"], report)
            token = issue(root, "real_one", report["fingerprint"], manager, max_rounds=3)["token"]

            class FakeProcess:
                pid = 12345

                def __init__(self):
                    self.stdin = io.StringIO()

                def poll(self):
                    return 0

                def wait(self):
                    return 0

            with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": ""}), \
                    patch("process_manager.popen_in_job", return_value=FakeProcess()) as spawn:
                launched = manager.start("real_one", mode="codex", max_rounds=3,
                                         authorization_token=token)
            self.assertEqual(launched["pid"], 12345)
            self.assertIn("--managed-run-id", launched["command"])
            self.assertEqual(inspect(root, "real_one", manager)["status"], "used")
            self.assertEqual(spawn.call_count, 1)
            with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": ""}), \
                    patch("process_manager.popen_in_job") as second_spawn:
                with self.assertRaises(RuntimeError):
                    manager.start("real_one", mode="codex", max_rounds=3,
                                  authorization_token=token)
                second_spawn.assert_not_called()
            fresh_report = dry_run(root, "real_one", manager, max_rounds=3)
            fresh = issue(root, "real_one", fresh_report["fingerprint"], manager,
                          max_rounds=3)["token"]

            class FailedProcess(FakeProcess):
                def poll(self):
                    return 2

            with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": ""}), \
                    patch("process_manager.popen_in_job", return_value=FailedProcess()):
                with self.assertRaisesRegex(RuntimeError, "exited before acquiring"):
                    manager.start("real_one", mode="codex", max_rounds=3,
                                  authorization_token=fresh)
            self.assertEqual(inspect(root, "real_one", manager)["status"], "used")
            audit = (root / "runtime/real_one/authorization_audit.jsonl").read_text()
            self.assertIn("child_exited_before_lock", audit)
            manager.close()


if __name__ == "__main__":
    unittest.main()
