"""Read-only Windows ACL inspection. Never changes a DACL."""
import re
import subprocess
from pathlib import Path

from project_store import validate_name

_BROAD = re.compile(r"(?:\\Users:|\\Authenticated Users:|\\Everyone:|Everyone:)", re.I)
_KNOWN_PRIVATE = re.compile(r"(?:\\Administrators:|\\SYSTEM:|S-1-5-18:|S-1-5-32-544:)", re.I)
_WRITE = re.compile(r"\((?:F|M|W|WD|AD|DC|D|WDAC|WO)\)", re.I)
_READ = re.compile(r"\((?:F|M|R|RX|W|WD|AD|DC|D)\)", re.I)


def inspect_runtime_acl(root, project):
    """Report broad Windows access to local launch material, without edits.

    An unknown or localized ACL is reported as unknown and never called safe.
    """
    validate_name(project)
    root = Path(root)
    targets = {"parent": root.parent, "project_root": root,
               "runtime": root / "runtime",
               "project_runtime": root / "runtime" / project,
               "global_config": root / "config" / "config.json"}
    runtime = targets["project_runtime"]
    if runtime.is_dir() and not runtime.is_symlink():
        for name in ("authorization.json", "resume_authorization.json",
                     "authorization_audit.jsonl", "state.json"):
            path = runtime / name
            if path.exists():
                targets[name] = path
        for pattern, label in (("launch_*.json", "snapshot:"),
                               ("managed_credential_*.json", "credential:")):
            for path in runtime.glob(pattern):
                targets[label + path.name] = path
    findings = set()
    checked = []
    for label, path in targets.items():
        if not path.exists() or path.is_symlink():
            findings.add("missing_or_unsafe_path")
            continue
        result = subprocess.run(["icacls", str(path)], capture_output=True,
                                text=True, errors="replace", timeout=10, check=False)
        if result.returncode != 0:
            findings.add("acl_unavailable")
            continue
        checked.append(label)
        lines = [line for line in result.stdout.splitlines() if _BROAD.search(line)]
        ace_seen = False
        for line in result.stdout.splitlines():
            if ":(" in line:
                ace_seen = True
                if not (_BROAD.search(line) or _KNOWN_PRIVATE.search(line)):
                    findings.add("acl_unreviewed")
        if any(_READ.search(line) for line in lines):
            findings.add("broad_read")
        if any(_WRITE.search(line) for line in lines):
            findings.add("broad_write")
        if not ace_seen:
            findings.add("acl_unavailable")
    return {"project": project, "ready": not findings,
            "checked": checked, "findings": sorted(findings),
            "note": "Read-only check; localized or unusual ACE names require manual review"}
