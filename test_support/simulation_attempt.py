"""Cross-process test harness; never imports main or CodexRunner."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from authorized_launch_simulation import simulate_start


if __name__ == "__main__":
    try:
        simulate_start(sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]))
    except (OSError, ValueError, RuntimeError):
        raise SystemExit(2)
