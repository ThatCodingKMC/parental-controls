#!/usr/bin/env python3
"""Kyle's terminal summary (self-management mode).
Usage:  sudo python3 /opt/adam-control/status.py   (same as selfctl.py status)"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import selfctl  # noqa: E402

if __name__ == "__main__":
    selfctl.cmd_status()
