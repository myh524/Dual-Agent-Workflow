import argparse
import json
import math
import sys
from datetime import datetime

from pathlib import Path

from mock_runner import MockRunner
from codex_runner import CodexRunner
from state_manager import StateManager
from orchestrator import Orchestrator
from workflow_lock import WorkflowLock, WorkflowLockedError
from launch_safety import effective_config, load_snapshot, require_codex_opt_in, validate_real_project, validate_runtime_config, write_snapshot
from managed_child_entry import verify_initial_child, verify_resume_child
from windows_acl_report import inspect_runtime_acl


ROOT = Path(__file__).resolve().parent


def main():
    # Managed children inherit a snapshot while their parent holds this
    # gate. Direct launches hold it for their whole run.
    if "--launch-id" in sys.argv or "--status" in sys.argv:
        return _main()
    try:
        with WorkflowLock(ROOT / "config" / "settings_control"):
            return _main()
    except WorkflowLockedError:
        print("Settings or another launch are in progress")
        return 2


def _main():

    parser = argparse.ArgumentParser(
        description="Dual Agent Workflow V1"
    )

    parser.add_argument(
        "--mode",
        choices=["mock", "codex"],
        default=None
    )

    parser.add_argument(
        "--project",
        default=None
    )

    parser.add_argument(
        "--status",
        action="store_true"
    )

    parser.add_argument(
        "--resume",
        action="store_true"
    )

    parser.add_argument(
        "--max-rounds",
        type=int,
        default=None
    )

    parser.add_argument("--mock-delay-seconds", type=float, default=0)
    parser.add_argument("--launch-id", default=None)
    parser.add_argument("--managed-run-id", default=None)

    args = parser.parse_args()

    config = json.loads(
        (ROOT / "config" / "config.json").read_text(
            encoding="utf-8-sig"
        )
    )

    mode = args.mode or config["mode"]

    project = args.project or (
        "mock_demo" if mode == "mock"
        else "codex_demo"
    )
    # Reject direct and forged managed Codex launches before reading any snapshot.
    try:
        require_codex_opt_in(mode)
    except RuntimeError as exc:
        parser.error(str(exc))
    config = (load_snapshot(ROOT, project, args.launch_id) if args.launch_id else
              effective_config(ROOT, project, mode, args.max_rounds or config["max_rounds"]))

    is_mock_project = (
        project == "mock_demo"
        or project.startswith("process_test_")
    )

    if mode == "mock" and not is_mock_project:
        parser.error(
            "Mock mode only supports mock_demo "
            "or process_test_*"
        )

    if mode == "codex" and is_mock_project:
        parser.error(
            "Use a separate Codex project"
        )

    if (
        not project
        or project in {".", ".."}
        or not all(
            c.isalnum() or c in "-_"
            for c in project
        )
    ):
        parser.error("Invalid project name")

    if args.max_rounds is not None:

        if args.max_rounds < 1:
            parser.error("max-rounds must be positive")

        config["max_rounds"] = args.max_rounds

    if (not math.isfinite(args.mock_delay_seconds) or
            not 0 <= args.mock_delay_seconds <= 30 or
            (mode != "mock" and args.mock_delay_seconds != 0)):
        parser.error("mock-delay-seconds requires Mock mode and a value from 0 to 30")

    workspace = ROOT / "workspace" / project
    runtime = ROOT / "runtime" / project

    if mode == "codex":
        if not inspect_runtime_acl(ROOT, project)["ready"]:
            print("Unsafe Windows ACL for real launch")
            return 2
        try:
            validate_runtime_config(config)
            validate_real_project(ROOT, project, config)
        except RuntimeError as exc:
            print(exc)
            return 1
        if not args.launch_id or not args.managed_run_id:
            parser.error("Real launch requires a managed credential")
        try:
            verifier = verify_resume_child if args.resume else verify_initial_child
            verifier(ROOT, project, args.launch_id, args.managed_run_id,
                     config["max_rounds"])
        except RuntimeError:
            print("Managed launch credential rejected")
            return 2
    elif args.managed_run_id:
        parser.error("Mock mode does not accept managed credentials")

    print("=" * 55)
    print("DUAL AGENT WORKFLOW V1")
    print(f"Mode: {mode}")
    print(f"Project: {project}")
    print(f"Max rounds: {config['max_rounds']}")
    print("=" * 55)

    if args.status:

        state_file = runtime / "state.json"

        if not state_file.exists():
            print("Project has not started.")
            return 0

        state = json.loads(
            state_file.read_text(encoding="utf-8-sig")
        )

        print(json.dumps(
            state,
            ensure_ascii=False,
            indent=2
        ))

        return 0

    try:
        with WorkflowLock(runtime):
            state_file = runtime / "state.json"
            if state_file.is_file():
                saved = json.loads(state_file.read_text(encoding="utf-8-sig"))
                if saved.get("status") == "completed":
                    print("Completed project cannot be started again")
                    return 1
            if not args.status and not args.launch_id:
                write_snapshot(ROOT, project, datetime.now().strftime("%Y%m%d_%H%M%S_%f"), config)
            return run_locked(
                args, config, mode, project, workspace, runtime
            )
    except WorkflowLockedError as exc:
        print(exc)
        return 2


def run_locked(args, config, mode, project, workspace, runtime):

    if not args.resume:
        (runtime / "pause.request").unlink(missing_ok=True)

    state_manager = StateManager(runtime)
    state = state_manager.load()

    if mode == "codex":
        if not args.resume:
            import hashlib
            from launch_safety import snapshot_path
            state["launch_id"] = args.launch_id
            state["run_id"] = args.managed_run_id
            state["snapshot_sha256"] = hashlib.sha256(
                snapshot_path(ROOT, project, args.launch_id).read_bytes()).hexdigest()
        state_manager.save(state)

    if args.resume:

        if state["phase"] == "executing":

            print(
                "Unsafe to resume automatically. "
                "Inspect previous execution first."
            )

            return 1

        if state["status"] not in {
            "paused", "usage_limit", "running"
        }:

            print(
                "Cannot resume project with status:",
                state["status"]
            )

            return 1

        if mode == "codex":
            state["last_resume_run_id"] = args.managed_run_id

        (runtime / "pause.request").unlink(missing_ok=True)

        if state["status"] in {"paused", "usage_limit"}:

            state["status"] = "running"
            state.pop("stop_reason", None)

            state_manager.save(state)

            state_manager.log(
                "SYSTEM_RESUME",
                project
            )

    if mode == "mock":

        runner = MockRunner(workspace, delay_seconds=args.mock_delay_seconds)

    else:

        runner = CodexRunner(
            ROOT,
            workspace,
            runtime,
            config,
            state_manager
        )

    orchestrator = Orchestrator(
        runner,
        state_manager,
        config
    )

    state = orchestrator.run()

    print("=" * 55)
    print(f"FINAL STATUS: {state['status']}")
    print(f"TOTAL ROUNDS: {state['round']}")
    print(f"ATTEMPTS: {state['attempts']}")
    print(f"REVISIONS: {state['revisions']}")
    print(f"REVIEWER ID: {state['reviewer_thread_id']}")
    print(f"EXECUTOR ID: {state['executor_thread_id']}")
    print(f"WORKSPACE: {workspace}")
    print(f"STATE FILE: {state_manager.state_file}")
    print("=" * 55)

    return 0 if state["status"] == "completed" else 1


if __name__ == "__main__":

    raise SystemExit(main())
