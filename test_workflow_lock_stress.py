import os
import sys
import time
import tempfile
import subprocess

from pathlib import Path
from workflow_lock import WorkflowLock


ROOT = Path(__file__).resolve().parent


def wait_for_files(paths, timeout=10):

    start = time.monotonic()

    while time.monotonic() - start < timeout:

        if all(path.exists() for path in paths):
            return

        time.sleep(0.02)

    raise TimeoutError("Child processes did not become ready")


def test_concurrent_lock():

    print("\nTEST 1: Concurrent process locking")

    with tempfile.TemporaryDirectory() as tmp:

        runtime = Path(tmp) / "runtime"
        gate = Path(tmp) / "start.signal"

        ready = [
            Path(tmp) / "ready_a",
            Path(tmp) / "ready_b"
        ]

        child_code = r"""
import sys
import time

from pathlib import Path
from workflow_lock import WorkflowLock, WorkflowLockedError

runtime, gate, ready, hold = sys.argv[1:]

Path(ready).write_text("ready")

while not Path(gate).exists():
    time.sleep(0.01)

try:
    with WorkflowLock(runtime):
        print("LOCK_ACQUIRED", flush=True)
        time.sleep(float(hold))
except WorkflowLockedError:
    print("LOCK_REJECTED", flush=True)
    raise SystemExit(2)
"""

        processes = []

        try:

            for marker in ready:

                process = subprocess.Popen(
                    [
                        sys.executable,
                        "-c",
                        child_code,
                        str(runtime),
                        str(gate),
                        str(marker),
                        "2"
                    ],
                    cwd=str(ROOT),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True
                )

                processes.append(process)

            wait_for_files(ready)

            # 两个子进程都已就绪，现在同时放行
            gate.write_text("GO")

            results = [
                process.communicate(timeout=15)
                for process in processes
            ]

            codes = [p.returncode for p in processes]

            for index, (stdout, stderr) in enumerate(results):

                print(f"Process {index + 1}:")
                print(stdout.strip())

                if stderr:
                    print(stderr)

            assert sorted(codes) == [0, 2], (
                f"Unexpected exit codes: {codes}"
            )

            print("PASS: Exactly one process acquired the lock")

        finally:

            for process in processes:

                if process.poll() is None:
                    process.kill()
                    process.wait()


def test_abrupt_process_exit():

    print("\nTEST 2: Abrupt process termination")

    with tempfile.TemporaryDirectory() as tmp:

        runtime = Path(tmp) / "runtime"
        marker = Path(tmp) / "lock_acquired"

        child_code = r"""
import os
import sys

from pathlib import Path
from workflow_lock import WorkflowLock

lock = WorkflowLock(sys.argv[1])
lock.acquire()

Path(sys.argv[2]).write_text("LOCKED")

# 模拟进程突然崩溃，不执行 Python 清理代码
os._exit(17)
"""

        process = subprocess.Popen(
            [
                sys.executable,
                "-c",
                child_code,
                str(runtime),
                str(marker)
            ],
            cwd=str(ROOT)
        )

        try:

            wait_for_files([marker])

            exit_code = process.wait(timeout=10)

            print("Crash exit code:", exit_code)

            assert exit_code == 17

            # 原进程突然退出后，新进程应能重新获取锁
            with WorkflowLock(runtime):
                print("LOCK_RECOVERED")

            print("PASS: OS released the lock after process death")

        finally:

            if process.poll() is None:
                process.kill()
                process.wait()


if __name__ == "__main__":

    test_concurrent_lock()
    test_abrupt_process_exit()

    print("\nALL STRESS TESTS PASSED")