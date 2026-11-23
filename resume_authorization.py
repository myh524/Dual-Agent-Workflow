"""Independent, one-use resume grants. Never enables real Codex."""
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from pathlib import Path

from launch_safety import load_snapshot
from preflight import _project_fingerprint
from real_resume_policy import assess_real_resume
from private_runtime_acl import ensure_private_runtime
from run_authorization import _audit, _paths
from workflow_lock import WorkflowLock


def _path(root, project):
    _paths(root, project)
    path = Path(root) / "runtime" / project / "resume_authorization.json"
    if path.is_symlink():
        raise RuntimeError("Unsafe resume authorization path")
    return path


def _read(root, project):
    path = _path(root, project)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _write(root, project, record):
    path = _path(root, project)
    fd, temporary = tempfile.mkstemp(prefix=".resume-authorization-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(record, file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _state_hash(state):
    return hashlib.sha256(json.dumps(state, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def _binding(root, project, launch_id, manager):
    if manager.status(project)["managed_running"]:
        raise RuntimeError("Project process is running")
    state = manager.read_state(project)
    eligible = assess_real_resume(root, project, launch_id, state)
    config = load_snapshot(root, project, launch_id)
    if type(state.get("round")) is not int or not 0 <= state["round"] < eligible["max_rounds"]:
        raise RuntimeError("No safe rounds remain for resume")
    return {"origin_run_id": state["run_id"], "snapshot_sha256": eligible["snapshot_sha256"],
            "state_sha256": _state_hash(state), "phase": state["phase"],
            "remaining_rounds": eligible["max_rounds"] - state["round"],
            "max_rounds": eligible["max_rounds"],
            "fingerprint": _project_fingerprint(root, project, config)}


def issue_resume(root, project, launch_id, manager, ttl_seconds=300):
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 600:
        raise ValueError("Invalid resume grant lifetime")
    with WorkflowLock(Path(root) / "config" / "settings_control"):
        binding = _binding(root, project, launch_id, manager)
        ensure_private_runtime(root, project)
        previous = _read(root, project)
        if previous and previous["status"] == "active":
            _audit(root, project, "resume_superseded", previous["fingerprint"], launch_id)
        token = secrets.token_urlsafe(32)
        record = {**binding, "project": project, "origin_launch_id": launch_id,
                  "purpose": "resume", "token_hash": hashlib.sha256(token.encode()).hexdigest(),
                  "status": "active", "expires_at": time.time() + ttl_seconds}
        _write(root, project, record)
        _audit(root, project, "resume_issued", binding["fingerprint"], launch_id)
        return {"project": project, "purpose": "resume", "origin_launch_id": launch_id,
                "token": token, "expires_at": record["expires_at"],
                "remaining_rounds": binding["remaining_rounds"]}


def _consume_resume_locked(root, project, launch_id, token, manager):
    """Caller already holds the shared settings lock."""
    if not isinstance(token, str) or not token or len(token) > 256:
        raise ValueError("Invalid resume token")
    record = _read(root, project)
    try:
        binding = _binding(root, project, launch_id, manager)
        valid = (record is not None and record.get("status") == "active" and
                 record.get("purpose") == "resume" and record.get("project") == project and
                 record.get("origin_launch_id") == launch_id and
                 type(record.get("expires_at")) in (int, float) and
                 record["expires_at"] > time.time() and
                 all(record.get(key) == value for key, value in binding.items()) and
                 hmac.compare_digest(record.get("token_hash", ""),
                                     hashlib.sha256(token.encode()).hexdigest()))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        valid = False
    if not valid:
        _audit(root, project, "resume_rejected", record.get("fingerprint") if record else None,
               launch_id)
        raise RuntimeError("Resume authorization invalid, expired or state changed")
    record["status"] = "used"
    _write(root, project, record)
    _audit(root, project, "resume_used", record["fingerprint"], launch_id)
    return True


def consume_resume(root, project, launch_id, token, manager):
    with WorkflowLock(Path(root) / "config" / "settings_control"):
        return _consume_resume_locked(root, project, launch_id, token, manager)


def revoke_resume(root, project):
    with WorkflowLock(Path(root) / "config" / "settings_control"):
        record = _read(root, project)
        if record and record.get("status") == "active":
            record["status"] = "revoked"
            _write(root, project, record)
            _audit(root, project, "resume_revoked", record["fingerprint"],
                   record["origin_launch_id"])
        return {"project": project, "status": record["status"] if record else "none"}


def audit_resume_launch_failure(root, project, origin_launch_id, reason):
    """Caller holds the shared settings lock; consumed grant is never restored."""
    record = _read(root, project)
    _audit(root, project, "resume_launch_failed",
           record.get("fingerprint") if record else None,
           origin_launch_id, reason=reason)
