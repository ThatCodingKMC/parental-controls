"""
Free-time bank (Adam's spec, Section 6).

  bank.json = {"balance": <seconds banked>,
               "session": {"start": iso, "end": iso, "minutes": n} | null,
               "history": [ {when, what, minutes, by} … last 200 ]}

- Only Kyle adds to the balance (award). Adam can never mint time.
- Adam starts a session by choosing how many banked minutes to spend; they
  come out of the bank and the session runs until start + minutes.
- "End free time" refunds the unused whole minutes to the bank.
- A session that reaches its end simply ends (tick()).
- State is on disk (atomic writes), so a reboot can't mint or lose time.
- Starting a session applies Adam's pending self-block edits (they only take
  effect next session, so the list can't be undone mid-session).
"""

import json
import math
import os
from datetime import datetime, timedelta
from pathlib import Path

import filter_engine as fe

BANK_FILE = fe.BANK_FILE


def _now() -> datetime:
    return datetime.now().replace(microsecond=0)


def load() -> dict:
    try:
        d = json.loads(BANK_FILE.read_text())
    except Exception:
        d = {}
    d.setdefault("balance", 0)
    d.setdefault("session", None)
    d.setdefault("history", [])
    return d


def _save(d: dict):
    d["history"] = d.get("history", [])[-200:]
    fe._atomic_write(BANK_FILE, json.dumps(d, indent=2), mode=0o600)


def _log(d: dict, what: str, minutes: int, by: str):
    d["history"].append({"when": _now().isoformat(), "what": what,
                         "minutes": minutes, "by": by})


def session_end(d: dict = None):
    s = (d or load()).get("session") or {}
    try:
        return datetime.fromisoformat(s["end"])
    except Exception:
        return None


def active(d: dict = None) -> bool:
    end = session_end(d)
    return bool(end and end > _now())


def session_left_seconds(d: dict = None) -> int:
    end = session_end(d)
    return max(0, int((end - _now()).total_seconds())) if end else 0


def balance_minutes(d: dict = None) -> int:
    return int((d or load())["balance"]) // 60


def award(minutes: int, by: str = "Kyle") -> dict:
    """Kyle adds minutes to the bank (negative takes them back)."""
    with fe.locked(BANK_FILE):
        d = load()
        d["balance"] = max(0, int(d["balance"]) + minutes * 60)
        _log(d, "award" if minutes >= 0 else "remove", minutes, by)
        _save(d)
        return d


def start(minutes: int) -> tuple:
    """Adam starts free time. Returns (ok, message)."""
    if minutes <= 0:
        return False, "Enter how many minutes to use."
    with fe.locked(BANK_FILE):
        d = load()
        bal = int(d["balance"]) // 60
        if bal <= 0:
            return False, "No free time saved. Ask Kyle to award some for chores or schoolwork."
        if minutes > bal:
            return False, f"You only have {bal} min saved."
        now = _now()
        if active(d):   # add onto the running session
            end = session_end(d) + timedelta(minutes=minutes)
            d["session"]["end"] = end.isoformat()
            d["session"]["minutes"] = int(d["session"].get("minutes", 0)) + minutes
        else:
            end = now + timedelta(minutes=minutes)
            d["session"] = {"start": now.isoformat(), "end": end.isoformat(),
                            "minutes": minutes}
            _apply_pending_selfblock()
        d["balance"] = int(d["balance"]) - minutes * 60
        _log(d, "start", minutes, "Adam")
        _save(d)
    return True, f"Free time until {end:%-I:%M %p} ({minutes} min). {int(d['balance']) // 60} min left in the bank."


def end(by: str = "Adam") -> tuple:
    """End the session now and refund the unused whole minutes."""
    with fe.locked(BANK_FILE):
        d = load()
        if not active(d):
            d["session"] = None
            _save(d)
            return False, "Free time isn't running."
        refund = session_left_seconds(d) // 60
        d["balance"] = int(d["balance"]) + refund * 60
        d["session"] = None
        _log(d, "end", refund, by)
        _save(d)
    _apply_pending_selfblock()
    return True, f"Free time ended. {refund} min went back to your bank ({int(d['balance']) // 60} min saved)."


def tick() -> bool:
    """Called by the daemon. Clears a session that has run out.
    Returns True if a session just expired."""
    with fe.locked(BANK_FILE):
        d = load()
        if d.get("session") and not active(d):
            d["session"] = None
            _log(d, "expired", 0, "system")
            _save(d)
            expired = True
        else:
            expired = False
    if expired or not active():
        _apply_pending_selfblock()
    return expired


def _apply_pending_selfblock():
    """Self-block edits wait for the next session, then become the active list."""
    p = fe.SELFBLOCK_PENDING
    if p.exists():
        fe._atomic_write(fe.SELFBLOCK_FILE, p.read_text(), mode=0o600)
        p.unlink()


def migrate_old_grant(grant_file: str = "/var/lib/adam-control/grant.json"):
    """One-time: carry time from the old grant system into the bank.
    A running grant becomes a running session; a paused one becomes balance."""
    p = Path(grant_file)
    if not p.exists():
        return None
    try:
        g = json.loads(p.read_text())
    except Exception:
        g = {}
    msg = None
    if g.get("mode") == "free":
        with fe.locked(BANK_FILE):
            d = load()
            if g.get("paused"):
                secs = int(g.get("remaining", 0))
                d["balance"] = int(d["balance"]) + secs
                _log(d, "carried over (paused grant)", secs // 60, "system")
                msg = f"banked {secs // 60} min"
            elif g.get("until"):
                try:
                    until = datetime.fromisoformat(g["until"])
                except Exception:
                    until = None
                if until and until > _now():
                    mins = math.ceil((until - _now()).total_seconds() / 60)
                    d["session"] = {"start": _now().isoformat(),
                                    "end": until.isoformat(), "minutes": mins}
                    _log(d, "carried over (running grant)", mins, "system")
                    msg = f"session running until {until}"
            _save(d)
    os.replace(p, p.with_name("grant.json.migrated"))
    return msg
