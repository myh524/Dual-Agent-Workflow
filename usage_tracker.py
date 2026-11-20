import json
import argparse

from pathlib import Path
from datetime import datetime, timezone


ROOT = Path(__file__).resolve().parent


TOKEN_FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens"
)


class UsageTracker:

    def __init__(self, runtime_dir):

        self.runtime = Path(runtime_dir)

    def empty_usage(self):

        return {
            "calls": 0,
            "completed_turns": 0,
            "failed_turns": 0,
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "cache_write_input_tokens": 0,
            "output_tokens": 0,
            "reasoning_output_tokens": 0,
            "uncached_input_tokens": 0,
            "total_tokens": 0,
            "usage_limit_events": 0
        }

    def read_log(self, path, role):

        record = self.empty_usage()

        record["role"] = role
        record["file"] = path.name
        record["calls"] = 1
        record["thread_id"] = None

        record["status"] = "incomplete"

        limit_detected = False

        with path.open(
            "r",
            encoding="utf-8-sig",
            errors="replace"
        ) as file:

            for line in file:

                try:
                    event = json.loads(line)

                except json.JSONDecodeError:

                    # Ignore an incomplete log line.
                    continue

                event_type = event.get("type")

                if event_type == "thread.started":

                    record["thread_id"] = event.get(
                        "thread_id"
                    )

                if event_type == "turn.completed":

                    record["completed_turns"] += 1

                    record["status"] = "completed"

                    usage = event.get("usage", {})

                    for field in TOKEN_FIELDS:

                        value = usage.get(field, 0)

                        if isinstance(value, int):
                            record[field] += value

                elif event_type == "turn.failed":

                    record["failed_turns"] += 1

                    record["status"] = "failed"

                if event_type in {
                    "error",
                    "turn.failed"
                }:

                    message = json.dumps(
                        event,
                        ensure_ascii=False
                    ).lower()

                    if "usage limit" in message:

                        limit_detected = True

        if limit_detected:

            record["usage_limit_events"] = 1

        record["uncached_input_tokens"] = max(
            0,
            record["input_tokens"]
            - record["cached_input_tokens"]
        )

        record["total_tokens"] = (
            record["input_tokens"]
            + record["output_tokens"]
        )

        return record

    def collect(self):

        result = {
            "project": self.runtime.name,
            "updated_at": datetime.now(
                timezone.utc
            ).isoformat(),
            "reviewer": self.empty_usage(),
            "executor": self.empty_usage(),
            "total": self.empty_usage(),
            "history": [],
            "account_quota_remaining": None
        }

        for role in ["reviewer", "executor"]:

            files = sorted(
                self.runtime.glob(
                    f"{role}_*.jsonl"
                )
            )

            for path in files:

                record = self.read_log(
                    path,
                    role
                )

                result["history"].append(record)

                for field in self.empty_usage():

                    result[role][field] += record[field]

                    result["total"][field] += record[field]

        return result

    def save(self, result):

        output = self.runtime / "usage.json"

        temp = self.runtime / "usage.json.tmp"

        temp.write_text(
            json.dumps(
                result,
                ensure_ascii=False,
                indent=2
            ),
            encoding="utf-8"
        )

        temp.replace(output)

        return output


def print_summary(result):

    print("=" * 55)
    print("DUAL AGENT TOKEN USAGE")
    print("Project:", result["project"])
    print("=" * 55)

    for role in [
        "reviewer",
        "executor",
        "total"
    ]:

        usage = result[role]

        print()
        print(role.upper())
        print("-" * 40)

        for field, value in usage.items():

            print(f"{field:27}: {value:,}")

    print()
    print("Account remaining quota: unknown")
    print("See https://chatgpt.com/settings/usage")
    print("=" * 55)


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--project",
        default="codex_demo"
    )

    args = parser.parse_args()

    project = args.project

    if (
        not project
        or not all(
            c.isalnum() or c in "-_"
            for c in project
        )
    ):
        parser.error("Invalid project name")

    runtime = ROOT / "runtime" / project

    if not runtime.is_dir():

        print("Runtime directory not found:")
        print(runtime)

        return 1

    tracker = UsageTracker(runtime)

    result = tracker.collect()

    path = tracker.save(result)

    print_summary(result)

    print("Usage file:", path)

    return 0


if __name__ == "__main__":

    raise SystemExit(main())