"""Constrained project catalog and per-project role settings."""
import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,79}\Z")
EFFORTS = {"minimal", "low", "medium", "high", "xhigh"}
ROLES = ("reviewer", "executor")


def validate_name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError("Invalid project name")
    return name


def catalog(root):
    root = Path(root)
    names = set()
    for parent in (root / "projects", root / "runtime"):
        if parent.is_dir():
            for item in parent.iterdir():
                if item.is_dir() and not item.is_symlink() and NAME.fullmatch(item.name):
                    names.add(item.name)
    return sorted(names)


def create_project(root, name):
    name = validate_name(name)
    root = Path(root)
    if name in catalog(root):
        raise FileExistsError("Project already exists")
    parent = root / "projects"
    if parent.is_symlink():
        raise ValueError("Unsafe project directory")
    parent.mkdir(exist_ok=True)
    (parent / name).mkdir()
    return {"project": name, "ready_for_codex": False}


def settings_path(root, name):
    validate_name(name)
    parent = Path(root) / "config" / "project_overrides"
    if parent.is_symlink():
        raise ValueError("Unsafe settings directory")
    path = parent / (name + ".json")
    if path.is_symlink():
        raise ValueError("Unsafe settings file")
    return path


def read_settings(root, name):
    path = settings_path(root, name)
    raw = path.read_bytes() if path.is_file() else b""
    base = json.loads((Path(root) / "config" / "config.json").read_text(encoding="utf-8-sig"))
    override = json.loads(raw) if raw else {}
    roles = {role: {key: override.get(role, {}).get(key, base.get(role, {}).get(key))
                    for key in ("model", "reasoning_effort")} for role in ROLES}
    return {"project": name, "roles": roles,
            "revision": hashlib.sha256(raw).hexdigest(),
            "source": "project override" if raw else "global defaults",
            "takes_effect": "next start or resume"}


def save_settings(root, name, roles, revision):
    if name not in catalog(root):
        raise FileNotFoundError("Unknown project")
    if not isinstance(roles, dict) or set(roles) != set(ROLES):
        raise ValueError("Both role settings are required")
    for role in ROLES:
        values = roles[role]
        if not isinstance(values, dict) or set(values) != {"model", "reasoning_effort"}:
            raise ValueError("Model and reasoning_effort are required")
        if not isinstance(values["model"], str) or not MODEL.fullmatch(values["model"]):
            raise ValueError("Invalid model identifier")
        if (not isinstance(values["reasoning_effort"], str) or
                values["reasoning_effort"] not in EFFORTS):
            raise ValueError("Invalid reasoning_effort")
    path = settings_path(root, name)
    if revision != read_settings(root, name)["revision"]:
        raise RuntimeError("Settings changed; reload and retry")
    path.parent.mkdir(exist_ok=True)
    payload = json.dumps(roles, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    fd, temporary = tempfile.mkstemp(prefix=".settings-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(payload)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return read_settings(root, name)
