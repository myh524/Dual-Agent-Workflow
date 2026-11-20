import argparse
import json

from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from usage_tracker import UsageTracker


ROOT = Path(__file__).resolve().parent


def read_json(path, default=None):

    if not path.is_file():
        return default

    return json.loads(
        path.read_text(encoding="utf-8-sig")
    )


def read_events(path):

    events = []

    if not path.is_file():
        return events

    with path.open(
        "r",
        encoding="utf-8-sig",
        errors="replace"
    ) as file:

        for line in file:

            try:
                events.append(json.loads(line))

            except json.JSONDecodeError:
                continue

    return events[-50:]


def build_dashboard(project):

    runtime = ROOT / "runtime" / project

    state = read_json(
        runtime / "state.json",
        {}
    )

    config = read_json(
        ROOT / "config" / "config.json",
        {}
    )

    usage = UsageTracker(runtime).collect()

    events = read_events(
        runtime / "events.jsonl"
    )

    return {
        "project": project,
        "state": state,
        "config": config,
        "usage": usage,
        "events": events
    }


class DashboardHandler(BaseHTTPRequestHandler):

    def send_bytes(self, body, content_type, status=200):

        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()

        self.wfile.write(body)

    def do_GET(self):

        path = self.path.split("?", 1)[0]

        if path == "/":

            page = ROOT / "dashboard" / "index.html"

            self.send_bytes(
                page.read_bytes(),
                "text/html; charset=utf-8"
            )

        elif path == "/api/dashboard":

            try:

                data = build_dashboard(
                    self.server.project
                )

                body = json.dumps(
                    data,
                    ensure_ascii=False
                ).encode("utf-8")

                self.send_bytes(
                    body,
                    "application/json; charset=utf-8"
                )

            except Exception as exc:

                body = json.dumps({
                    "error": str(exc)
                }).encode("utf-8")

                self.send_bytes(
                    body,
                    "application/json; charset=utf-8",
                    500
                )

        else:
            self.send_error(404)


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--project",
        default="codex_demo"
    )

    parser.add_argument(
        "--port",
        type=int,
        default=8765
    )

    args = parser.parse_args()

    if not args.project or not all(
        c.isalnum() or c in "-_"
        for c in args.project
    ):
        parser.error("Invalid project name")

    server = ThreadingHTTPServer(
        ("127.0.0.1", args.port),
        DashboardHandler
    )

    server.project = args.project

    print("=" * 55)
    print("DUAL AGENT CONTROL CENTER")
    print("Project:", args.project)
    print(f"URL: http://127.0.0.1:{args.port}")
    print("Press Ctrl+C to stop.")
    print("=" * 55)

    try:
        server.serve_forever()

    except KeyboardInterrupt:
        pass

    finally:
        server.server_close()


if __name__ == "__main__":
    main()