#!/usr/bin/python3 -Es
"""
Adam's free-time command (runs through sudo; a sudoers rule allows exactly
this file without a password). It can spend banked time and end a session,
never add time. The same buttons are on the status page (localhost:8765).

  freetime            — status
  freetime start N    — start N minutes of free time from the bank
  freetime end        — end free time now; unused minutes go back to the bank
  freetime status
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bank
import enforcer

USER = "adam"


def _tell(title: str, body: str):
    print(f"{title}: {body}")
    enforcer._notify(USER, title, body)


def status():
    d = bank.load()
    bal = bank.balance_minutes(d)
    if bank.active(d):
        left = (bank.session_left_seconds(d) + 59) // 60
        _tell("▶ Free time is running",
              f"{left} min left (ends {bank.session_end(d):%-I:%M %p}). {bal} min more in the bank.")
    elif bal:
        _tell("⏸ Free time is off", f"{bal} min in your bank. Start some with: freetime start <minutes>")
    else:
        _tell("No free time saved", "Ask Kyle to award some for chores or schoolwork.")


def main():
    a = sys.argv[1:]
    cmd = (a[0] if a else "status").lower()
    if cmd == "start" and len(a) > 1 and a[1].isdigit():
        ok, msg = bank.start(int(a[1]))
        _tell("▶ Free time started" if ok else "Free time", msg)
    elif cmd in ("end", "stop", "pause"):
        ok, msg = bank.end("Adam")
        _tell("⏹ Free time ended" if ok else "Free time", msg)
    elif cmd == "status":
        status()
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
