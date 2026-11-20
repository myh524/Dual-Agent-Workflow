import sys
import subprocess
import tempfile

from workflow_lock import WorkflowLock


child_code = """
import sys

from workflow_lock import (
    WorkflowLock,
    WorkflowLockedError
)

try:
    with WorkflowLock(sys.argv[1]):
        print("LOCK_ACQUIRED")
except WorkflowLockedError:
    print("LOCK_REJECTED")
    raise SystemExit(2)
"""


def run_child(runtime):

    return subprocess.run(
        [
            sys.executable,
            "-c",
            child_code,
            runtime
        ],
        capture_output=True,
        text=True,
        timeout=10
    )


with tempfile.TemporaryDirectory() as runtime:

    print("TEST 1: Duplicate process rejection")

    with WorkflowLock(runtime):

        print("Parent process acquired lock")

        result = run_child(runtime)

        print(result.stdout.strip())
        print("Child exit code:", result.returncode)

        assert result.returncode == 2
        assert "LOCK_REJECTED" in result.stdout

    print("PASS: Duplicate process blocked")

    print()
    print("TEST 2: Lock release")

    result = run_child(runtime)

    print(result.stdout.strip())
    print("Child exit code:", result.returncode)

    assert result.returncode == 0
    assert "LOCK_ACQUIRED" in result.stdout

    print("PASS: Lock released correctly")

    print()
    print("TEST 3: Exception recovery")

    try:

        with WorkflowLock(runtime):

            raise ValueError("Simulated failure")

    except ValueError:

        print("Simulated exception handled")

    result = run_child(runtime)

    assert result.returncode == 0

    print("PASS: Lock released after exception")

print()
print("ALL LOCK TESTS PASSED")