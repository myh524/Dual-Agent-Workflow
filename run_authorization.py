"""One-time, project-bound authorization for managed real launches."""
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from preflight import dry_run
from launch_safety import real_launch_available
from project_store import validate_name
from private_runtime_acl import ensure_private_runtime
from workflow_lock import WorkflowLock


def _paths(root, project):
    validate_name(project)
    runtime = Path(root) / "runtime" / project
    record = runtime / "authorization.json"
    audit = runtime / "authorization_audit.jsonl"
    if ((Path(root) / "runtime").is_symlink() or runtime.is_symlink() or
            not runtime.resolve().is_relative_to(Path(root).resolve()) or
            record.is_symlink() or audit.is_symlink()):
        raise RuntimeError("Unsafe authorization path")
    return record, audit


def _read(root, project):
    record, _ = _paths(root, project)
    return json.loads(record.read_text(encoding="utf-8")) if record.is_file() else None


def _write(root, project, data):
    record, _ = _paths(root, project)
    record.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".authorization-", dir=record.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, record)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _audit(root, project, event, fingerprint, launch_id=None, reason=None):
    _, audit = _paths(root, project)
    audit.parent.mkdir(parents=True, exist_ok=True)
    with audit.open("a", encoding="utf-8") as file:
        entry = {"timestamp": datetime.now(timezone.utc).isoformat(),
                 "event": event, "project": project, "fingerprint": fingerprint}
        if launch_id is not None:
            entry["launch_id"] = launch_id
        if reason is not None:
            entry["reason"] = reason
        file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        file.flush()
        os.fsync(file.fileno())


def _status(root, project, manager, record):
    if record is None:
        return "none"
    if record["status"] != "active":
        return record["status"]
    if type(record.get("max_rounds")) is not int:
        return "changed"
    if time.time() >= record["expires_at"]:
        return "expired"
    result = dry_run(root, project, manager, max_rounds=record.get("max_rounds"))
    if not result["ready"] or result["fingerprint"] != record["fingerprint"]:
        return "changed"
    return "active"


def inspect(root, project, manager):
    validate_name(project)
    with WorkflowLock(Path(root) / "config" / "settings_control"):
        record = _read(root, project)
        status = _status(root, project, manager, record)
        if record and record["status"] == "active" and status != "active":
            record["status"] = status
            _write(root, project, record)
            _audit(root, project, status, record["fingerprint"])
        return {"project": project, "status": status,
                "expires_at": record["expires_at"] if record else None,
                "fingerprint": record["fingerprint"] if record else None,
                "max_rounds": record.get("max_rounds") if record else None,
                "real_launch_enabled": real_launch_available()}


def issue(root, project, fingerprint, manager, ttl_seconds=600, max_rounds=None):
    validate_name(project)
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 600:
        raise ValueError("Invalid authorization lifetime")
    with WorkflowLock(Path(root) / "config" / "settings_control"):
        result = dry_run(root, project, manager, max_rounds=max_rounds)
        if not result["ready"] or not isinstance(fingerprint, str) or fingerprint != result["fingerprint"]:
            raise RuntimeError("Dry Run failed or project changed; run it again")
        ensure_private_runtime(root, project)
        previous = _read(root, project)
        if previous and previous["status"] == "active":
            _audit(root, project, "superseded", previous["fingerprint"])
        token = secrets.token_urlsafe(32)
        record = {"project": project, "fingerprint": fingerprint,
                  "token_hash": hashlib.sha256(token.encode("utf-8")).hexdigest(),
                  "status": "active", "expires_at": time.time() + ttl_seconds,
                  "max_rounds": result["max_rounds"]}
        _write(root, project, record)
        _audit(root, project, "issued", fingerprint)
        return {"project": project, "token": token, "fingerprint": fingerprint,
                "expires_at": record["expires_at"], "max_rounds": record["max_rounds"],
                "real_launch_enabled": real_launch_available()}


def revoke(root, project):
    with WorkflowLock(Path(root) / "config" / "settings_control"):
        record = _read(root, project)
        if record and record["status"] == "active":
            record["status"] = "revoked"
            _write(root, project, record)
            _audit(root, project, "revoked", record["fingerprint"])
    return {"project": project, "status": record["status"] if record else "none"}


def invalidate(root, project, reason="config_changed"):
    """Caller holds the shared settings gate."""
    record = _read(root, project)
    if record and record["status"] == "active":
        record["status"] = "changed"
        _write(root, project, record)
        _audit(root, project, reason, record["fingerprint"])


def _consume_locked(root, project, token, manager, max_rounds=None):
    """Consume authorization while caller holds the settings gate.

    This function must never be called without the shared gate.
    It only updates authorization state; it never launches Codex.
    """
    if not isinstance(token, str) or not token or len(token) > 256:
        raise ValueError("Invalid authorization token")

    record = _read(root, project)
    status = _status(root, project, manager, record)

    if max_rounds is not None and (
            type(max_rounds) is not int or record is None or
            record.get("max_rounds") != max_rounds):
        raise RuntimeError("Authorized max_rounds differs from launch request")

    if record and record["status"] == "active" and status != "active":
        record["status"] = status
        _write(root, project, record)
        _audit(root, project, status, record["fingerprint"])

    if status != "active" or not hmac.compare_digest(
        hashlib.sha256(token.encode("utf-8")).hexdigest(),
        record["token_hash"]
    ):
        _audit(
            root,
            project,
            "rejected",
            record["fingerprint"] if record else None
        )
        raise RuntimeError("Authorization is invalid or expired")

    record["status"] = "used"
    _write(root, project, record)
    _audit(root, project, "used", record["fingerprint"])
    return True


def consume(root, project, token, manager, max_rounds=None):
    """Public entry point. Acquires the shared settings gate."""
    with WorkflowLock(Path(root) / "config" / "settings_control"):
        return _consume_locked(root, project, token, manager, max_rounds=max_rounds)


def audit_launch_failure(root, project, launch_id=None, reason=None):
    """Caller holds the settings gate; a consumed grant is never restored."""
    record = _read(root, project)
    _audit(root, project, "launch_failed", record["fingerprint"] if record else None,
           launch_id=launch_id, reason=reason)


def audit_simulation_completed(root, project, launch_id):
    """Caller holds the settings gate."""
    record = _read(root, project)
    _audit(root, project, "simulation_completed", record["fingerprint"], launch_id=launch_id)
