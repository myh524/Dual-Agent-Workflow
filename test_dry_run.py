"""Dry run and authorization tests never spawn Codex."""
import json
import http.client
import contextlib
import io
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from preflight import dry_run
from run_authorization import issue, inspect, revoke, consume
from process_manager import ProcessManager
from dashboard_server import create_server
import main


class DryRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for folder in ("config", "projects/real_one", "workspace/real_one", "agents", "schemas"):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        (self.root / "config/config.json").write_text(json.dumps({
            "mode": "mock", "max_rounds": 5, "max_revisions_per_task": 2,
            "agent_timeout_seconds": 1200, "max_network_retries": 2,
            "stop_on_usage_limit": True, "pause_on_human_approval": True,
            "auto_purchase_credits": False,
            "reviewer": {"model": "r-model", "reasoning_effort": "high", "sandbox": "read-only",
                         "role_file": "agents/reviewer.md", "schema_file": "schemas/review.schema.json"},
            "executor": {"model": "e-model", "reasoning_effort": "medium", "sandbox": "workspace-write",
                         "role_file": "agents/executor.md", "schema_file": "schemas/report.schema.json"}
        }), encoding="utf-8")
        for name in ("objective.md", "master_plan.md"):
            (self.root / "projects/real_one" / name).write_text("safe content", encoding="utf-8")
        for name in ("reviewer", "executor"):
            (self.root / "agents" / f"{name}.md").write_text("role", encoding="utf-8")
        for name in ("review", "report"):
            (self.root / "schemas" / f"{name}.schema.json").write_text("{}", encoding="utf-8")
        (self.root / "workspace/real_one/app.py").write_text("print(1)", encoding="utf-8")

    def test_read_only_dry_run_checks_project_without_codex(self):
        with patch("process_manager.popen_in_job") as spawn:
            result = dry_run(self.root, "real_one", ProcessManager(self.root))
            spawn.assert_not_called()
        self.assertTrue(result["ready"], result)
        self.assertEqual(len(result["fingerprint"]), 64)
        self.assertNotIn("safe content", json.dumps(result))
        self.assertFalse((self.root / "runtime").exists())

    def test_completed_project_and_unsafe_workspace_block_preflight(self):
        runtime = self.root / "runtime/real_one"
        runtime.mkdir(parents=True)
        (runtime / "state.json").write_text('{"status":"completed"}', encoding="utf-8")
        result = dry_run(self.root, "real_one", ProcessManager(self.root))
        self.assertFalse(result["ready"])
        self.assertIn("completed", json.dumps(result))
        with self.assertRaises(RuntimeError):
            issue(self.root, "real_one", result.get("fingerprint"), ProcessManager(self.root))

    def test_unsafe_global_config_blocks_preflight(self):
        path = self.root / "config/config.json"
        config = json.loads(path.read_text())
        config["auto_purchase_credits"] = True
        path.write_text(json.dumps(config), encoding="utf-8")
        with patch("process_manager.popen_in_job") as spawn:
            result = dry_run(self.root, "real_one", ProcessManager(self.root))
            spawn.assert_not_called()
        self.assertFalse(result["ready"])
        self.assertIn("auto_purchase_credits", json.dumps(result))

    def test_completed_mock_project_cannot_restart(self):
        runtime = self.root / "runtime/process_test_done"
        runtime.mkdir(parents=True)
        (runtime / "state.json").write_text('{"status":"completed"}', encoding="utf-8")
        with patch("process_manager.popen_in_job") as spawn:
            with self.assertRaisesRegex(RuntimeError, "Completed"):
                ProcessManager(self.root).start("process_test_done", mode="mock")
            spawn.assert_not_called()
        output = io.StringIO()
        with patch.object(main, "ROOT", self.root), patch.object(sys, "argv",
                ["main.py", "--mode", "mock", "--project", "process_test_done"]), \
                contextlib.redirect_stdout(output):
            self.assertEqual(main.main(), 1)
        self.assertIn("Completed", output.getvalue())
        self.assertEqual(json.loads((runtime / "state.json").read_text())["status"], "completed")

    def test_http_preflight_and_authorization_never_start_process(self):
        manager = ProcessManager(self.root)
        server = create_server("real_one", 0, root=self.root, manager=manager)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def request(method, path, body=None, headers=None):
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
            payload = json.dumps(body) if body is not None else None
            request_headers = {"Content-Type": "application/json"} if body is not None else {}
            request_headers.update(headers or {})
            connection.request(method, path, payload, request_headers)
            response = connection.getresponse()
            result = response.status, json.loads(response.read())
            connection.close()
            return result
        try:
            with patch("process_manager.popen_in_job") as spawn:
                status, report = request("GET", "/api/dry-run?project=real_one")
                self.assertEqual(status, 200)
                self.assertTrue(report["ready"])
                body = {"project": "real_one", "fingerprint": report["fingerprint"]}
                self.assertEqual(request("POST", "/api/authorization", body,
                                         {"Origin": "http://evil.example"})[0], 403)
                status, grant = request("POST", "/api/authorization", body)
                self.assertEqual(status, 201)
                self.assertIn("token", grant)
                self.assertEqual(request("GET", "/api/authorization?project=real_one")[1]["status"], "active")
                settings = request("GET", "/api/settings?project=real_one")[1]
                roles = settings["roles"]
                roles["reviewer"]["model"] = "changed-model"
                self.assertEqual(request("POST", "/api/settings", {"project": "real_one",
                    "revision": settings["revision"], "roles": roles})[0], 200)
                self.assertEqual(request("GET", "/api/authorization?project=real_one")[1]["status"], "changed")
                audit = (self.root / "runtime/real_one/authorization_audit.jsonl").read_text()
                self.assertIn("config_changed", audit)
                self.assertNotIn(grant["token"], audit)
                spawn.assert_not_called()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_http_rounds_are_bound_through_preflight_and_issue(self):
        manager = ProcessManager(self.root)
        server = create_server("real_one", 0, root=self.root, manager=manager)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def request(method, path, body=None):
                connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
                connection.request(method, path, json.dumps(body) if body is not None else None,
                                   {"Content-Type": "application/json"} if body is not None else {})
                response = connection.getresponse()
                result = response.status, json.loads(response.read())
                connection.close()
                return result
            status, report = request("GET", "/api/dry-run?project=real_one&max_rounds=3")
            self.assertEqual(status, 200)
            self.assertEqual(report["max_rounds"], 3)
            status, grant = request("POST", "/api/authorization", {
                "project": "real_one", "fingerprint": report["fingerprint"], "max_rounds": 3})
            self.assertEqual(status, 201, grant)
            self.assertEqual(grant["max_rounds"], 3)
            self.assertEqual(request("GET", "/api/authorization?project=real_one")[1]["max_rounds"], 3)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_authorization_bound_to_files_and_one_time(self):
        manager = ProcessManager(self.root)
        fingerprint = dry_run(self.root, "real_one", manager)["fingerprint"]
        grant = issue(self.root, "real_one", fingerprint, manager)
        self.assertEqual(inspect(self.root, "real_one", manager)["status"], "active")
        self.assertNotIn(grant["token"], (self.root / "runtime/real_one/authorization_audit.jsonl").read_text())
        self.assertTrue(consume(self.root, "real_one", grant["token"], manager))
        self.assertEqual(inspect(self.root, "real_one", manager)["status"], "used")
        with self.assertRaises(RuntimeError):
            consume(self.root, "real_one", grant["token"], manager)
        second = issue(self.root, "real_one", fingerprint, manager)
        (self.root / "workspace/real_one/app.py").write_text("print(2)", encoding="utf-8")
        self.assertEqual(inspect(self.root, "real_one", manager)["status"], "changed")
        (self.root / "workspace/real_one/app.py").write_text("print(1)", encoding="utf-8")
        self.assertEqual(inspect(self.root, "real_one", manager)["status"], "changed")
        with self.assertRaises(RuntimeError):
            consume(self.root, "real_one", second["token"], manager)

    def test_revoke_and_expiry(self):
        manager = ProcessManager(self.root)
        fingerprint = dry_run(self.root, "real_one", manager)["fingerprint"]
        grant = issue(self.root, "real_one", fingerprint, manager, ttl_seconds=1)
        with self.assertRaises(RuntimeError):
            consume(self.root, "real_one", "wrong-token", manager)
        self.assertIn("rejected", (self.root / "runtime/real_one/authorization_audit.jsonl").read_text())
        revoke(self.root, "real_one")
        self.assertEqual(inspect(self.root, "real_one", manager)["status"], "revoked")
        grant = issue(self.root, "real_one", fingerprint, manager, ttl_seconds=1)
        with patch("run_authorization.time.time", return_value=time.time() + 5):
            self.assertEqual(inspect(self.root, "real_one", manager)["status"], "expired")

    def test_authorization_matches_requested_rounds(self):
        manager = ProcessManager(self.root)

        report3 = dry_run(
            self.root, "real_one", manager, max_rounds=3
        )
        report10 = dry_run(
            self.root, "real_one", manager, max_rounds=10
        )

        self.assertTrue(report3["ready"])
        self.assertTrue(report10["ready"])
        self.assertNotEqual(
            report3["fingerprint"], report10["fingerprint"]
        )

        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": ""}):
            grant = issue(
                self.root,
                "real_one",
                report3["fingerprint"],
                manager,
                max_rounds=3
            )
            self.assertTrue(grant["real_launch_enabled"])

        with self.assertRaises(RuntimeError):
            consume(
                self.root, "real_one", grant["token"],
                manager, max_rounds=10
            )

        self.assertTrue(
            consume(
                self.root, "real_one", grant["token"],
                manager, max_rounds=3
            )
        )

    def test_parallel_token_consumption_has_one_winner(self):
        manager = ProcessManager(self.root)
        fingerprint = dry_run(self.root, "real_one", manager)["fingerprint"]
        token = issue(self.root, "real_one", fingerprint, manager)["token"]
        def attempt(_):
            try:
                return consume(self.root, "real_one", token, manager)
            except RuntimeError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(attempt, range(2))), [False, True])
        self.assertEqual(inspect(self.root, "real_one", manager)["status"], "used")

    def test_environment_opt_in_alone_cannot_start_real_run(self):
        manager = ProcessManager(self.root)
        with patch.dict(os.environ, {"DUAL_AGENT_ALLOW_CODEX": "1", "DUAL_AGENT_TEST_MODE": ""}), \
                patch("process_manager.popen_in_job") as spawn:
            with self.assertRaisesRegex(ValueError, "Invalid authorization token"):
                manager.start("real_one", mode="codex")
            spawn.assert_not_called()

    def test_real_start_requires_authorization_and_preserves_token_on_bad_rounds(self):
        manager = ProcessManager(self.root)
        report = dry_run(self.root, "real_one", manager, max_rounds=3)
        grant = issue(self.root, "real_one", report["fingerprint"], manager, max_rounds=3)
        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": ""}), \
                patch("process_manager.popen_in_job") as spawn:
            with self.assertRaisesRegex(RuntimeError, "max_rounds"):
                manager.start("real_one", mode="codex", max_rounds=10,
                              authorization_token=grant["token"])
            spawn.assert_not_called()
        self.assertEqual(inspect(self.root, "real_one", manager)["status"], "active")

    def test_mock_only_lock_preserves_authorization_without_spawning(self):
        manager = ProcessManager(self.root)
        report = dry_run(self.root, "real_one", manager, max_rounds=3)
        grant = issue(self.root, "real_one", report["fingerprint"], manager, max_rounds=3)
        with patch.dict(os.environ, {"DUAL_AGENT_TEST_MODE": "mock-only"}), \
                patch("process_manager.popen_in_job") as spawn:
            with self.assertRaisesRegex(RuntimeError, "disabled"):
                manager.start("real_one", mode="codex", max_rounds=3,
                              authorization_token=grant["token"])
            spawn.assert_not_called()
        self.assertEqual(inspect(self.root, "real_one", manager)["status"], "active")
        audit = (self.root / "runtime/real_one/authorization_audit.jsonl").read_text()
        self.assertNotIn("launch_failed", audit)


if __name__ == "__main__":
    unittest.main()
