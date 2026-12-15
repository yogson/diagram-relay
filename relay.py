"""Run Diagram Relay directly from a checkout."""
from pathlib import Path
from runpy import run_path
import sys

if __name__ == "__main__":
    entrypoint = Path(__file__).parent / "plugins/diagram-relay/skills/live-diagram/scripts/relay.py"
    sys.path.insert(0, str(entrypoint.parent))
    run_path(str(entrypoint), run_name="__main__")
