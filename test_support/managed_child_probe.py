"""Fixed Python probe for managed child entry. Never imports CodexRunner."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from managed_child_entry import verify_initial_child


if __name__ == "__main__":
    try:
        verify_initial_child(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4],
                             int(sys.argv[5]))
    except (OSError, ValueError, RuntimeError, IndexError):
        raise SystemExit(2)
