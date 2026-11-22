"""Pure resume eligibility checks; never starts a real agent."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from launch_safety import effective_config, write_snapshot
from real_resume_policy import assess_real_resume, ResumeDenied


class RealResumePolicyTests(unittest.TestCase):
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
        self.launch_id = "20261122_010101_000001"
        config = effective_config(self.root, self.project, "codex", 3)
        snapshot = write_snapshot(self.root, self.project, self.launch_id, config)
        self.state = {"status": "paused", "phase": "review", "launch_id": self.launch_id,
                      "run_id": "original-run", "snapshot_sha256": hashlib.sha256(snapshot.read_bytes()).hexdigest()}

    def test_paused_resume_requires_fresh_authorization(self):
        result = assess_real_resume(self.root, self.project, self.launch_id, self.state)
        self.assertTrue(result["eligible"])
        self.assertTrue(result["requires_new_authorization"])
        self.state["status"] = "usage_limit"
        self.assertTrue(assess_real_resume(self.root, self.project, self.launch_id, self.state)["eligible"])

    def test_executing_phase_requires_manual_inspection(self):
        self.state["phase"] = "executing"
        with self.assertRaisesRegex(ResumeDenied, "manual inspection"):
            assess_real_resume(self.root, self.project, self.launch_id, self.state)

    def test_snapshot_or_model_drift_rejected(self):
        path = self.root / "runtime/real_one" / f"launch_{self.launch_id}.json"
        path.write_text('{}', encoding="utf-8")
        with self.assertRaises(ResumeDenied):
            assess_real_resume(self.root, self.project, self.launch_id, self.state)
        config = effective_config(self.root, self.project, "codex", 3)
        path.write_text(json.dumps(config), encoding="utf-8")
        self.state["snapshot_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        global_config = self.root / "config/config.json"
        changed = json.loads(global_config.read_text(encoding="utf-8-sig"))
        changed["reviewer"]["model"] = "different-model"
        global_config.write_text(json.dumps(changed), encoding="utf-8")
        with self.assertRaisesRegex(ResumeDenied, "drift"):
            assess_real_resume(self.root, self.project, self.launch_id, self.state)


if __name__ == "__main__":
    unittest.main()
