"""Loopback dashboard and single-project HTTP control API."""
import argparse
import json
import math
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs

from process_manager import ProcessManager
from project_store import catalog, create_project, read_settings, save_settings, validate_name
from usage_tracker import UsageTracker
from workflow_lock import WorkflowLock, WorkflowLockedError
from preflight import dry_run
from run_authorization import issue, inspect as inspect_authorization, revoke, invalidate

ROOT = Path(__file__).resolve().parent
PROJECT_RE = re.compile(r"[A-Za-z0-9_-]+\Z")


def validate_project(project):
    if not isinstance(project, str) or not PROJECT_RE.fullmatch(project):
        raise ValueError("Invalid project name")
    return project


def read_json(path, default=None):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.is_file() else default


def redact(value):
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()
                if not any(word in key.lower().replace("_", "") for word in
                           ("secret", "password", "credential", "apikey",
                            "accesstoken", "authtoken", "private"))}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


def read_events(path):
    events = []
    if path.is_file():
        with path.open("r", encoding="utf-8-sig", errors="replace") as file:
            for line in file:
                try:
                    events.append(redact(json.loads(line)))
                except json.JSONDecodeError:
                    continue
    return events[-50:]


def build_dashboard(project, root=ROOT):
    runtime = root / "runtime" / validate_project(project)
    public_config = read_settings(root, project)["roles"]
    state = read_json(runtime / "state.json", {})
    public_state = {key: state.get(key) for key in
                    ("status", "phase", "round", "updated_at", "reviewer_thread_id", "executor_thread_id")}
    public_state["current_task"] = {"task_id": (state.get("current_task") or {}).get("task_id")}
    public_state["latest_review"] = {"decision": (state.get("latest_review") or {}).get("decision")}
    public_state["latest_report"] = {"status": (state.get("latest_report") or {}).get("status")}
    return {"project": project,
            "state": public_state,
            "config": public_config,
            "usage": UsageTracker(runtime).collect(),
            "events": safe_events(runtime / "events.jsonl")}


def safe_events(path):
    return [{"timestamp": event.get("timestamp"), "event": event.get("event"), "data": {}}
            for event in read_events(path)]


