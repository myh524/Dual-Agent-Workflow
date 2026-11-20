import json
import os
import time

from pathlib import Path
from datetime import datetime, timezone


def utc_now():
    return datetime.now(timezone.utc).isoformat()


class StateManager:

    def __init__(self, runtime_dir):

        self.runtime_dir = Path(runtime_dir)
        self.runtime_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        self.state_file = (
            self.runtime_dir / "state.json"
        )

        self.events_file = (
            self.runtime_dir / "events.jsonl"
        )

    def initial_state(self):

        return {
            "status": "running",
            "phase": "review",
            "round": 0,
            "current_task": None,
            "latest_report": None,
            "latest_review": None,
            "attempts": {},
            "revisions": {},
            "reviewer_thread_id": None,
            "executor_thread_id": None,
            "history": [],
            "created_at": utc_now(),
            "updated_at": utc_now()
        }

    def load(self):

        if not self.state_file.exists():

            state = self.initial_state()
            self.save(state)

            return state

        return json.loads(
            self.state_file.read_text(
                encoding="utf-8"
            )
        )

    def save(self, state):

        state["updated_at"] = utc_now()

        temp_file = self.state_file.with_suffix(
            ".tmp"
        )

        temp_file.write_text(
            json.dumps(
                state,
                ensure_ascii=False,
                indent=2
            ),
            encoding="utf-8"
        )

        # Windows can briefly deny replacement while a status reader has
        # state.json open. Keep the atomic replace and retry that contention.
        for attempt in range(20):
            try:
                os.replace(temp_file, self.state_file)
                break
            except PermissionError:
                if os.name != "nt" or attempt == 19:
                    raise
                time.sleep(0.02)

    def log(self, event, data=None):

        record = {
            "timestamp": utc_now(),
            "event": event,
            "data": data
        }

        with self.events_file.open(
            "a",
            encoding="utf-8"
        ) as file:

            file.write(
                json.dumps(
                    record,
                    ensure_ascii=False
                ) + "\n"
            )

        print(f"[{event}] {data}")
