"""Fixed-child resume test harness. Never invokes a real Agent."""
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from resume_authorization import consume_resume, _read
from run_authorization import _audit
from launch_safety import effective_config, load_snapshot, write_snapshot
from managed_launch_credential import prepare_credential, abort_credential
from windows_job import WindowsJob, popen_in_job


def simulate_resume(root, project, origin_launch_id, token, manager, timeout=5):
    if os.environ.get("DUAL_AGENT_TEST_MODE") != "mock-only":
        raise RuntimeError("Resume simulation requires mock-only test mode")
    if type(timeout) not in (int, float) or not 0 < timeout <= 10:
        raise ValueError("Invalid resume simulation timeout")
    consume_resume(root, project, origin_launch_id, token, manager)
    record = _read(root, project)
    job = None
    process = None
    credential = None
    new_launch_id = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    try:
        original = load_snapshot(root, project, origin_launch_id)
        rounds = original["max_rounds"]
        write_snapshot(root, project, new_launch_id,
                       effective_config(root, project, "codex", rounds))
        credential = prepare_credential(root, project, new_launch_id, purpose="resume")
        job = WindowsJob()
        child = Path(__file__).resolve().parent / "test_support" / "resume_probe.py"
        process = popen_in_job(job, [sys.executable, str(child), str(root), project,
                                     origin_launch_id, new_launch_id, credential["run_id"],
                                     str(rounds)], cwd=str(root), stdin=subprocess.PIPE,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               text=True)
        process.stdin.write(credential["secret"] + "\n")
        process.stdin.close()
        code = process.wait(timeout=timeout)
        if code != 0:
            raise RuntimeError("Resume test child failed")
        _audit(root, project, "resume_simulation_completed", record["fingerprint"],
               origin_launch_id)
        return {"project": project, "origin_launch_id": origin_launch_id,
                "exit_code": code, "pid": process.pid}
    except BaseException as exc:
        if credential:
            abort_credential(root, project, new_launch_id)
        _audit(root, project, "resume_launch_failed", record["fingerprint"],
               origin_launch_id, reason=type(exc).__name__)
        raise
    finally:
        if job is not None:
            job.close()
        if process is not None and process.poll() is None:
            process.wait(timeout=5)
