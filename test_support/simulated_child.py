"""Inert child used only by authorized_launch_simulation."""
import sys
import os
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from authorized_launch_simulation import consume_simulation_ticket


if __name__ == "__main__":
    try:
        nonce = sys.stdin.readline().strip()
        consume_simulation_ticket(sys.argv[1], sys.argv[2], sys.argv[3], nonce,
                                  os.environ.get("DUAL_AGENT_SIMULATION_RUN_ID"))
    except (OSError, ValueError, RuntimeError, IndexError):
        raise SystemExit(2)
