"""Private DACL for a newly created project runtime directory only."""
import csv
import io
import subprocess
import uuid
from pathlib import Path

from project_store import validate_name


def _run(command):
    try:
        return subprocess.run(command, capture_output=True, text=True,
                              errors="replace", timeout=15, check=True).stdout
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("Windows ACL operation failed; inspect the new directory before use") from exc


def _current_sid():
    rows = list(csv.reader(io.StringIO(_run(["whoami", "/user", "/fo", "csv", "/nh"]))))
    if len(rows) != 1 or len(rows[0]) != 2 or not rows[0][1].startswith("S-1-5-"):
        raise RuntimeError("Could not determine current Windows user SID")
    return rows[0][1]


def _require_no_broad_ace(path):
    acl = _run(["icacls", str(path)]).lower()
    if ("authenticated users:" in acl or "builtin\\users:" in acl or
            "everyone:" in acl):
        raise RuntimeError("Existing runtime ACL requires migration")


def ensure_private_runtime(root, project):
    """Restrict a *new* per-project directory; never rewrite an existing DACL."""
    validate_name(project)
    root = Path(root).resolve()
    runtime = root / "runtime"
    target = runtime / project
    if runtime.is_symlink() or target.is_symlink() or not target.resolve().is_relative_to(root):
        raise RuntimeError("Unsafe runtime path")
    if target.exists():
        if not target.is_dir():
            raise RuntimeError("Runtime path is not a directory")
        _require_no_broad_ace(target)
        return {"created": False, "path": target, "backup": None,
                "note": "Existing DACL was not changed; inspect before real use"}
    runtime.mkdir(parents=True, exist_ok=True)
    sid = _current_sid()
    target.mkdir(exist_ok=False)
    backup_dir = runtime / "acl_backups"
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / f"{project}-{uuid.uuid4().hex}.acl"
    _run(["icacls", str(target), "/save", str(backup)])
    _run(["icacls", str(target), "/grant:r",
          f"*{sid}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F",
          "*S-1-5-32-544:(OI)(CI)F"])
    _run(["icacls", str(target), "/inheritance:r"])
    _require_no_broad_ace(target)
    return {"created": True, "path": target, "backup": backup,
            "note": "New directory restricted; parent and cross-user access still require review"}
