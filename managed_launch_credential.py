"""One-use managed child credential protocol. Does not unlock Codex."""
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
import uuid
from pathlib import Path

from launch_safety import load_snapshot, snapshot_path
from preflight import _project_fingerprint
from project_store import validate_name
from run_authorization import _audit, _paths, _read
from resume_authorization import _read as _read_resume, _state_hash
from workflow_lock import WorkflowLock


def _ticket_path(root, project, launch_id):
    validate_name(project)
    snapshot_path(root, project, launch_id)
    _paths(root, project)
    path = Path(root) / "runtime" / project / f"managed_credential_{launch_id}.json"
    if path.is_symlink():
        raise RuntimeError("Unsafe managed credential path")
    return path


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _snapshot(root, project, launch_id):
    path = snapshot_path(root, project, launch_id)
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Missing or unsafe managed snapshot")
    return load_snapshot(root, project, launch_id), _sha256(path.read_bytes())


def _replace_ticket(path, ticket):
    fd, temporary_name = tempfile.mkstemp(prefix=".managed-credential-", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(ticket, file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _record(root, project, purpose):
    return _read(root, project) if purpose == "initial" else _read_resume(root, project)


def _resume_binding_ok(root, project, record):
    if record is None:
        return False
    state_path = Path(root) / "runtime" / project / "state.json"
    origin = snapshot_path(root, project, record["origin_launch_id"])
    if state_path.is_symlink() or origin.is_symlink() or not origin.is_file():
        return False
    state = json.loads(state_path.read_text(encoding="utf-8-sig"))
    return (record.get("state_sha256") == _state_hash(state) and
            record.get("snapshot_sha256") == _sha256(origin.read_bytes()) and
            record.get("origin_run_id") == state.get("run_id"))


def prepare_credential(root, project, launch_id, *, purpose="initial", ttl_seconds=30):
    """Create a credential only after the matching authorization is consumed."""
    if purpose not in {"initial", "resume"} or type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 60:
        raise ValueError("Invalid credential purpose or lifetime")
    path = _ticket_path(root, project, launch_id)
    with WorkflowLock(path.parent / "managed_credential_gate"):
        record = _record(root, project, purpose)
        config, snapshot_hash = _snapshot(root, project, launch_id)
        if (record is None or record.get("status") != "used" or
                record.get("project") != project or config.get("mode") != "codex" or
                config.get("max_rounds") != record.get("max_rounds") or
                (purpose == "resume" and not _resume_binding_ok(root, project, record)) or
                _project_fingerprint(root, project, config) != record.get("fingerprint")):
            raise RuntimeError("Consumed authorization and snapshot do not match")
        secret = secrets.token_urlsafe(32)
        run_id = uuid.uuid4().hex
        ticket = {"project": project, "launch_id": launch_id, "purpose": purpose,
                  "run_id": run_id, "fingerprint": record["fingerprint"],
                  "snapshot_hash": snapshot_hash, "authorization_hash": record["token_hash"],
                  "max_rounds": record["max_rounds"], "issued_at": time.time(),
                  "expires_at": time.time() + ttl_seconds, "status": "issued",
                  "secret_hash": _sha256(secret.encode("utf-8"))}
        if purpose == "resume":
            ticket.update({key: record[key] for key in
                           ("origin_launch_id", "origin_run_id", "snapshot_sha256", "state_sha256")})
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_BINARY, 0o600)
        except FileExistsError as exc:
            raise RuntimeError("Managed credential already exists") from exc
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(ticket, file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        _audit(root, project, "managed_credential_issued", record["fingerprint"], launch_id)
        return {"path": str(path), "run_id": run_id, "secret": secret,
                "expires_at": ticket["expires_at"]}


def verify_and_consume_credential(root, project, launch_id, run_id, secret,
                                  *, purpose="initial", max_rounds=None):
    """Child-side verification, with atomic one-time ticket consumption."""
    path = _ticket_path(root, project, launch_id)
    if (purpose not in {"initial", "resume"} or type(max_rounds) is not int or not 1 <= max_rounds <= 100 or
            not isinstance(run_id, str) or not isinstance(secret, str) or
            not secret or len(secret) > 256):
        raise RuntimeError("Invalid managed launch credential")
    with WorkflowLock(path.parent / "managed_credential_gate"):
        record = _record(root, project, purpose)
        try:
            ticket = json.loads(path.read_text(encoding="utf-8"))
            config, snapshot_hash = _snapshot(root, project, launch_id)
            valid = (ticket.get("status") == "issued" and
                     ticket.get("project") == project and ticket.get("launch_id") == launch_id and
                     ticket.get("run_id") == run_id and ticket.get("purpose") == purpose and
                     ticket.get("max_rounds") == max_rounds and
                     type(ticket.get("expires_at")) in (int, float) and
                     ticket["expires_at"] > time.time() and
                     record is not None and record.get("status") == "used" and
                     record.get("project") == project and
                     (purpose != "resume" or
                      (_resume_binding_ok(root, project, record) and
                       all(ticket.get(key) == record.get(key) for key in
                           ("origin_launch_id", "origin_run_id", "snapshot_sha256", "state_sha256")))) and
                     ticket.get("authorization_hash") == record.get("token_hash") and
                     ticket.get("fingerprint") == record.get("fingerprint") and
                     ticket.get("snapshot_hash") == snapshot_hash and
                     config.get("mode") == "codex" and config.get("max_rounds") == max_rounds and
                     ticket.get("fingerprint") == _project_fingerprint(root, project, config) and
                     hmac.compare_digest(ticket.get("secret_hash", ""),
                                         _sha256(secret.encode("utf-8"))))
        except (OSError, ValueError, KeyError, TypeError, RuntimeError):
            valid = False
        if not valid:
            _audit(root, project, "managed_credential_rejected",
                   record.get("fingerprint") if record else None, launch_id)
            raise RuntimeError("Invalid or expired managed launch credential")
        ticket["status"] = "used"
        _replace_ticket(path, ticket)
        _audit(root, project, "managed_credential_used", record["fingerprint"], launch_id)
        return True


def abort_credential(root, project, launch_id):
    """Revoke an issued child credential after parent-side launch failure."""
    path = _ticket_path(root, project, launch_id)
    with WorkflowLock(path.parent / "managed_credential_gate"):
        if not path.is_file():
            return False
        ticket = json.loads(path.read_text(encoding="utf-8"))
        if ticket.get("status") != "issued":
            return False
        ticket["status"] = "aborted"
        _replace_ticket(path, ticket)
        _audit(root, project, "managed_credential_aborted", ticket.get("fingerprint"), launch_id)
        return True
