"""A blocked real Executor must not spend another Reviewer call."""
import tempfile
import unittest
from pathlib import Path

from orchestrator import Orchestrator
from state_manager import StateManager


class BlockedExecutorStopTests(unittest.TestCase):
    def test_blocked_report_stops_before_another_reviewer_call(self):
        class Runner:
            reviews = 0

            def reviewer(self, state):
                self.reviews += 1
                if self.reviews > 1:
                    raise AssertionError("Unexpected second Reviewer call")
                return {
                    "decision": "continue", "review_summary": "Implement tool",
                    "findings": [], "evidence_checked": [],
                    "next_task": {"task_id": "task-1", "objective": "Implement tool",
                                  "context": "", "instructions": [],
                                  "acceptance_criteria": [], "deliverables": [],
                                  "constraints": []},
                    "human_approval_required": False, "completion_reason": ""}

            def executor(self, task, state):
                return {"task_id": "task-1", "status": "blocked",
                        "summary": "Local tool denied", "changed_files": [],
                        "tests": [], "evidence": [], "known_issues": [],
                        "decisions_needed": [], "suggestions": []}

        with tempfile.TemporaryDirectory() as temp:
            runner = Runner()
            state = Orchestrator(runner, StateManager(Path(temp)),
                                 {"max_rounds": 3, "max_revisions_per_task": 2}).run()
            self.assertEqual(state["status"], "blocked")
            self.assertEqual(state["round"], 1)
            self.assertEqual(runner.reviews, 1)


if __name__ == "__main__":
    unittest.main()
