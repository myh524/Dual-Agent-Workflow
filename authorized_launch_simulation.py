"""Mock-only authorized process exercise. Never runs main.py or Codex."""
import hashlib
import hmac
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path

from launch_safety import effective_config, load_snapshot, snapshot_path, write_snapshot
from preflight import _project_fingerprint
from process_manager import ProcessManager
from project_store import validate_name
from run_authorization import (_consume_locked, _paths, _read,
                               audit_launch_failure, audit_simulation_completed)
from windows_job import WindowsJob, popen_in_job
from workflow_lock import WorkflowLock, WorkflowLockedError


def _require_mock_only():
    if os.environ.get("DUAL_AGENT_TEST_MODE") != "mock-only":
        raise RuntimeError("Simulation requires mock-only test mode")


def _ticket_path(root, project, launch_id):
    validate_name(project)
    snapshot_path(root, project, launch_id)
    _paths(root, project)
    path = Path(root) / "runtime" / project / f"simulation_ticket_{launch_id}.json"
    if path.is_symlink():
        raise RuntimeError("Unsafe simulation ticket")
    return path


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_ticket(path, data):
    fd, temporary = tempfile.mkstemp(prefix=".simulation-ticket-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def consume_simulation_ticket(root, project, launch_id, nonce, run_id=None):
    """Child side: bind the one-use credential to the snapshot and grant."""
    _require_mock_only()
    path = _ticket_path(root, project, launch_id)
    with WorkflowLock(path.parent / "simulation_ticket_gate"):
        ticket = json.loads(path.read_text(encoding="utf-8"))
        record = _read(root, project)
        config = load_snapshot(root, project, launch_id)
        if (ticket.get("status") != "issued" or ticket.get("project") != project or
                ticket.get("launch_id") != launch_id or record is None or
                ticket.get("intent") != "initial" or ticket.get("run_id") != run_id or
                not isinstance(run_id, str) or not run_id or
                type(ticket.get("expires_at")) not in (int, float) or
                time.time() >= ticket["expires_at"] or
                record.get("status") != "used" or
                ticket.get("authorization_hash") != record.get("token_hash") or
                ticket.get("fingerprint") != record.get("fingerprint") or
                config.get("mode") != "codex" or
                config.get("max_rounds") != record.get("max_rounds") or
                ticket.get("snapshot_hash") != _digest(snapshot_path(root, project, launch_id)) or
                ticket.get("fingerprint") != _project_fingerprint(root, project, config) or
                not isinstance(nonce, str) or
                not hmac.compare_digest(ticket.get("nonce_hash", ""),
                                        hashlib.sha256(nonce.encode()).hexdigest())):
            raise RuntimeError("Invalid simulation credential")
        ticket["status"] = "used"
        _write_ticket(path, ticket)
    return True


def simulate_start(root, project, token, max_rounds, *, timeout=5):
    """Consume a real authorization and spawn only the fixed inert child."""
    _require_mock_only()
    root = Path(root)
    if type(max_rounds) is not int or not 1 <= max_rounds <= 100:
        raise ValueError("Invalid max_rounds")
    if type(timeout) not in (int, float) or not 0 < timeout <= 10:
        raise ValueError("Invalid simulation timeout")
    manager = ProcessManager(root)
    runtime = manager.runtime_dir(project)
    try:
        with WorkflowLock(root / "config" / "settings_control"):
            if manager.status(project)["managed_running"] or manager.read_state(project):
                raise RuntimeError("Project is not idle")
            try:
                with WorkflowLock(runtime):
                    pass
            except WorkflowLockedError as exc:
                raise RuntimeError("Project workflow is locked") from exc
            config = effective_config(root, project, "codex", max_rounds)
            launch_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            snapshot = write_snapshot(root, project, launch_id, config)
            try:
                _consume_locked(root, project, token, manager, max_rounds=max_rounds)
            except BaseException:
                snapshot.unlink(missing_ok=True)
                raise
            nonce = secrets.token_urlsafe(32)
            run_id = uuid.uuid4().hex
            record = _read(root, project)
            ticket_path = _ticket_path(root, project, launch_id)
            job = None
            process = None
            try:
                _write_ticket(ticket_path, {
                    "project": project, "launch_id": launch_id, "run_id": run_id,
                    "intent": "initial", "fingerprint": record["fingerprint"],
                    "status": "issued",
                    "expires_at": time.time() + 30,
                    "authorization_hash": record["token_hash"],
                    "snapshot_hash": _digest(snapshot),
                    "nonce_hash": hashlib.sha256(nonce.encode()).hexdigest()})
                job = WindowsJob()
                child = Path(__file__).resolve().parent / "test_support" / "simulated_child.py"
                process = popen_in_job(job, [sys.executable, str(child), str(root), project, launch_id],
                                       cwd=str(root), stdin=subprocess.PIPE,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                       text=True, env={**os.environ, "DUAL_AGENT_SIMULATION_RUN_ID": run_id})
                process.communicate(input=nonce + "\n", timeout=timeout)
                if process.returncode != 0:
                    raise RuntimeError(f"Simulation child exited with {process.returncode}")
                audit_simulation_completed(root, project, launch_id)
                return {"project": project, "launch_id": launch_id,
                        "run_id": run_id,
                        "pid": process.pid, "exit_code": process.returncode,
                        "snapshot": str(snapshot)}
            except BaseException as exc:
                audit_launch_failure(root, project, launch_id=launch_id,
                                     reason=type(exc).__name__)
                raise
            finally:
                if job is not None:
                    job.close()
                if process is not None and process.poll() is None:
                    process.wait(timeout=5)
    except WorkflowLockedError as exc:
        raise RuntimeError("Settings or another launch are in progress") from exc
