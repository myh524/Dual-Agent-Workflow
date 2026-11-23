"""Mark a previously paused test state complete without running any Agent."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from state_manager import StateManager
from workflow_lock import WorkflowLock
from managed_child_entry import verify_resume_child


if __name__ == "__main__":
    try:
        verify_resume_child(sys.argv[1], sys.argv[2], sys.argv[4], sys.argv[5],
                            int(sys.argv[6]))
        runtime = Path(sys.argv[1]) / "runtime" / sys.argv[2]
        with WorkflowLock(runtime):
            manager = StateManager(runtime)
            state = manager.load()
            if (state.get("status") not in {"paused", "usage_limit"} or
                    state.get("phase") not in {"review", "execute"} or
                    state.get("launch_id") != sys.argv[3]):
                raise RuntimeError("Unsafe simulated resume state")
            state["status"] = "completed"
            manager.save(state)
            manager.log("SIMULATED_RESUME_COMPLETE", sys.argv[2])
    except (OSError, RuntimeError, ValueError, IndexError):
        raise SystemExit(2)