class DashboardHandler(BaseHTTPRequestHandler):
    def selected_project(self, allow_rounds=False):
        values = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        allowed = {"project", "max_rounds"} if allow_rounds else {"project"}
        if set(values) - allowed or any(len(items) != 1 for items in values.values()):
            raise ValueError("Invalid query")
        project = validate_name(values["project"][0]) if "project" in values else self.server.project
        if project != self.server.project and project not in catalog(self.server.root):
            raise FileNotFoundError("Unknown project")
        return project

    def requested_rounds(self):
        values = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
        if "max_rounds" not in values:
            return None
        value = values["max_rounds"][0]
        if not value.isdecimal() or not 1 <= int(value) <= 100:
            raise ValueError("max_rounds must be an integer from 1 to 100")
        return int(value)

    def settings_idle(self):
        manager = self.server.manager
        for process in getattr(manager, "processes", {}).values():
            if process.poll() is None:
                raise RuntimeError("Settings cannot change while a managed project is running")
        runtime = self.server.root / "runtime"
        if runtime.is_dir():
            for item in runtime.iterdir():
                if item.is_dir() and not item.is_symlink() and PROJECT_RE.fullmatch(item.name):
                    try:
                        with WorkflowLock(item):
                            pass
                    except WorkflowLockedError as exc:
                        raise RuntimeError("Settings cannot change while a workflow is running") from exc

    def send_bytes(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, status=200):
        self.send_bytes(json.dumps(data, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", status)

    def error_json(self, status, code, message):
        self.send_json({"error": {"code": code, "message": message}}, status)

    def local_request(self, mutation=False):
        host = self.headers.get("Host", "")
        parsed_host = host.split(":", 1)[0] if not host.startswith("[") else host.split("]", 1)[0] + "]"
        if parsed_host.lower() not in {"127.0.0.1", "localhost", "[::1]"}:
            self.error_json(403, "forbidden", "Local host required")
            return False
        if mutation and self.headers.get("Origin"):
            try:
                origin = urlsplit(self.headers["Origin"])
                valid_origin = (origin.scheme == "http" and origin.hostname in
                                {"127.0.0.1", "localhost", "::1"} and
                                origin.port == self.server.server_port)
            except ValueError:
                valid_origin = False
            if not valid_origin:
                self.error_json(403, "forbidden", "Local origin required")
                return False
        return True

    def request_body(self):
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise ValueError("Content-Type must be application/json")
        length = self.headers.get("Content-Length")
        if length is None or not length.isdecimal() or int(length) > 4096:
            raise ValueError("JSON body is missing or too large")
        try:
            data = json.loads(self.rfile.read(int(length)))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Invalid JSON body") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object")
        return data

    def do_GET(self):
        if not self.local_request():
            return
        path = urlsplit(self.path).path
        try:
            if path == "/":
                self.send_bytes((self.server.root / "dashboard" / "index.html").read_bytes(),
                                "text/html; charset=utf-8")
            elif path == "/api/health":
                self.send_json({"status": "ok"})
            elif path == "/api/status":
                self.send_json(self.server.manager.status(self.selected_project()))
            elif path == "/api/logs":
                project = self.selected_project()
                runtime = self.server.manager.runtime_dir(project)
                self.send_json({"project": project,
                                "events": safe_events(runtime / "events.jsonl")})
            elif path == "/api/dashboard":
                self.send_json(build_dashboard(self.selected_project(), self.server.root))
            elif path == "/api/projects":
                self.send_json({"projects": catalog(self.server.root), "selected": self.server.project})
            elif path == "/api/settings":
                self.send_json(read_settings(self.server.root, self.selected_project()))
            elif path == "/api/dry-run":
                project = self.selected_project(allow_rounds=True)
                with WorkflowLock(self.server.root / "config" / "settings_control"):
                    result = dry_run(self.server.root, project, self.server.manager,
                                     max_rounds=self.requested_rounds())
                self.send_json(result)
            elif path == "/api/authorization":
                self.send_json(inspect_authorization(self.server.root, self.selected_project(), self.server.manager))
            else:
                self.error_json(404, "not_found", "Unknown route")
        except FileNotFoundError:
            self.error_json(404, "not_found", "Unknown project")
        except ValueError as exc:
            self.error_json(400, "bad_request", str(exc))
        except WorkflowLockedError:
            self.error_json(409, "conflict", "A launch or settings change is in progress")
        except (OSError, KeyError, json.JSONDecodeError):
            self.error_json(500, "internal_error", "Could not read project data")

    def do_POST(self):
        if not self.local_request(mutation=True):
            return
        path = urlsplit(self.path).path
        if path not in {"/api/start", "/api/resume", "/api/pause", "/api/stop", "/api/projects", "/api/settings", "/api/authorization", "/api/authorization/revoke"}:
            self.error_json(404, "not_found", "Unknown route")
            return
        if path == "/api/stop":
            self.error_json(501, "not_implemented", "Safe single-project stop is unavailable")
            return
        try:
            data = self.request_body()
            if path == "/api/projects":
                if set(data) != {"name"}:
                    raise ValueError("Only name is accepted")
                self.send_json(create_project(self.server.root, data["name"]), 201)
                return
            if path == "/api/authorization":
                if set(data) not in ({"project", "fingerprint"},
                                     {"project", "fingerprint", "max_rounds"}):
                    raise ValueError("Project and Dry Run fingerprint are required")
                project = validate_name(data["project"])
                self.send_json(issue(self.server.root, project, data["fingerprint"], self.server.manager,
                                     max_rounds=data.get("max_rounds")), 201)
                return
            if path == "/api/authorization/revoke":
                if set(data) != {"project"}:
                    raise ValueError("Only project is accepted")
                self.send_json(revoke(self.server.root, validate_name(data["project"])))
                return
            if path == "/api/settings":
                if set(data) != {"project", "revision", "roles"}:
                    raise ValueError("Project, revision and roles are required")
                project = validate_name(data["project"])
                if not isinstance(data["revision"], str):
                    raise ValueError("Invalid revision")
                with self.server.manager.lock:
                    with WorkflowLock(self.server.root / "config" / "settings_control"):
                        self.settings_idle()
                        result = save_settings(self.server.root, project, data["roles"], data["revision"])
                        invalidate(self.server.root, project)
                self.send_json(result)
                return
            project = validate_name(data.pop("project", self.server.project))
            if project != self.server.project and project not in catalog(self.server.root):
                raise FileNotFoundError("Unknown project")
            if path == "/api/pause":
                if data:
                    raise ValueError("Pause does not accept parameters")
                result = self.server.manager.request_pause(project)
            else:
                if set(data) - {"mode", "max_rounds", "mock_delay_seconds", "authorization_token"}:
                    raise ValueError("Unknown parameter")
                mode = data.get("mode")
                if mode not in {"mock", "codex"}:
                    raise ValueError("Explicit mode must be mock or codex")
                if mode == "codex" and "max_rounds" not in data:
                    raise ValueError("Real start requires explicit max_rounds")
                rounds = data.get("max_rounds", 10)
                if type(rounds) is not int or not 1 <= rounds <= 100:
                    raise ValueError("max_rounds must be an integer from 1 to 100")
                delay = data.get("mock_delay_seconds", 0)
                if (type(delay) not in (int, float) or not math.isfinite(delay) or
                        not 0 <= delay <= 30 or (mode != "mock" and delay != 0)):
                    raise ValueError("mock_delay_seconds requires Mock mode and a number from 0 to 30")
                options = {"mock_delay_seconds": delay} if "mock_delay_seconds" in data else {}
                if mode == "codex":
                    options["authorization_token"] = data.get("authorization_token")
                elif "authorization_token" in data:
                    raise ValueError("Mock mode does not accept authorization")
                result = self.server.manager.start(
                    project, mode=mode, max_rounds=rounds,
                    resume=path == "/api/resume", **options)
                result = {"project": result["project"], "pid": result["pid"],
                          "launch_id": result.get("launch_id"), "status": "starting"}
            self.send_json(result, 202)
        except ValueError as exc:
            self.error_json(400, "bad_request", str(exc))
        except FileNotFoundError:
            self.error_json(404, "not_found", "Unknown project")
        except FileExistsError:
            self.error_json(409, "conflict", "Project already exists")
        except WorkflowLockedError:
            self.error_json(409, "conflict", "Settings are being updated")
        except RuntimeError as exc:
            self.error_json(409, "conflict", str(exc))
        except OSError:
            self.error_json(500, "internal_error", "Could not control project")


def create_server(project, port=8765, root=ROOT, manager=None):
    validate_project(project)
    server = ThreadingHTTPServer(("127.0.0.1", port), DashboardHandler)
    server.project = project
    server.root = Path(root)
    server.manager = manager if manager is not None else ProcessManager(root)
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", default="codex_demo")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    try:
        server = create_server(args.project, args.port)
    except ValueError as exc:
        parser.error(str(exc))
    print(f"Dashboard: http://127.0.0.1:{server.server_port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
