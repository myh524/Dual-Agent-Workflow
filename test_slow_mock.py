"""Slow Mock controls never invoke a real Codex agent."""
import http.client
import json
import math
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from dashboard_server import create_server
from mock_runner import MockRunner
from process_manager import ProcessManager


class SlowMockTests(unittest.TestCase):
    def test_default_mock_is_fast_and_explicit_delay_is_per_call(self):
        with patch("mock_runner.time.sleep") as sleep:
            runner = MockRunner(Path(__file__).parent / "workspace" / "process_test_delay_unit")
            runner.reviewer({"latest_report": None})
            self.assertEqual(sleep.call_count, 0)
            slow = MockRunner(runner.workspace, delay_seconds=.25)
            slow.reviewer({"latest_report": None})
            self.assertEqual(sleep.call_args.args, (.25,))

    def test_manager_rejects_invalid_delays_and_codex_delay(self):
        manager = ProcessManager(Path(__file__).resolve().parent)
        project = "process_test_invalid_" + uuid4().hex[:8]
        for value in (-1, 31, True, "5", math.nan, math.inf):
            with self.subTest(value=value), self.assertRaises(ValueError):
                manager.start(project, mode="mock", mock_delay_seconds=value)
        with self.assertRaises(ValueError):
            manager.start(project, mode="codex", mock_delay_seconds=5)
        with self.assertRaises(ValueError):
            manager.start("codex_demo", mode="mock", mock_delay_seconds=5)

    def test_http_rejects_malformed_delay_before_start(self):
        import threading
        from unittest.mock import Mock
        manager = Mock()
        server = create_server("process_test_invalid", 0, manager=manager)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for delay in (-1, 31, True, "5", float("nan"), float("inf")):
                with self.subTest(delay=delay):
                    conn = http.client.HTTPConnection("127.0.0.1", server.server_port)
                    conn.request("POST", "/api/start", json.dumps({
                        "mode": "mock", "mock_delay_seconds": delay
                    }), {"Content-Type": "application/json"})
                    response = conn.getresponse()
                    response.read()
                    self.assertEqual(response.status, 400)
                    conn.close()
            manager.start.assert_not_called()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_http_pause_resume_from_inflight_reviewer(self):
        import threading
        project = "process_test_slow_" + uuid4().hex[:12]
        manager = ProcessManager(Path(__file__).resolve().parent)
        server = create_server(project, 0, manager=manager)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def request(method, path, body=None):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {"Content-Type": "application/json"} if body is not None else {})
            response = conn.getresponse()
            result = response.status, json.loads(response.read())
            conn.close()
            return result

        def until(predicate, seconds=15):
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                status = request("GET", "/api/status")[1]
                if predicate(status):
                    return status
                time.sleep(.03)
            self.fail(f"Timed out; last status: {status}")

        try:
            body = {"mode": "mock", "max_rounds": 5, "mock_delay_seconds": .3}
            self.assertEqual(request("POST", "/api/start", body)[0], 202)
            self.assertEqual(request("POST", "/api/start", body)[0], 409)
            until(lambda s: s["managed_running"] and s["saved_status"] == "running"
                  and s["phase"] == "review")
            self.assertEqual(request("POST", "/api/pause", {})[0], 202)
            self.assertEqual(request("POST", "/api/pause", {})[0], 409)
            paused = until(lambda s: not s["managed_running"] and s["saved_status"] == "paused")
            self.assertEqual(paused["phase"], "execute")
            self.assertEqual(paused["round"], 0)
            self.assertEqual(request("POST", "/api/resume", body)[0], 202)
            self.assertEqual(request("POST", "/api/resume", body)[0], 409)
            finished = until(lambda s: not s["managed_running"] and s["saved_status"] == "completed")
            self.assertFalse(finished["pause_requested"])
            state = manager.read_state(project)
            self.assertEqual(state["attempts"], {"TASK-001": 2, "TASK-002": 1})
            self.assertEqual(len([entry for entry in state["history"] if entry["type"] == "report"]), 3)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
            manager.close()


if __name__ == "__main__":
    unittest.main()
