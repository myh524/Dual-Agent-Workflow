"""Process-level authorization tests. The only child is simulated_child.py."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from preflight import dry_run
from process_manager import ProcessManager
from run_authorization import issue, inspect, revoke
from authorized_launch_simulation import simulate_start, consume_simulation_ticket
from workflow_lock import WorkflowLock


class SimulatedLaunchTests(unittest.TestCase):
    def setUp(self):
        old_mode = os.environ.get("DUAL_AGENT_TEST_MODE")
        os.environ["DUAL_AGENT_TEST_MODE"] = "mock-only"
        self.addCleanup(lambda: os.environ.pop("DUAL_AGENT_TEST_MODE", None)
                        if old_mode is None else os.environ.__setitem__("DUAL_AGENT_TEST_MODE", old_mode))
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for folder in ("config", "projects/real_one", "workspace/real_one", "agents", "schemas"):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        source = Path(__file__).resolve().parent
        config = json.loads((source / "config/config.json").read_text(encoding="utf-8-sig"))
        (self.root / "config/config.json").write_text(json.dumps(config), encoding="utf-8")
        for name in ("objective.md", "master_plan.md"):
            (self.root / "projects/real_one" / name).write_text("small project", encoding="utf-8")
        for folder, names in (("agents", ("reviewer.md", "executor.md")),
                              ("schemas", ("review.schema.json", "report.schema.json"))):
            for name in names:
                (self.root / folder / name).write_text("{}" if folder == "schemas" else "role", encoding="utf-8")
        self.manager = ProcessManager(self.root)

    def grant(self, rounds=3):
        report = dry_run(self.root, "real_one", self.manager, max_rounds=rounds)
        self.assertTrue(report["ready"], report)
        return issue(self.root, "real_one", report["fingerprint"], self.manager,
                     max_rounds=rounds)["token"]

    def test_real_child_completes_and_token_cannot_replay(self):
        token = self.grant()
        result = simulate_start(self.root, "real_one", token, 3)
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(inspect(self.root, "real_one", self.manager)["status"], "used")
        audit = (self.root / "runtime/real_one/authorization_audit.jsonl").read_text()
        self.assertIn("simulation_completed", audit)
        self.assertIn(result["launch_id"], audit)
        with self.assertRaises(RuntimeError):
            simulate_start(self.root, "real_one", token, 3)

    def test_wrong_rounds_and_changed_project_do_not_spawn(self):
        token = self.grant()
        with patch("authorized_launch_simulation.popen_in_job") as spawn:
            with self.assertRaises(RuntimeError):
                simulate_start(self.root, "real_one", token, 4)
            spawn.assert_not_called()
        self.assertEqual(inspect(self.root, "real_one", self.manager)["status"], "active")
        (self.root / "workspace/real_one/app.py").write_text("changed", encoding="utf-8")
        with patch("authorized_launch_simulation.popen_in_job") as spawn:
            with self.assertRaises(RuntimeError):
                simulate_start(self.root, "real_one", token, 3)
            spawn.assert_not_called()

    def test_revoked_and_expired_authorization_never_spawn(self):
        token = self.grant()
        revoke(self.root, "real_one")
        with patch("authorized_launch_simulation.popen_in_job") as spawn:
            with self.assertRaises(RuntimeError):
                simulate_start(self.root, "real_one", token, 3)
            spawn.assert_not_called()
        fresh = self.grant()
        with patch("run_authorization.time.time", return_value=10**12), \
                patch("authorized_launch_simulation.popen_in_job") as spawn:
            with self.assertRaises(RuntimeError):
                simulate_start(self.root, "real_one", fresh, 3)
            spawn.assert_not_called()

    def test_child_credential_cannot_replay(self):
        token = self.grant()
        with patch("authorized_launch_simulation.secrets.token_urlsafe", return_value="known-nonce"):
            result = simulate_start(self.root, "real_one", token, 3)
        with self.assertRaisesRegex(RuntimeError, "Invalid simulation credential"):
            consume_simulation_ticket(self.root, "real_one", result["launch_id"], "known-nonce",
                                      result["run_id"])

    def test_spawn_failure_consumes_token_and_audits(self):
        token = self.grant()
        with patch("authorized_launch_simulation.popen_in_job", side_effect=OSError("spawn failed")):
            with self.assertRaisesRegex(OSError, "spawn failed"):
                simulate_start(self.root, "real_one", token, 3)
        self.assertEqual(inspect(self.root, "real_one", self.manager)["status"], "used")
        audit = (self.root / "runtime/real_one/authorization_audit.jsonl").read_text()
        self.assertIn("launch_failed", audit)
        self.assertIn("OSError", audit)

    def test_cross_process_same_token_has_one_success(self):
        token = self.grant()
        worker = Path(__file__).resolve().parent / "test_support" / "simulation_attempt.py"
        def attempt(_):
            return subprocess.run([sys.executable, str(worker), str(self.root), "real_one", token, "3"],
                                  capture_output=True, text=True, timeout=20).returncode
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = sorted(pool.map(attempt, range(2)))
        self.assertEqual(codes, [0, 2])

    def test_workflow_lock_rejects_before_consumption(self):
        token = self.grant()
        with WorkflowLock(self.root / "runtime/real_one"):
            with patch("authorized_launch_simulation.popen_in_job") as spawn:
                with self.assertRaisesRegex(RuntimeError, "locked"):
                    simulate_start(self.root, "real_one", token, 3)
                spawn.assert_not_called()
        self.assertEqual(inspect(self.root, "real_one", self.manager)["status"], "active")

    def test_snapshot_tamper_causes_child_failure_and_used_token(self):
        token = self.grant()
        from authorized_launch_simulation import popen_in_job as real_spawn
        def tamper_then_spawn(job, command, **kwargs):
            launch_id = command[-1]
            snapshot = self.root / "runtime/real_one" / f"launch_{launch_id}.json"
            snapshot.write_text('{}', encoding="utf-8")
            return real_spawn(job, command, **kwargs)
        with patch("authorized_launch_simulation.popen_in_job", side_effect=tamper_then_spawn):
            with self.assertRaisesRegex(RuntimeError, "exited"):
                simulate_start(self.root, "real_one", token, 3)
        self.assertEqual(inspect(self.root, "real_one", self.manager)["status"], "used")
        audit = (self.root / "runtime/real_one/authorization_audit.jsonl").read_text()
        self.assertIn("launch_failed", audit)

    def test_expired_child_credential_is_rejected(self):
        token = self.grant()
        from authorized_launch_simulation import popen_in_job as real_spawn
        def expire_then_spawn(job, command, **kwargs):
            ticket_path = self.root / "runtime/real_one" / f"simulation_ticket_{command[-1]}.json"
            ticket = json.loads(ticket_path.read_text(encoding="utf-8"))
            ticket["expires_at"] = 0
            ticket_path.write_text(json.dumps(ticket), encoding="utf-8")
            return real_spawn(job, command, **kwargs)
        with patch("authorized_launch_simulation.popen_in_job", side_effect=expire_then_spawn):
            with self.assertRaisesRegex(RuntimeError, "exited"):
                simulate_start(self.root, "real_one", token, 3)
        self.assertEqual(inspect(self.root, "real_one", self.manager)["status"], "used")

    def test_credential_fingerprint_tamper_is_rejected(self):
        token = self.grant()
        from authorized_launch_simulation import popen_in_job as real_spawn
        def tamper_then_spawn(job, command, **kwargs):
            ticket_path = self.root / "runtime/real_one" / f"simulation_ticket_{command[4]}.json"
            ticket = json.loads(ticket_path.read_text(encoding="utf-8"))
            ticket["fingerprint"] = "forged"
            ticket_path.write_text(json.dumps(ticket), encoding="utf-8")
            return real_spawn(job, command, **kwargs)
        with patch("authorized_launch_simulation.popen_in_job", side_effect=tamper_then_spawn):
            with self.assertRaisesRegex(RuntimeError, "exited"):
                simulate_start(self.root, "real_one", token, 3)

    def test_wrong_run_identity_is_rejected_by_child(self):
        token = self.grant()
        from authorized_launch_simulation import popen_in_job as real_spawn
        def wrong_identity(job, command, **kwargs):
            kwargs["env"] = {**kwargs["env"], "DUAL_AGENT_SIMULATION_RUN_ID": "wrong"}
            return real_spawn(job, command, **kwargs)
        with patch("authorized_launch_simulation.popen_in_job", side_effect=wrong_identity):
            with self.assertRaisesRegex(RuntimeError, "exited"):
                simulate_start(self.root, "real_one", token, 3)

    def test_other_project_cannot_use_authorization(self):
        for folder in ("projects/real_two", "workspace/real_two"):
            (self.root / folder).mkdir(parents=True)
        for name in ("objective.md", "master_plan.md"):
            (self.root / "projects/real_two" / name).write_text("second project", encoding="utf-8")
        token = self.grant()
        with patch("authorized_launch_simulation.popen_in_job") as spawn:
            with self.assertRaises(RuntimeError):
                simulate_start(self.root, "real_two", token, 3)
            spawn.assert_not_called()

    def test_timeout_closes_job_and_keeps_token_used(self):
        token = self.grant()
        class FakeJob:
            closed = False
            def close(self):
                self.closed = True
        class HungProcess:
            def communicate(self, **kwargs):
                raise subprocess.TimeoutExpired("simulated_child", kwargs["timeout"])
            def poll(self):
                return None
            def wait(self, **kwargs):
                return 1
        job = FakeJob()
        with patch("authorized_launch_simulation.WindowsJob", return_value=job), \
                patch("authorized_launch_simulation.popen_in_job", return_value=HungProcess()):
            with self.assertRaises(subprocess.TimeoutExpired):
                simulate_start(self.root, "real_one", token, 3, timeout=0.01)
        self.assertTrue(job.closed)
        self.assertEqual(inspect(self.root, "real_one", self.manager)["status"], "used")

    def test_main_direct_codex_rejected_with_fake_launch_id_and_opt_in(self):
        command = [sys.executable, str(Path(__file__).resolve().parent / "main.py"),
                   "--mode", "codex", "--project", "real_one",
                   "--launch-id", "20261122_010101_000001"]
        env = {**os.environ, "DUAL_AGENT_ALLOW_CODEX": "1", "DUAL_AGENT_TEST_MODE": "mock-only"}
        result = subprocess.run(command, cwd=self.root, env=env, capture_output=True,
                                text=True, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("disabled", result.stderr + result.stdout)


if __name__ == "__main__":
    unittest.main()
