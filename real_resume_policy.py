"""Read-only eligibility check for future real resume; grants no execution right."""
import hashlib
from pathlib import Path

from launch_safety import (effective_config, load_snapshot, snapshot_path,
                           validate_real_project, validate_runtime_config)
from project_store import validate_name


class ResumeDenied(RuntimeError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def assess_real_resume(root, project, launch_id, state):
    """Require a known paused state and unchanged original run configuration.

    Caller still needs a *new*, purpose-bound authorization before any resume.
    This function does not consume a token or start a process.
    """
    validate_name(project)
    if not isinstance(state, dict) or state.get("status") not in {"paused", "usage_limit"}:
        raise ResumeDenied("state", "Real resume requires paused or usage_limit state")
    if state.get("phase") == "executing":
        raise ResumeDenied("uncertain_execution", "Interrupted execution requires manual inspection")
    if state.get("phase") not in {"review", "execute"}:
        raise ResumeDenied("phase", "Unsafe real resume phase")
    if state.get("launch_id") != launch_id or not isinstance(state.get("run_id"), str) or not state["run_id"]:
        raise ResumeDenied("origin", "Original managed run identity is missing")
    try:
        snapshot = snapshot_path(root, project, launch_id)
        if snapshot.is_symlink() or not snapshot.is_file():
            raise RuntimeError("Missing snapshot")
        digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
        if digest != state.get("snapshot_sha256"):
            raise ResumeDenied("snapshot_changed", "Original configuration snapshot changed")
        config = load_snapshot(root, project, launch_id)
        if config.get("mode") != "codex":
            raise ResumeDenied("mode", "Original run was not real mode")
        validate_runtime_config(config)
        validate_real_project(root, project, config)
        current = effective_config(root, project, "codex", config["max_rounds"])
        if current != config:
            raise ResumeDenied("config_drift", "Real resume configuration drift detected")
    except ResumeDenied:
        raise
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
        raise ResumeDenied("invalid_origin", "Original run configuration is unavailable or unsafe") from exc
    return {"eligible": True, "requires_new_authorization": True,
            "project": project, "launch_id": launch_id, "snapshot_sha256": digest,
            "max_rounds": config["max_rounds"]}
