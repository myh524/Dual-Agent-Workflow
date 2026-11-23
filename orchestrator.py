from codex_runner import UsageLimitError

class Orchestrator:

    def __init__(self, runner, state_manager, config):

        self.runner = runner
        self.sm = state_manager
        self.config = config

    def validate_review(self, review, state):

        valid_decisions = {
            "continue",
            "revise",
            "complete",
            "blocked",
            "needs_human"
        }

        decision = review.get("decision")

        if decision not in valid_decisions:
            raise ValueError("Invalid reviewer decision")

        task = review.get("next_task")

        if decision in {"continue", "revise"}:

            if not isinstance(task, dict):
                raise ValueError("Missing next task")

            required = {
                "task_id",
                "objective",
                "context",
                "instructions",
                "acceptance_criteria",
                "deliverables",
                "constraints"
            }

            if not required.issubset(task):
                raise ValueError("Incomplete task")

            if not task["task_id"]:
                raise ValueError("Empty task ID")

        if decision == "revise":

            current = state["current_task"]

            if current is None:
                raise ValueError("No task to revise")

            if task["task_id"] != current["task_id"]:
                raise ValueError("Revision task ID mismatch")

        if decision == "continue":

            task_id = task["task_id"]

            if task_id in state["attempts"]:
                raise ValueError("Duplicate new task ID")

        if decision in {"complete", "blocked", "needs_human"}:

            if task is not None:
                raise ValueError("Unexpected next task")

    def validate_report(self, report, task):

        required = {
            "task_id",
            "status",
            "summary",
            "changed_files",
            "tests",
            "evidence",
            "known_issues",
            "decisions_needed",
            "suggestions"
        }

        if not required.issubset(report):
            raise ValueError("Incomplete execution report")

        if report["task_id"] != task["task_id"]:
            raise ValueError("Report task ID mismatch")

        if report["status"] not in {
            "completed",
            "partial",
            "blocked",
            "failed"
        }:
            raise ValueError("Invalid execution status")

    def stop(self, state, status, reason):

        state["status"] = status
        state["stop_reason"] = reason

        self.sm.save(state)
        self.sm.log("SYSTEM_STOP", reason)

        return state

    def run(self):

        state = self.sm.load()

        if state["status"] != "running":

            self.sm.log(
                "SYSTEM",
                f"Existing status: {state['status']}"
            )

            return state

        try:

            while True:

                if (
                    state["phase"] != "executing"
                    and (self.sm.state_file.parent / "pause.request").exists()
                ):
                    return self.stop(
                        state,
                        "paused",
                        "Pause requested"
                    )

                if state["phase"] == "review":

                    self.sm.log(
                        "REVIEWER",
                        "Reviewing project state"
                    )

                    review = self.runner.reviewer(state)

                    self.validate_review(review, state)

                    state["latest_review"] = review

                    state["history"].append({
                        "type": "review",
                        "round": state["round"],
                        "data": review
                    })

                    decision = review["decision"]

                    self.sm.log(
                        "REVIEWER_DECISION",
                        decision
                    )

                    self.sm.log(
                        "REVIEWER_SUMMARY",
                        review["review_summary"]
                    )

                    if (
                        decision == "needs_human"
                        or review["human_approval_required"]
                    ):

                        return self.stop(
                            state,
                            "needs_human",
                            review["review_summary"]
                        )

                    if decision == "complete":

                        return self.stop(
                            state,
                            "completed",
                            review["completion_reason"]
                        )

                    if decision == "blocked":

                        return self.stop(
                            state,
                            "blocked",
                            review["review_summary"]
                        )

                    if state["round"] >= self.config["max_rounds"]:

                        return self.stop(
                            state,
                            "paused",
                            "Maximum rounds reached"
                        )

                    task = review["next_task"]
                    task_id = task["task_id"]

                    if decision == "revise":

                        revisions = state["revisions"].get(
                            task_id, 0
                        )

                        if revisions >= self.config[
                            "max_revisions_per_task"
                        ]:

                            return self.stop(
                                state,
                                "blocked",
                                "Revision limit reached"
                            )

                        state["revisions"][task_id] = (
                            revisions + 1
                        )

                        self.sm.log(
                            "REVISION",
                            task_id
                        )

                    state["current_task"] = task
                    state["phase"] = "execute"

                    self.sm.save(state)

                    self.sm.log(
                        "TASK_ASSIGNED",
                        {
                            "task_id": task_id,
                            "objective": task["objective"]
                        }
                    )

                elif state["phase"] == "execute":

                    if state["round"] >= self.config["max_rounds"]:

                        return self.stop(
                            state,
                            "paused",
                            "Maximum rounds reached"
                        )

                    task = state["current_task"]
                    task_id = task["task_id"]

                    state["round"] += 1

                    state["attempts"][task_id] = (
                        state["attempts"].get(task_id, 0) + 1
                    )

                    # Checkpoint before execution.
                    state["phase"] = "executing"

                    self.sm.save(state)

                    self.sm.log(
                        "EXECUTOR",
                        f"Executing {task_id}"
                    )

                    report = self.runner.executor(
                        task, state
                    )

                    self.validate_report(report, task)

                    state["latest_report"] = report

                    state["history"].append({
                        "type": "report",
                        "round": state["round"],
                        "data": report
                    })

                    state["phase"] = "review"

                    self.sm.save(state)

                    self.sm.log(
                        "EXECUTOR_REPORT",
                        {
                            "task_id": task_id,
                            "status": report["status"],
                            "summary": report["summary"]
                        }
                    )

                    if report["status"] in {"blocked", "failed"}:
                        return self.stop(
                            state,
                            "blocked" if report["status"] == "blocked" else "error",
                            report["summary"]
                        )

                elif state["phase"] == "executing":

                    return self.stop(
                        state,
                        "needs_human",
                        "Previous execution was interrupted. "
                        "Inspect workspace before resuming."
                    )

                else:

                    raise ValueError("Unknown workflow phase")

        except UsageLimitError as exc:

            return self.stop(
                state,
                "usage_limit",
                str(exc)
            )

        except KeyboardInterrupt:

            return self.stop(
                state,
                "paused",
                "Stopped by user"
            )

        except Exception as exc:

            return self.stop(
                state,
                "error",
                str(exc)
            )
