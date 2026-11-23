"""Read-only real-project readiness check. Never invokes Codex."""
import hashlib
import json
from pathlib import Path

from launch_safety import effective_config, real_launch_available, validate_real_project, validate_runtime_config
from project_store import validate_name
from workflow_lock import WorkflowLock, WorkflowLockedError

MAX_FILES = 5000
MAX_BYTES = 50 * 1024 * 1024


def _project_fingerprint(root, project, config):
    root = Path(root)
    digest = hashlib.sha256()
    digest.update(json.dumps({"project": project, "config": config}, sort_keys=True,
                             ensure_ascii=False).encode("utf-8"))
    paths = [root / "projects" / project / name for name in ("objective.md", "master_plan.md")]
    for role in ("reviewer", "executor"):
        paths.extend(root / config[role][key] for key in ("role_file", "schema_file"))
    workspace = root / "workspace" / project
    if workspace.is_dir():
        paths.extend(path for path in workspace.rglob("*") if ".git" not in path.relative_to(workspace).parts)
    if len(paths) > MAX_FILES:
        raise RuntimeError("Workspace has too many files for Dry Run")
    total = 0
    for path in sorted(paths, key=lambda item: str(item)):
        if path.is_symlink():
            raise RuntimeError("Workspace contains a link")
        if path.is_dir():
            continue
        if not path.is_file():
            raise RuntimeError("Workspace contains an unsupported entry")
        size = path.stat().st_size
        total += size
        if total > MAX_BYTES:
            raise RuntimeError("Workspace is too large for Dry Run")
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        with path.open("rb") as file:
            for chunk in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def dry_run(root, project, manager, max_rounds=None):
    """Return public checks and a fingerprint, without creating runtime files."""
    validate_name(project)
    root = Path(root)
    checks = []

    def check(name, action):
        try:
            action()
            checks.append({"name": name, "ok": True, "message": "通过"})
            return True
        except (OSError, ValueError, RuntimeError, KeyError, TypeError) as exc:
            checks.append({"name": name, "ok": False, "message": str(exc)})
            return False

    config = None
    def configuration():
        nonlocal config
        base = json.loads((root / "config" / "config.json").read_text(encoding="utf-8-sig"))
        rounds = base.get("max_rounds", 10) if max_rounds is None else max_rounds
        if type(rounds) is not int or not 1 <= rounds <= 100:
            raise ValueError("Invalid max_rounds")
        config = effective_config(root, project, "codex", rounds)
        validate_runtime_config(config)

    check("配置", configuration)
    if config is not None:
        check("项目文件、模型与沙箱", lambda: validate_real_project(root, project, config))
    else:
        checks.append({"name": "项目文件、模型与沙箱", "ok": False, "message": "配置不可用"})

    workspace = root / "workspace" / project
    def workspace_check():
        if workspace.is_symlink() or (workspace.exists() and not workspace.is_dir()):
            raise RuntimeError("Unsafe workspace")
    check("工作区", workspace_check)

    def process_check():
        status = manager.status(project)
        if status["managed_running"]:
            raise RuntimeError("Project process is running")
        runtime = root / "runtime" / project
        if (runtime / "workflow.lock").is_file():
            try:
                with WorkflowLock(runtime):
                    pass
            except WorkflowLockedError as exc:
                raise RuntimeError("Project workflow is running") from exc
    check("进程", process_check)

    def state_check():
        state = manager.read_state(project)
        if state:
            raise RuntimeError("Project already has state: " + str(state.get("status", "unknown")))
    check("保存状态", state_check)

    ready = all(item["ok"] for item in checks)
    fingerprint = None
    if ready:
        ready = check("工程指纹", lambda: None)
        try:
            fingerprint = _project_fingerprint(root, project, config)
        except (OSError, RuntimeError, ValueError) as exc:
            checks[-1] = {"name": "工程指纹", "ok": False, "message": str(exc)}
            ready = False
    return {"project": project, "ready": ready, "checks": checks,
            "fingerprint": fingerprint,
            "config": ({role: {key: config[role].get(key) for key in ("model", "reasoning_effort", "sandbox")}
                        for role in ("reviewer", "executor")} if config else None),
            "max_rounds": config.get("max_rounds") if config else None,
            "real_launch_enabled": real_launch_available()}
