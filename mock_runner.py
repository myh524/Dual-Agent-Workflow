from pathlib import Path
import time


class MockRunner:

    def __init__(self, workspace, delay_seconds=0):
        self.delay_seconds = delay_seconds
        self.workspace = Path(workspace)
        self.workspace.mkdir(parents=True, exist_ok=True)

    def make_task(self, task_id, filename, content):
        return {
            "task_id": task_id,
            "objective": f"Create {filename}",
            "context": "Mock workflow integration test",
            "instructions": [
                f"Create the file {filename}",
                f"Write exactly: {content}"
            ],
            "acceptance_criteria": [
                f"{filename} exists",
                f"Content equals {content}"
            ],
            "deliverables": [filename],
            "constraints": [
                "Modify only the designated workspace"
            ]
        }

    def reviewer(self, state):
        if self.delay_seconds:
            time.sleep(self.delay_seconds)

        report = state.get("latest_report")

        result = {
            "decision": "continue",
            "review_summary": "",
            "findings": [],
            "evidence_checked": [],
            "next_task": None,
            "human_approval_required": False,
            "completion_reason": ""
        }

        if report is None:

            result["review_summary"] = "Issue first task"
            result["next_task"] = self.make_task(
                "TASK-001",
                "hello.txt",
                "HELLO"
            )

            return result

        task_id = report["task_id"]

        if task_id == "TASK-001":

            file = self.workspace / "hello.txt"

            actual = (
                file.read_text(encoding="utf-8")
                if file.exists()
                else ""
            )

            result["evidence_checked"] = [
                "hello.txt actual content"
            ]

            if actual != "HELLO":

                result["decision"] = "revise"
                result["review_summary"] = (
                    "TASK-001 failed acceptance"
                )
                result["findings"] = [
                    "Incorrect file content"
                ]

                result["next_task"] = self.make_task(
                    "TASK-001",
                    "hello.txt",
                    "HELLO"
                )

                return result

            result["review_summary"] = "TASK-001 accepted"

            result["next_task"] = self.make_task(
                "TASK-002",
                "result.txt",
                "SUCCESS"
            )

            return result

        if task_id == "TASK-002":

            expected = {
                "hello.txt": "HELLO",
                "result.txt": "SUCCESS"
            }

            failures = []

            for name, content in expected.items():

                file = self.workspace / name

                result["evidence_checked"].append(name)

                if not file.exists():
                    failures.append(f"{name} missing")

                elif file.read_text(
                    encoding="utf-8"
                ) != content:
                    failures.append(f"{name} incorrect")

            if failures:

                result["decision"] = "blocked"
                result["review_summary"] = (
                    "Final validation failed"
                )
                result["findings"] = failures

                return result

            result["decision"] = "complete"
            result["review_summary"] = (
                "All deliverables verified"
            )
            result["completion_reason"] = (
                "Both files satisfy requirements"
            )

            return result

        result["decision"] = "blocked"
        result["review_summary"] = "Unknown task"

        return result

    def executor(self, task, state):
        if self.delay_seconds:
            time.sleep(self.delay_seconds)

        task_id = task["task_id"]

        attempts = state.get("attempts", {}).get(task_id, 0)

        if task_id == "TASK-001":

            filename = "hello.txt"

            # Deliberately fail the first attempt.
            content = "WRONG" if attempts == 1 else "HELLO"

            expected = "HELLO"

        elif task_id == "TASK-002":

            filename = "result.txt"
            content = "SUCCESS"
            expected = "SUCCESS"

        else:
            raise ValueError(f"Unknown task: {task_id}")

        file = self.workspace / filename

        file.write_text(content, encoding="utf-8")

        actual = file.read_text(encoding="utf-8")
        passed = actual == expected

        return {
            "task_id": task_id,
            "status": "completed" if passed else "partial",
            "summary": f"Created {filename}",
            "changed_files": [filename],
            "tests": [
                {
                    "command": "Read file and compare content",
                    "result": "passed" if passed else "failed",
                    "output": actual
                }
            ],
            "evidence": [filename],
            "known_issues": [] if passed else [
                "Content does not meet requirements"
            ],
            "decisions_needed": [],
            "suggestions": []
        }