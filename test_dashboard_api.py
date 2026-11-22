"""HTTP boundary tests; no Codex Agent or model calls."""

import http.client
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch

from dashboard_server import build_dashboard, create_server
from process_manager import ProcessManager
from state_manager import StateManager
from workflow_lock import WorkflowLock


class FakeManager:
    def __init__(self):
        self.calls = []

    def status(self, project):
        return {"project": project, "managed_running": False,
                "saved_status": "not_started"}

    def runtime_dir(self, project):
        return Path("nonexistent-api-test-runtime") / project

    def start(self, project, mode, max_rounds, resume=False):
        self.calls.append((project, mode, max_rounds, resume))
        return {"project": project, "pid": 123}

    def request_pause(self, project):
        raise RuntimeError("No managed process is running")


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.manager = FakeManager()
        self.server = create_server("process_test_api", 0, manager=self.manager)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port)
        payload = None if body is None else json.dumps(body)
        connection.request(method, path, payload, headers or {})
        response = connection.getresponse()
        data = response.read()
        result = response.status, dict(response.getheaders()), json.loads(data)
        connection.close()
        return result

    def test_health_status_and_empty_logs(self):
        self.assertEqual(self.request("GET", "/api/health")[0], 200)
        self.assertEqual(self.request("GET", "/api/status")[2]["project"], "process_test_api")
        self.assertEqual(self.request("GET", "/api/logs")[2]["events"], [])

    def test_explicit_mock_start_and_resume(self):
        headers = {"Content-Type": "application/json"}
        self.assertEqual(self.request("POST", "/api/start", {"mode": "mock", "max_rounds": 3}, headers)[0], 202)
        self.assertEqual(self.request("POST", "/api/resume", {"mode": "mock", "max_rounds": 4}, headers)[0], 202)
        self.assertEqual(self.manager.calls, [("process_test_api", "mock", 3, False),
                                              ("process_test_api", "mock", 4, True)])

    def test_rejects_unsafe_requests(self):
        headers = {"Content-Type": "application/json"}
        self.assertEqual(self.request("POST", "/api/start", {"mode": "mock", "project": "../x"}, headers)[0], 400)
        self.assertEqual(self.request("POST", "/api/start", {"mode": "mock", "max_rounds": True}, headers)[0], 400)
        self.assertEqual(self.request("POST", "/api/start", {}, headers)[0], 400)
        self.assertEqual(self.request("POST", "/api/start", {"mode": "mock"},
                                      {**headers, "Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.request("POST", "/api/start", {"mode": "mock"},
                                      {**headers, "Origin": "http://127.0.0.1:bad"})[0], 403)
        self.assertEqual(self.request("POST", "/api/start", {"mode": "mock"},
                                      {**headers, "Host": "evil.example"})[0], 403)
        self.assertEqual(self.manager.calls, [])

    def test_conflict_and_unsupported_stop(self):
        self.assertEqual(self.request("POST", "/api/pause", {}, {"Content-Type": "application/json"})[0], 409)
        self.assertEqual(self.request("POST", "/api/stop", {}, {"Content-Type": "application/json"})[0], 501)
        self.assertEqual(self.request("GET", "/api/nope")[0], 404)

    def test_invalid_project_rejected_before_server(self):
        with self.assertRaises(ValueError):
            create_server("../unsafe", 0)

    def test_dashboard_retains_fields_without_config_credentials(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "config").mkdir()
            (root / "config" / "config.json").write_text(json.dumps({
                "reviewer": {"model": "example", "reasoning_effort": "low",
                             "apiKey": "hidden"},
                "executor": {"model": "example", "reasoning_effort": "low"},
                "private_note": "hidden"
            }), encoding="utf-8")
            data = build_dashboard("process_test_api", root)
            self.assertEqual(data["config"]["reviewer"]["model"], "example")
            self.assertNotIn("apiKey", data["config"]["reviewer"])
            self.assertNotIn("private_note", data["config"])

    def test_mock_start_reaches_saved_state_and_events(self):
        project = "process_test_api_" + uuid4().hex[:12]
        manager = ProcessManager(Path(__file__).resolve().parent)
        server = create_server(project, 0, manager=manager)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port)
            connection.request("POST", "/api/start", json.dumps({"mode": "mock", "max_rounds": 3}),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            result = json.loads(response.read())
            connection.close()
            self.assertEqual(response.status, 202, result)
            self.assertEqual(result["status"], "starting")
            self.assertRegex(result["launch_id"], r"^\d{8}_\d{6}_\d{6}$")
            for _ in range(100):
                status = manager.status(project)
                if not status["managed_running"]:
                    break
                time.sleep(.1)
            self.assertEqual(status["saved_status"], "completed")
            self.assertTrue((manager.runtime_dir(project) / "events.jsonl").is_file())
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            manager.close()

    def test_external_workflow_lock_blocks_start(self):
        project = "process_test_api_" + uuid4().hex[:12]
        manager = ProcessManager(Path(__file__).resolve().parent)
        with WorkflowLock(manager.runtime_dir(project)):
            with self.assertRaises(RuntimeError):
                manager.start(project, mode="mock", max_rounds=1)

    def test_state_save_retries_transient_windows_file_contention(self):
        with tempfile.TemporaryDirectory() as temp:
            state = StateManager(temp)
            original_replace = __import__("os").replace
            attempts = 0

            def replace_once_locked(source, target):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise PermissionError(5, "file briefly open")
                return original_replace(source, target)

            with patch("state_manager.os.replace", side_effect=replace_once_locked):
                state.save({"status": "completed"})
            self.assertEqual(state.load()["status"], "completed")
            self.assertEqual(attempts, 2)

    def test_status_retries_transient_state_read_contention(self):
        with tempfile.TemporaryDirectory() as temp:
            manager = ProcessManager(temp)
            runtime = manager.runtime_dir("process_test_read")
            runtime.mkdir(parents=True)
            state_file = runtime / "state.json"
            state_file.write_text('{"status":"completed"}', encoding="utf-8")
            original = Path.read_text
            attempts = 0

            def read_once_locked(path, *args, **kwargs):
                nonlocal attempts
                if path == state_file:
                    attempts += 1
                    if attempts == 1:
                        raise PermissionError(13, "file briefly locked")
                return original(path, *args, **kwargs)

            with patch.object(Path, "read_text", read_once_locked):
                self.assertEqual(manager.status("process_test_read")["saved_status"], "completed")
            self.assertEqual(attempts, 2)


if __name__ == "__main__":
    unittest.main()
