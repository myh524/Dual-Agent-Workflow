import json
import math
import sys
import subprocess
import threading
import time
import os

from windows_job import WindowsJob, popen_in_job
from workflow_lock import WorkflowLock, WorkflowLockedError
from launch_safety import effective_config, require_codex_opt_in, validate_real_project, validate_runtime_config, write_snapshot
from run_authorization import _consume_locked, audit_launch_failure
from managed_launch_credential import prepare_credential, abort_credential
from real_resume_policy import assess_real_resume
from resume_authorization import _consume_resume_locked, audit_resume_launch_failure

from pathlib import Path
from datetime import datetime


ROOT = Path(__file__).resolve().parent


def launch_gated(function):
    def guarded(self, *args, **kwargs):
        try:
            with WorkflowLock(self.root / "config" / "settings_control"):
                return function(self, *args, **kwargs)
        except WorkflowLockedError as exc:
            raise RuntimeError("Settings or another launch are in progress") from exc
    return guarded


class ProcessManager:

    def __init__(self, root=ROOT):

        self.root = Path(root)
        self.processes = {}
        self.jobs = {}
        self.lock = threading.RLock()

    def runtime_dir(self, project):

        if not project or not all(
            c.isalnum() or c in "-_"
            for c in project
        ):
            raise ValueError("Invalid project name")

        return self.root / "runtime" / project

    def read_state(self, project):

        path = self.runtime_dir(project) / "state.json"

        for attempt in range(20):
            try:
                if not path.exists():
                    return {}
                return json.loads(path.read_text(encoding="utf-8-sig"))
            except PermissionError:
                if os.name != "nt" or attempt == 19:
                    raise
                time.sleep(0.02)

    def status(self, project):

        with self.lock:

            process = self.processes.get(project)

            running = (
                process is not None
                and process.poll() is None
            )

            if process is not None and not running:
                job = self.jobs.pop(project, None)
                if job is not None:
                    job.close()

            runtime = self.runtime_dir(project)
            state = self.read_state(project)

            return {
                "project": project,
                "managed_running": running,
                "pid": process.pid if running else None,
                "exit_code": (
                    process.poll()
                    if process is not None
                    else None
                ),
                "saved_status": state.get(
                    "status", "not_started"
                ),
                "phase": state.get("phase"),
                "round": state.get("round", 0),
                "pause_requested": (
                    runtime / "pause.request"
                ).exists()
            }

    @launch_gated
    def start(
        self,
        project,
        mode="codex",
        max_rounds=10,
        resume=False,
        mock_delay_seconds=0,
        authorization_token=None
    ):

        with self.lock:

            if mode not in ("mock", "codex"):
                raise ValueError("Invalid mode")

            if type(max_rounds) is not int:
                raise ValueError("max_rounds must be integer")

            if not 1 <= max_rounds <= 100:
                raise ValueError(
                    "max_rounds must be between 1 and 100"
                )

            if (type(mock_delay_seconds) not in (int, float) or
                    not math.isfinite(mock_delay_seconds) or
                    not 0 <= mock_delay_seconds <= 30 or
                    (mode != "mock" and mock_delay_seconds != 0)):
                raise ValueError("mock_delay_seconds requires Mock mode and a number from 0 to 30")

            mock_project = project == "mock_demo" or project.startswith("process_test_")
            if mode == "mock" and not mock_project:
                raise ValueError("Mock mode requires mock_demo or process_test_* project")
            if mode == "codex" and mock_project:
                raise ValueError("Codex mode requires a separate project")
            require_codex_opt_in(mode, managed=(mode == "codex"))
            if mode == "mock" and authorization_token is not None:
                raise ValueError("Mock mode does not accept authorization")

            current = self.status(project)

            if current["managed_running"]:
                raise RuntimeError(
                    "Project is already running"
                )

            runtime = self.runtime_dir(project)

            try:
                with WorkflowLock(runtime):
                    pass
            except WorkflowLockedError as exc:
                raise RuntimeError(
                    "Project is locked by another workflow"
                ) from exc

            state = self.read_state(project)

            if state:
                if state.get("status") == "completed":
                    raise RuntimeError("Completed project cannot be started again")

                if state.get("phase") == "executing":
                    raise RuntimeError(
                        "Interrupted execution requires "
                        "manual inspection"
                    )

                if not resume:
                    raise RuntimeError(
                        "Project state already exists. "
                        "Use resume when appropriate."
                    )

                if state.get("status") not in (
                    "paused", "usage_limit"
                ):
                    raise RuntimeError(
                        "Project cannot be resumed "
                        "from its current status"
                    )

            elif resume:

                raise RuntimeError(
                    "No saved state to resume"
                )

            if mode == "codex" and resume:
                eligible = assess_real_resume(self.root, project, state.get("launch_id"), state)
                if eligible["max_rounds"] != max_rounds:
                    raise RuntimeError("Resume rounds differ from the original run")

            config = effective_config(self.root, project, mode, max_rounds)
            if mode == "codex":
                validate_runtime_config(config)
                validate_real_project(self.root, project, config)

            runtime.mkdir(
                parents=True,
                exist_ok=True
            )

            command = [
                sys.executable,
                "-u",
                str(self.root / "main.py"),
                "--mode", mode,
                "--project", project,
                "--max-rounds", str(max_rounds)
            ]

            if resume:
                command.append("--resume")
            if mock_delay_seconds:
                command.extend(("--mock-delay-seconds", str(mock_delay_seconds)))

            timestamp = datetime.now().strftime(
                "%Y%m%d_%H%M%S_%f"
            )
            write_snapshot(self.root, project, timestamp, config)
            command.extend(("--launch-id", timestamp))

            log_path = (
                runtime /
                f"orchestrator_{timestamp}.log"
            )

            job = WindowsJob()
            authorization_consumed = False
            try:
                credential = None
                if mode == "codex":
                    if resume:
                        _consume_resume_locked(self.root, project, state["launch_id"],
                                               authorization_token, self)
                    else:
                        _consume_locked(self.root, project, authorization_token,
                                        self, max_rounds=max_rounds)
                    authorization_consumed = True
                    credential = prepare_credential(self.root, project, timestamp,
                                                    purpose="resume" if resume else "initial")
                    command.extend(("--managed-run-id", credential["run_id"]))
                with log_path.open("ab") as log:
                    process = popen_in_job(
                        job, command,
                        cwd=str(self.root),
                        stdin=subprocess.PIPE if credential else subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        **({"text": True} if credential else {})
                    )
                    if credential:
                        process.stdin.write(credential["secret"] + "\n")
                        process.stdin.close()
            except BaseException:
                job.close()
                if credential:
                    abort_credential(self.root, project, timestamp)
                if authorization_consumed:
                    if resume:
                        audit_resume_launch_failure(self.root, project, state["launch_id"],
                                                    "process_creation_failed")
                    else:
                        audit_launch_failure(self.root, project)
                raise

            self.jobs[project] = job
            self.processes[project] = process
            threading.Thread(
                target=self._reap, args=(project, process, job),
                daemon=True
            ).start()

            # Keep the cross-process settings gate until the child holds
            # its workflow lock (or has exited). No other dashboard can
            # save settings in the launch gap.
            deadline = time.monotonic() + 10
            lock_acquired = False
            while process.poll() is None:
                try:
                    with WorkflowLock(runtime):
                        pass
                except WorkflowLockedError:
                    lock_acquired = True
                    break
                if time.monotonic() >= deadline:
                    job.close()
                    if credential:
                        abort_credential(self.root, project, timestamp)
                        if resume:
                            audit_resume_launch_failure(self.root, project, state["launch_id"],
                                                        "child_lock_timeout")
                        else:
                            audit_launch_failure(self.root, project, timestamp,
                                                 "child_lock_timeout")
                    raise RuntimeError("Workflow did not acquire its lock")
                time.sleep(.02)

            exit_code = process.poll()
            if credential and not lock_acquired and exit_code not in (None, 0):
                job.close()
                abort_credential(self.root, project, timestamp)
                if resume:
                    audit_resume_launch_failure(self.root, project, state["launch_id"],
                                                "child_exited_before_lock")
                else:
                    audit_launch_failure(self.root, project, timestamp,
                                         "child_exited_before_lock")
                raise RuntimeError("Managed child exited before acquiring workflow lock; "
                                   f"exit code {exit_code}; inspect {log_path}")

            return {
                "project": project,
                "pid": process.pid,
                "launch_id": timestamp,
                "status": "starting",
                "log": str(log_path),
                "command": command
            }

    def _reap(self, project, process, job):
        process.wait()
        with self.lock:
            if self.jobs.get(project) is job:
                self.jobs.pop(project)
                job.close()

    def request_pause(self, project):

        with self.lock:

            current = self.status(project)

            if not current["managed_running"]:
                raise RuntimeError(
                    "No managed process is running"
                )

            path = (
                self.runtime_dir(project)
                / "pause.request"
            )

            if path.exists():
                raise RuntimeError("Pause already requested")

            path.write_text(
                datetime.now().isoformat(),
                encoding="utf-8"
            )

            return {
                "project": project,
                "pause_requested": True,
                "pid": current["pid"]
            }

    def close(self):
        """Stop processes started by this manager, including descendants."""
        with self.lock:
            for job in self.jobs.values():
                job.close()
            self.jobs.clear()
            for process in self.processes.values():
                if process.poll() is None:
                    process.wait(timeout=10)
