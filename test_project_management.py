"""Project management never invokes Codex."""
import http.client
import json
import os
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path

from dashboard_server import create_server
from process_manager import ProcessManager
from workflow_lock import WorkflowLock


class ProjectManagementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "config").mkdir()
        (self.root / "config" / "config.json").write_text(json.dumps({
            "reviewer": {"model": "base-r", "reasoning_effort": "high"},
            "executor": {"model": "base-e", "reasoning_effort": "medium"}
        }), encoding="utf-8")
        self.manager = ProcessManager(self.root)
        self.server = create_server("process_test_default", 0, root=self.root, manager=self.manager)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        payload = json.dumps(body) if body is not None else None
        request_headers = {"Content-Type": "application/json"} if body is not None else {}
        request_headers.update(headers or {})
        conn.request(method, path, payload, request_headers)
        response = conn.getresponse()
        result = response.status, json.loads(response.read())
        conn.close()
        return result

    def test_create_list_select_without_exposing_objective(self):
        self.assertEqual(self.request("POST", "/api/projects", {"name": "process_test_new"})[0], 201)
        (self.root / "projects" / "process_test_new" / "objective.md").write_text("SECRET", encoding="utf-8")
        listing = self.request("GET", "/api/projects")[1]
        self.assertIn("process_test_new", listing["projects"])
        self.assertNotIn("SECRET", json.dumps(listing))
        self.assertEqual(self.request("GET", "/api/status?project=process_test_new")[1]["project"], "process_test_new")
        self.assertEqual(self.request("GET", "/api/status?project=missing")[0], 404)
        self.assertEqual(self.request("POST", "/api/projects", {"name": "../bad"})[0], 400)
        self.assertEqual(self.request("POST", "/api/projects", {"name": "process_test_new"})[0], 409)

    def test_role_settings_validate_revision_and_persist(self):
        self.request("POST", "/api/projects", {"name": "process_test_new"})
        initial = self.request("GET", "/api/settings?project=process_test_new")[1]
        self.assertEqual(initial["roles"]["reviewer"]["model"], "base-r")
        roles = {"reviewer": {"model": "gpt-6.1-sol", "reasoning_effort": "high"},
                 "executor": {"model": "gpt-6.2-sol", "reasoning_effort": "medium"}}
        body = {"project": "process_test_new", "revision": initial["revision"], "roles": roles}
        self.assertEqual(self.request("POST", "/api/settings", body)[0], 200)
        self.assertEqual(self.request("POST", "/api/settings", body)[0], 409)
        self.assertEqual(self.request("GET", "/api/settings?project=process_test_new")[1]["roles"], roles)
        self.assertEqual(json.loads((self.root / "config" / "config.json").read_text())["reviewer"]["model"], "base-r")
        bad = {**body, "revision": self.request("GET", "/api/settings?project=process_test_new")[1]["revision"]}
        bad["roles"] = {**roles, "executor": {"model": "bad;command", "reasoning_effort": "high"}}
        self.assertEqual(self.request("POST", "/api/settings", bad)[0], 400)
        bad["roles"] = {**roles, "executor": {"model": "safe", "reasoning_effort": ["high"]}}
        self.assertEqual(self.request("POST", "/api/settings", bad)[0], 400)

    def test_running_and_cross_origin_edits_rejected(self):
        self.request("POST", "/api/projects", {"name": "process_test_new"})
        initial = self.request("GET", "/api/settings?project=process_test_new")[1]
        body = {"project": "process_test_new", "revision": initial["revision"], "roles": initial["roles"]}
        self.assertEqual(self.request("POST", "/api/settings", body,
                                      {"Origin": "http://evil.example"})[0], 403)
        self.manager.processes["process_test_default"] = type("Running", (), {"poll": lambda self: None, "pid": 123})()
        self.assertEqual(self.request("POST", "/api/settings", body)[0], 409)

    def test_parallel_edits_only_one_wins(self):
        self.request("POST", "/api/projects", {"name": "process_test_new"})
        initial = self.request("GET", "/api/settings?project=process_test_new")[1]
        body = {"project": "process_test_new", "revision": initial["revision"], "roles": initial["roles"]}
        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(lambda _: self.request("POST", "/api/settings", body)[0], range(2)))
        self.assertEqual(sorted(statuses), [200, 409])

    def test_other_dashboard_launch_gate_blocks_save(self):
        self.request("POST", "/api/projects", {"name": "process_test_new"})
        initial = self.request("GET", "/api/settings?project=process_test_new")[1]
        body = {"project": "process_test_new", "revision": initial["revision"], "roles": initial["roles"]}
        with WorkflowLock(self.root / "config" / "settings_control"):
            self.assertEqual(self.request("POST", "/api/settings", body)[0], 409)
        self.assertEqual(self.request("POST", "/api/settings", body)[0], 200)

    def test_separate_process_launch_gate_blocks_save_and_start(self):
        self.request("POST", "/api/projects", {"name": "process_test_new"})
        initial = self.request("GET", "/api/settings?project=process_test_new")[1]
        body = {"project": "process_test_new", "revision": initial["revision"], "roles": initial["roles"]}
        code = ("import sys; from pathlib import Path; from workflow_lock import WorkflowLock; "
                "lock=WorkflowLock(Path(sys.argv[1])/'config'/'settings_control'); "
                "lock.acquire(); print('READY', flush=True); sys.stdin.read(1); lock.release()")
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
        holder = subprocess.Popen([sys.executable, "-c", code, str(self.root)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=env)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "READY")
            self.assertEqual(self.request("POST", "/api/settings", body)[0], 409)
            with self.assertRaisesRegex(RuntimeError, "in progress"):
                self.manager.start("process_test_new", mode="mock")
        finally:
            holder.stdin.write("x")
            holder.stdin.flush()
            holder.wait(timeout=5)
            holder.stdin.close()
            holder.stdout.close()
            holder.stderr.close()

    def test_dashboard_omits_objective_and_event_data(self):
        self.request("POST", "/api/projects", {"name": "process_test_new"})
        runtime = self.root / "runtime" / "process_test_new"
        runtime.mkdir(parents=True)
        (runtime / "state.json").write_text(json.dumps({"status": "paused", "round": 1,
            "current_task": {"objective": "SECRET-OBJECTIVE"}}), encoding="utf-8")
        (runtime / "events.jsonl").write_text(json.dumps({"timestamp":"now", "event":"TASK_ASSIGNED",
            "data":{"objective":"SECRET-EVENT"}}) + "\n", encoding="utf-8")
        dashboard = self.request("GET", "/api/dashboard?project=process_test_new")[1]
        logs = self.request("GET", "/api/logs?project=process_test_new")[1]
        self.assertEqual(dashboard["state"]["status"], "paused")
        self.assertNotIn("SECRET", json.dumps(dashboard) + json.dumps(logs))

    def test_empty_real_project_cannot_start_codex(self):
        self.request("POST", "/api/projects", {"name": "real_empty"})
        metadata = self.root / "projects" / "real_empty"
        (metadata / "objective.md").write_text("", encoding="utf-8")
        (metadata / "master_plan.md").write_text("", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.manager.start("real_empty", mode="codex", max_rounds=1)


if __name__ == "__main__":
    unittest.main()
