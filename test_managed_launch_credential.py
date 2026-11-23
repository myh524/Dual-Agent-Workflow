"""Credential protocol tests never execute Codex."""
import hashlib
import json
import tempfile
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from launch_safety import effective_config, write_snapshot
from private_runtime_acl import ensure_private_runtime
from managed_launch_credential import (prepare_credential, verify_and_consume_credential,
                                       abort_credential)
from process_manager import ProcessManager
from preflight import dry_run
from run_authorization import issue, _consume_locked
from workflow_lock import WorkflowLock


class ManagedCredentialTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = "real_one"
        for folder in ("config", "projects/real_one", "workspace/real_one", "agents", "schemas"):
            (self.root / folder).mkdir(parents=True, exist_ok=True)
        source = Path(__file__).resolve().parent
        (self.root / "config/config.json").write_bytes((source / "config/config.json").read_bytes())
        for name in ("objective.md", "master_plan.md"):
            (self.root / "projects/real_one" / name).write_text("small project", encoding="utf-8")
        for name in ("reviewer.md", "executor.md"):
            (self.root / "agents" / name).write_text("role", encoding="utf-8")
        for name in ("review.schema.json", "report.schema.json"):
            (self.root / "schemas" / name).write_text("{}", encoding="utf-8")
        self.manager = ProcessManager(self.root)
        self.launch_id = "20261123_010101_000001"
        ensure_private_runtime(self.root, self.project)
        config = effective_config(self.root, self.project, "codex", 3)
        self.snapshot = write_snapshot(self.root, self.project, self.launch_id, config)
        report = dry_run(self.root, self.project, self.manager, max_rounds=3)
        token = issue(self.root, self.project, report["fingerprint"], self.manager, max_rounds=3)["token"]
        with WorkflowLock(self.root / "config/settings_control"):
            _consume_locked(self.root, self.project, token, self.manager, max_rounds=3)

    def test_valid_once_and_no_secret_in_ticket(self):
        grant = prepare_credential(self.root, self.project, self.launch_id, purpose="initial")
        ticket = Path(grant["path"]).read_text(encoding="utf-8")
        self.assertNotIn(grant["secret"], ticket)
        self.assertTrue(verify_and_consume_credential(self.root, self.project, self.launch_id,
                        grant["run_id"], grant["secret"], purpose="initial", max_rounds=3))
        with self.assertRaises(RuntimeError):
            verify_and_consume_credential(self.root, self.project, self.launch_id,
                                          grant["run_id"], grant["secret"], purpose="initial", max_rounds=3)

    def test_wrong_identity_rounds_and_snapshot_rejected(self):
        grant = prepare_credential(self.root, self.project, self.launch_id, purpose="initial")
        for run_id, rounds in (("wrong", 3), (grant["run_id"], 4)):
            with self.assertRaises(RuntimeError):
                verify_and_consume_credential(self.root, self.project, self.launch_id,
                                              run_id, grant["secret"], purpose="initial", max_rounds=rounds)
        self.snapshot.write_text('{}', encoding="utf-8")
        with self.assertRaises(RuntimeError):
            verify_and_consume_credential(self.root, self.project, self.launch_id,
                                          grant["run_id"], grant["secret"], purpose="initial", max_rounds=3)

    def test_expiry_project_fingerprint_and_launch_id_rejected(self):
        grant = prepare_credential(self.root, self.project, self.launch_id, purpose="initial")
        with patch("managed_launch_credential.time.time", return_value=10**12):
            with self.assertRaises(RuntimeError):
                verify_and_consume_credential(self.root, self.project, self.launch_id,
                                              grant["run_id"], grant["secret"], purpose="initial", max_rounds=3)
        with self.assertRaises(RuntimeError):
            verify_and_consume_credential(self.root, "other_project", self.launch_id,
                                          grant["run_id"], grant["secret"], purpose="initial", max_rounds=3)
        with self.assertRaises(RuntimeError):
            verify_and_consume_credential(self.root, self.project, "20261123_020202_000002",
                                          grant["run_id"], grant["secret"], purpose="initial", max_rounds=3)
        (self.root / "workspace/real_one/changed.txt").write_text("changed", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            verify_and_consume_credential(self.root, self.project, self.launch_id,
                                          grant["run_id"], grant["secret"], purpose="initial", max_rounds=3)

    def test_missing_credential_rejected(self):
        with self.assertRaises(RuntimeError):
            verify_and_consume_credential(self.root, self.project, self.launch_id,
                                          "forged", "wrong", purpose="initial", max_rounds=3)

    def test_ticket_update_does_not_overwrite_predictable_tmp_path(self):
        grant = prepare_credential(self.root, self.project, self.launch_id, purpose="initial")
        hostile = Path(grant["path"]).with_suffix(".tmp")
        hostile.write_text("unrelated", encoding="utf-8")
        self.assertTrue(verify_and_consume_credential(self.root, self.project, self.launch_id,
                        grant["run_id"], grant["secret"], purpose="initial", max_rounds=3))
        self.assertEqual(hostile.read_text(encoding="utf-8"), "unrelated")

    def test_aborted_credential_cannot_start_child(self):
        grant = prepare_credential(self.root, self.project, self.launch_id, purpose="initial")
        abort_credential(self.root, self.project, self.launch_id)
        with self.assertRaises(RuntimeError):
            verify_and_consume_credential(self.root, self.project, self.launch_id,
                                          grant["run_id"], grant["secret"], purpose="initial", max_rounds=3)

    def test_fixed_child_probe_concurrency_has_one_winner(self):
        grant = prepare_credential(self.root, self.project, self.launch_id, purpose="initial")
        child = Path(__file__).resolve().parent / "test_support" / "managed_child_probe.py"
        def run(_):
            return subprocess.run([sys.executable, str(child), str(self.root), self.project,
                                   self.launch_id, grant["run_id"], "3"],
                                  input=grant["secret"] + "\n", text=True,
                                  capture_output=True, timeout=10).returncode
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(run, range(2))), [0, 2])


if __name__ == "__main__":
    unittest.main()
