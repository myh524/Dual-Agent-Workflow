"""Loopback dashboard and single-project HTTP control API."""
import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from process_manager import ProcessManager
from usage_tracker import UsageTracker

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
    config = read_json(root / "config" / "config.json", {})
    public_config = {
        role: {name: config.get(role, {}).get(name)
               for name in ("model", "reasoning_effort")}
        for role in ("reviewer", "executor")
    }
    return {"project": project,
            "state": redact(read_json(runtime / "state.json", {})),
            "config": public_config,
            "usage": UsageTracker(runtime).collect(),
            "events": read_events(runtime / "events.jsonl")}


class DashboardHandler(BaseHTTPRequestHandler):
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
                self.send_json(self.server.manager.status(self.server.project))
            elif path == "/api/logs":
                runtime = self.server.manager.runtime_dir(self.server.project)
                self.send_json({"project": self.server.project,
                                "events": read_events(runtime / "events.jsonl")})
            elif path == "/api/dashboard":
                self.send_json(build_dashboard(self.server.project, self.server.root))
            else:
                self.error_json(404, "not_found", "Unknown route")
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            self.error_json(500, "internal_error", "Could not read project data")

    def do_POST(self):
        if not self.local_request(mutation=True):
            return
        path = urlsplit(self.path).path
        if path not in {"/api/start", "/api/resume", "/api/pause", "/api/stop"}:
            self.error_json(404, "not_found", "Unknown route")
            return
        if path == "/api/stop":
            self.error_json(501, "not_implemented", "Safe single-project stop is unavailable")
            return
        try:
            data = self.request_body()
            if path == "/api/pause":
                if data:
                    raise ValueError("Pause does not accept parameters")
                result = self.server.manager.request_pause(self.server.project)
            else:
                if set(data) - {"mode", "max_rounds"}:
                    raise ValueError("Unknown parameter")
                mode = data.get("mode")
                if mode not in {"mock", "codex"}:
                    raise ValueError("Explicit mode must be mock or codex")
                rounds = data.get("max_rounds", 10)
                if type(rounds) is not int or not 1 <= rounds <= 100:
                    raise ValueError("max_rounds must be an integer from 1 to 100")
                result = self.server.manager.start(
                    self.server.project, mode=mode, max_rounds=rounds,
                    resume=path == "/api/resume")
                result = {"project": result["project"], "pid": result["pid"]}
            self.send_json(result, 202)
        except ValueError as exc:
            self.error_json(400, "bad_request", str(exc))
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
