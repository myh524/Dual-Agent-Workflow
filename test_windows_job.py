"""Windows process-tree tests use only Python sleepers, never Codex."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


SOURCE = Path(__file__).resolve().parent


class WindowsJobTests(unittest.TestCase):
    @staticmethod
    def prepare_manager_fixture(root):
        """Dummy orchestrators obey the managed launch lock/snapshot contract."""
        config = root / "config"
        config.mkdir()
        (config / "config.json").write_text('{"mode":"mock","max_rounds":5}', encoding="utf-8")
        main = root / "main.py"
        prefix = ("import sys\n"
                  f"sys.path.insert(0, {str(SOURCE)!r})\n"
                  "from pathlib import Path\nfrom workflow_lock import WorkflowLock\n"
                  "_launch_lock = WorkflowLock(Path(__file__).parent / 'runtime' / "
                  "sys.argv[sys.argv.index('--project') + 1]).acquire()\n")
        main.write_text(prefix + main.read_text(encoding="utf-8"), encoding="utf-8")

    def test_nested_job_assignment_for_managed_orchestrator(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.py").write_text(
                "from windows_job import WindowsJob\n"
                "job = WindowsJob()\njob.assign_current()\n",
                encoding="utf-8")
            self.prepare_manager_fixture(root)
            env = os.environ.copy()
            env["PYTHONPATH"] = str(SOURCE)
            code = r'''
import sys
from pathlib import Path
from process_manager import ProcessManager
manager = ProcessManager(Path(sys.argv[1]))
result = manager.start('process_test_nested', mode='mock')
raise SystemExit(manager.processes['process_test_nested'].wait(timeout=10))
'''
            result = subprocess.run([sys.executable, "-c", code, str(root)],
                                    cwd=SOURCE, env=env, capture_output=True,
                                    text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_manager_reaps_grandchild_after_normal_exit_without_status_poll(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.py").write_text(
                "import subprocess, sys\nfrom pathlib import Path\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                "Path(__file__).parent.joinpath('grandchild.pid').write_text(str(p.pid))\n",
                encoding="utf-8")
            self.prepare_manager_fixture(root)
            sys.path.insert(0, str(SOURCE))
            from process_manager import ProcessManager
            manager = ProcessManager(root)
            try:
                manager.start("process_test_reap", mode="mock")
                self.assertEqual(manager.processes["process_test_reap"].wait(timeout=10), 0)
                pid = int((root / "grandchild.pid").read_text())
                self.assertTrue(self.wait_for_exit(pid, 10))
            finally:
                manager.close()

    def test_manager_exit_kills_orchestrator_and_grandchild(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.py").write_text(
                "import subprocess, sys, time\n"
                "from pathlib import Path\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
                "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
                "Path(__file__).parent.joinpath('grandchild.pid').write_text(str(p.pid))\n"
                "time.sleep(30)\n", encoding="utf-8")
            self.prepare_manager_fixture(root)
            owner_code = r'''
import os, sys, time
from pathlib import Path
from process_manager import ProcessManager
root = Path(sys.argv[1])
manager = ProcessManager(root)
result = manager.start('process_test_job', mode='mock')
marker = root / 'grandchild.pid'
for _ in range(500):
    if marker.exists():
        break
    time.sleep(.01)
else:
    raise RuntimeError('grandchild did not start')
print(result['pid'], marker.read_text(), flush=True)
os._exit(17)
'''
            env = os.environ.copy()
            env["PYTHONPATH"] = str(SOURCE)
            owner = subprocess.run([sys.executable, "-c", owner_code, str(root)],
                                   cwd=SOURCE, env=env, capture_output=True,
                                   text=True, timeout=15)
            self.assertEqual(owner.returncode, 17, owner.stderr)
            parent_pid, child_pid = map(int, owner.stdout.split())
            self.assertTrue(self.wait_for_exit(parent_pid, 10))
            self.assertTrue(self.wait_for_exit(child_pid, 10))

    def test_manager_pause_completes_without_killing_early(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "main.py").write_text(
                "import sys, time\nfrom pathlib import Path\n"
                "pause = Path(__file__).parent / 'runtime' / 'process_test_pause' / 'pause.request'\n"
                "for _ in range(500):\n"
                "    if pause.exists():\n"
                "        raise SystemExit(0)\n"
                "    time.sleep(.01)\n"
                "raise SystemExit(3)\n", encoding="utf-8")
            self.prepare_manager_fixture(root)
            sys.path.insert(0, str(SOURCE))
            from process_manager import ProcessManager
            manager = ProcessManager(root)
            try:
                result = manager.start("process_test_pause", mode="mock")
                self.assertTrue(manager.status("process_test_pause")["managed_running"])
                self.assertTrue(manager.request_pause("process_test_pause")["pause_requested"])
                self.assertEqual(manager.processes["process_test_pause"].wait(timeout=10), 0)
                self.assertFalse(manager.status("process_test_pause")["managed_running"])
            finally:
                manager.close()

    def launch_owner(self, abrupt):
        code = r'''
import os, subprocess, sys
from windows_job import WindowsJob
job = WindowsJob()
job.assign_current()
child = subprocess.Popen([sys.executable, '-c',
    'import time; time.sleep(30)'], stdin=subprocess.DEVNULL,
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
print(child.pid, flush=True)
if sys.argv[1] == 'abrupt':
    os._exit(17)
child.wait(timeout=35)
'''
        return subprocess.Popen([sys.executable, "-c", code,
                                 "abrupt" if abrupt else "normal"],
                                cwd=SOURCE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)

    def test_abrupt_owner_exit_kills_child(self):
        parent = self.launch_owner(True)
        try:
            pid = int(parent.stdout.readline().strip())
            self.assertEqual(parent.wait(timeout=10), 17)
            self.assertTrue(self.wait_for_exit(pid, 10))
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait()
            parent.stdout.close()
            parent.stderr.close()

    def test_unrelated_process_survives_job_close(self):
        unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        try:
            parent = self.launch_owner(True)
            pid = int(parent.stdout.readline().strip())
            self.assertEqual(parent.wait(timeout=10), 17)
            self.assertTrue(self.wait_for_exit(pid, 10))
            self.assertIsNone(unrelated.poll())
        finally:
            unrelated.kill()
            unrelated.wait()
            parent.stdout.close()
            parent.stderr.close()

    def test_normal_completion_reaps_owned_child(self):
        code = r'''
import subprocess, sys
from windows_job import WindowsJob, popen_in_job
job = WindowsJob()
child = popen_in_job(job, [sys.executable, '-c', 'print(42)'],
                     stdout=subprocess.PIPE, text=True)
print(child.communicate(timeout=10)[0].strip())
job.close()
'''
        result = subprocess.run([sys.executable, "-c", code], cwd=SOURCE,
                                capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "42")

    @staticmethod
    def wait_for_exit(pid, timeout):
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k.OpenProcess(0x00100000, False, pid)
        if not handle:
            return True
        try:
            return k.WaitForSingleObject(handle, int(timeout * 1000)) == 0
        finally:
            k.CloseHandle(handle)


if __name__ == "__main__":
    unittest.main()
