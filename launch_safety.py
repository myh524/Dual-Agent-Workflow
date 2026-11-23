"""Preflight and immutable per-launch configuration for managed workflows."""
import json
import os
import re
import tempfile
from pathlib import Path

from project_store import EFFORTS, MODEL, validate_name

LAUNCH_ID = re.compile(r"[0-9]{8}_[0-9]{6}_[0-9]{6}\Z")


def real_launch_available():
    return not bool(os.environ.get("DUAL_AGENT_TEST_MODE"))


def require_codex_opt_in(mode, *, managed=False):
    if mode == "codex" and (not managed or not real_launch_available()):
        raise RuntimeError("Real Codex is disabled without a managed, non-test launch")


def _safe_file(root, relative, label):
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise RuntimeError(f"Invalid {label} path")
    base = Path(root).resolve()
    path = base / relative
    if any(part in {".", ".."} for part in Path(relative).parts):
        raise RuntimeError(f"Invalid {label} path")
    if path.is_symlink() or not path.resolve().is_relative_to(base) or not path.is_file():
        raise RuntimeError(f"Missing or unsafe {label}")
    if path.stat().st_size == 0 or path.stat().st_size > 1024 * 1024:
        raise RuntimeError(f"Empty or oversized {label}")
    try:
        content = path.read_text(encoding="utf-8-sig")
    except UnicodeError as exc:
        raise RuntimeError(f"Invalid UTF-8 in {label}") from exc
    if not content.strip():
        raise RuntimeError(f"Empty {label}")
    return path


def validate_real_project(root, project, config):
    validate_name(project)
    root = Path(root)
    metadata = root / "projects" / project
    workspace = root / "workspace" / project
    if (metadata.is_symlink() or not metadata.is_dir() or workspace.is_symlink() or
            (root / "workspace").is_symlink() or (root / "runtime").is_symlink()):
        raise RuntimeError("Missing or unsafe project directory")
    for name in ("objective.md", "master_plan.md"):
        _safe_file(root, f"projects/{project}/{name}", name)
    for role in ("reviewer", "executor"):
        settings = config.get(role)
        if not isinstance(settings, dict):
            raise RuntimeError(f"Missing {role} configuration")
        if not isinstance(settings.get("model"), str) or not MODEL.fullmatch(settings["model"]):
            raise RuntimeError(f"Invalid {role} model")
        if (not isinstance(settings.get("reasoning_effort"), str) or
                settings["reasoning_effort"] not in EFFORTS):
            raise RuntimeError(f"Invalid {role} reasoning effort")
        expected_sandbox = "read-only" if role == "reviewer" else "workspace-write"
        if settings.get("sandbox") != expected_sandbox:
            raise RuntimeError(f"Invalid {role} sandbox")
        if not isinstance(settings.get("role_file"), str) or not settings["role_file"].startswith("agents/"):
            raise RuntimeError(f"Invalid {role} role file path")
        if not isinstance(settings.get("schema_file"), str) or not settings["schema_file"].startswith("schemas/"):
            raise RuntimeError(f"Invalid {role} schema path")
        _safe_file(root, settings.get("role_file"), f"{role} role file")
        schema = _safe_file(root, settings.get("schema_file"), f"{role} schema")
        try:
            parsed_schema = json.loads(schema.read_text(encoding="utf-8-sig"))
            if not isinstance(parsed_schema, dict):
                raise RuntimeError(f"Invalid {role} schema")
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Invalid {role} schema") from exc


def validate_runtime_config(config):
    for name, minimum, maximum in (("max_rounds", 1, 100),
                                   ("max_revisions_per_task", 0, 20),
                                   ("agent_timeout_seconds", 30, 7200),
                                   ("max_network_retries", 0, 10)):
        value = config.get(name)
        if type(value) is not int or not minimum <= value <= maximum:
            raise RuntimeError(f"Invalid {name}")
    for name in ("stop_on_usage_limit", "pause_on_human_approval"):
        if config.get(name) is not True:
            raise RuntimeError(f"{name} must be enabled")
    if config.get("auto_purchase_credits") is not False:
        raise RuntimeError("auto_purchase_credits must be disabled")


def effective_config(root, project, mode, max_rounds):
    from project_store import read_settings
    config = json.loads((Path(root) / "config" / "config.json").read_text(encoding="utf-8-sig"))
    for role, values in read_settings(root, project)["roles"].items():
        config.setdefault(role, {}).update(values)
    config["mode"] = mode
    config["max_rounds"] = max_rounds
    return config


def snapshot_path(root, project, launch_id):
    validate_name(project)
    if not isinstance(launch_id, str) or not LAUNCH_ID.fullmatch(launch_id):
        raise ValueError("Invalid launch ID")
    return Path(root) / "runtime" / project / f"launch_{launch_id}.json"


def write_snapshot(root, project, launch_id, config):
    path = snapshot_path(root, project, launch_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".launch-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(config, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return path


def load_snapshot(root, project, launch_id):
    path = snapshot_path(root, project, launch_id)
    if path.is_symlink() or not path.is_file():
        raise RuntimeError("Missing or unsafe launch snapshot")
    return json.loads(path.read_text(encoding="utf-8-sig"))
