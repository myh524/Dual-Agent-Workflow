"""Cross-process resume token probe; no child workflow is started."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from process_manager import ProcessManager
from resume_authorization import consume_resume


if __name__ == "__main__":
    try:
        root = Path(sys.argv[1])
        consume_resume(root, sys.argv[2], sys.argv[3], sys.argv[4], ProcessManager(root))
    except (OSError, RuntimeError, ValueError, IndexError):
        raise SystemExit(2)
