#!/usr/bin/env python3
"""
Kyle's side of Adam's self-management filter. Runs on Adam's Pi as root,
usually through award.sh / review.sh / alerts.sh on Kyle's computer.

  selfctl.py status                 — bank, session, today's summary, what's waiting
  selfctl.py award N                — add N min to Adam's free-time bank
  selfctl.py take N                 — remove N min from the bank
  selfctl.py end                    — end his running session (unused minutes refunded)
  selfctl.py review                 — interactive: 🚨 alerts, requests, then the hard file
  selfctl.py pending [--json]       — open alerts + pending requests (for notifications)
  selfctl.py rule DOMAIN MODE [P]   — set a rule (forever_block forever_allow free_time_only
                                      daily_minutes N | window HH:MM-HH:MM | ignore)
  selfctl.py unrule DOMAIN          — remove a rule
  selfctl.py rules                  — list rules
  selfctl.py check DOMAIN           — how the filter scores a site right now
  selfctl.py hardlog                — print the weekly review file
  selfctl.py sealed                 — print the sealed adult log (only when you ask)
"""

import json
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bank                  # noqa: E402
import filter_engine as fe   # noqa: E402
import inbox                 # noqa: E402

USER = "adam"


def tell_adam(title: str, body: str):
    try:
        import enforcer
        enforcer._notify(USER, title, body)
    except Exception:
        pass


def _mins(secs: int) -> str:
    h, m = divmod(int(secs) // 60, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


# ── status ───────────────────────────────────────────────────────────────────

def cmd_status():
    d = bank.load()
    print(f"Bank: {bank.balance_minutes(d)} min saved")
    if bank.active(d):
        print(f"Free time RUNNING until {bank.session_end(d):%a %-I:%M %p} "
              f"({_mins(bank.session_left_seconds(d))} left)")
    else:
        print("Free time: not running (normal mode)")

    today = str(date.today())
    usage = _read("/var/lib/adam-control/usage.json")
    print(f"\nToday: on the computer {_mins(usage.get(f'session:{USER}:{today}', 0))}, "
          f"free-time session {_mins(usage.get(f'free:{USER}:{today}', 0))}")
    apps = sorted(((k.split(':')[1], v) for k, v in usage.items()
                   if k.startswith("app:") and k.endswith(today)), key=lambda x: -x[1])
    if apps:
        print("Apps: " + ", ".join(f"{a} {_mins(s)}" for a, s in apps))
    act = _read("/var/lib/adam-control/activity_state.json")
    if act.get("vpn"):
        print(f"⚠ VPN running now: {act['vpn']} (his traffic may skip tracking)")

    sites = _read("/var/lib/adam-control/site_usage.json")
    ranked = sorted(((len(set(b)), k.rsplit(':', 1)[0]) for k, b in sites.items()
                     if k.endswith(today) and b), key=lambda x: -x[0])
    by_cat = {}
    for m, s in ranked:
        c = fe.category_of(s)
        by_cat[c] = by_cat.get(c, 0) + m
    if by_cat:
        print("By category (site-minutes, overlapping): " +
              ", ".join(f"{c} {m}m" for c, m in sorted(by_cat.items(), key=lambda x: -x[1])))
    if ranked:
        print("Top sites: " + ", ".join(f"{s} {m}m" for m, s in ranked[:12]))

    a, r, h = inbox.alerts(open_only=True), inbox.requests_list(pending_only=True), fe.hard_log_entries()
    print(f"\nWaiting for you: {len(a)} 🚨 alert(s), {len(r)} request(s), {len(h)} site(s) in the hard file"
          + ("  →  ./review.sh" if a or r or h else ""))


def _read(path):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return {}


# ── review ───────────────────────────────────────────────────────────────────

RULE_KEYS = ("  b = block forever   a = allow forever   f = free time only\n"
             "  m = N min per day   w = time window     s = stop asking (allowed, never logged)\n"
             "  Enter = decide later   q = quit")


def _ask(prompt: str) -> str:
    try:
        return input(prompt).strip()
    except EOFError:
        return "q"


def _apply_rule_key(key: str, domain: str, note: str) -> str:
    """Turn a review key into a rule. Returns a description, '' to skip, or 'q'."""
    modes = {"b": "forever_block", "a": "forever_allow", "f": "free_time_only", "s": "ignore"}
    if key == "q":
        return "q"
    if key in modes:
        ok, msg = inbox.set_rule(domain, modes[key], "", note)
        return msg if ok else f"(error: {msg})"
    if key == "m":
        n = _ask("    minutes per day: ")
        ok, msg = inbox.set_rule(domain, "daily_minutes", n, note)
        return msg if ok else f"(error: {msg})"
    if key == "w":
        w = _ask("    window (e.g. 16:00-18:00): ")
        ok, msg = inbox.set_rule(domain, "window", w, note)
        return msg if ok else f"(error: {msg})"
    return ""


def cmd_review():
    # 1. 🚨 alerts
    for a in inbox.alerts(open_only=True):
        print("\n" + "═" * 70)
        print(f"🚨 {a['when'].replace('T', ' ')}  {a['domain']}  (score {a['score']}, {', '.join(a['tags'])})")
        if a.get("page"):
            print(f"   while on: {a['page']}")
        print(f"   blocked because: {a['why']}")
        if a.get("pass_until"):
            print(f"   he got a 10-min pass until {a['pass_until'][11:16]}"
                  + (" (expired)" if a["status"] == "expired-pass" else ""))
        if a.get("adult"):
            print("   ⚠ ADULT-SUSPECT — no pass given. Sealed log entry:")
            print(f"     {a.get('sealed_entry') or '(none recorded)'}")
            print("  a = allow forever (it's a false alarm)   k = keep blocked   Enter = later   q = quit")
        else:
            print(RULE_KEYS.replace("Enter = decide later", "k = keep as is   Enter = later"))
        key = _ask("  > ").lower()
        if key == "q":
            return
        if key == "k":
            inbox.close_alert(a["id"], "denied")
            tell_adam("🚨 Kyle looked", f"{a['root']} stays blocked.")
            print("   kept blocked")
            continue
        if a.get("adult") and key not in ("a", ""):
            continue
        res = _apply_rule_key(key, a["root"], "from 🚨 alert")
        if res and res != "q":
            inbox.close_alert(a["id"], "approved" if key in ("a", "s", "m", "w") else "denied")
            tell_adam("🚨 Kyle decided", res)
            print("   " + res)

    # 2. Requests
    for r in inbox.requests_list(pending_only=True):
        print("\n" + "═" * 70)
        print(f"📝 {r['when'].replace('T', ' ')}  {r['domain']}: {inbox.describe(r['mode'], r['params'])}")
        if r.get("reason"):
            print(f"   reason: {r['reason']}")
        key = _ask("  y = approve   n = deny   Enter = later   q = quit\n  > ").lower()
        if key == "q":
            return
        if key == "y":
            ok, msg = inbox.answer_request(r["id"], True)
            tell_adam("✅ Request approved", msg.split(": ", 1)[-1])
            print("   " + msg)
        elif key == "n":
            why = _ask("    reason for Adam (optional): ")
            ok, msg = inbox.answer_request(r["id"], False, why)
            tell_adam("❌ Request denied", f"{r['domain']}" + (f" — {why}" if why else ""))
            print("   " + msg)

    # 3. Hard file
    entries = fe.hard_log_entries()
    if not entries:
        print("\nHard file is empty. Nothing to review.")
        return
    print(f"\n{len(entries)} site(s) in the hard file (newest first).")
    print(RULE_KEYS)
    for e in reversed(entries):
        print("\n" + "─" * 70)
        print(f"{e['date']} {e['time']}  {e['site']}   score {e['score']}  [{e['status']}]  {e['tags']}"
              + (f"   while on {e['while_on']}" if e["while_on"] else ""))
        res = _apply_rule_key(_ask("  > ").lower(), e["site"], "weekly review")
        if res == "q":
            return
        if res:
            print("   " + res)


# ── notifications feed ───────────────────────────────────────────────────────

def cmd_pending(as_json: bool):
    items = []
    for a in inbox.alerts(open_only=True):
        if a["status"] != "new":
            continue
        items.append({"id": "a" + a["id"], "title": "🚨 Adam: look now",
                      "body": f"{a['domain']}" + (f" (while on {a['page']})" if a.get("page") else "")
                              + (" — adult-suspect, no pass given" if a.get("adult") else
                                 " — he has a 10-min pass" if a.get("pass_until") else "")})
    for r in inbox.requests_list(pending_only=True):
        items.append({"id": "r" + r["id"], "title": "📝 Adam asks",
                      "body": f"{r['domain']}: {inbox.describe(r['mode'], r['params'])}"
                              + (f" — {r['reason']}" if r.get("reason") else "")})
    if as_json:
        print(json.dumps(items))
    else:
        for i in items:
            print(f"{i['title']}: {i['body']}")
        if not items:
            print("Nothing waiting.")


# ── main ─────────────────────────────────────────────────────────────────────

def main():
    a = sys.argv[1:]
    cmd = a[0] if a else "status"
    if cmd == "status":
        cmd_status()
    elif cmd in ("award", "take") and len(a) >= 2 and a[1].isdigit():
        n = int(a[1]) * (1 if cmd == "award" else -1)
        d = bank.award(n)
        bal = bank.balance_minutes(d)
        print(f"{'Added' if n > 0 else 'Removed'} {abs(n)} min. Bank: {bal} min."
              + (" (Free time is running now.)" if bank.active(d) else ""))
        if n > 0:
            tell_adam(f"🎉 Kyle awarded {n} min of free time",
                      f"You have {bal} min in your bank. Start it from your status page whenever you want.")
    elif cmd == "end":
        ok, msg = bank.end("Kyle")
        print(msg.replace("your bank", "his bank"))
        if ok:
            tell_adam("⏹ Kyle ended free time", msg)
    elif cmd == "review":
        cmd_review()
    elif cmd == "pending":
        cmd_pending("--json" in a)
    elif cmd == "rule" and len(a) >= 3:
        ok, msg = inbox.set_rule(a[1], a[2], a[3] if len(a) > 3 else "", "set by Kyle")
        print(msg)
    elif cmd == "unrule" and len(a) >= 2:
        print(inbox.remove_rule(a[1])[1])
    elif cmd == "rules":
        for r in sorted(fe.rules().values(), key=lambda x: x["domain"]):
            print(f"{r['domain']:32} {inbox.describe(r['mode'], r['params']):24} {r['date']}  {r['note']}")
    elif cmd == "check" and len(a) >= 2:
        v = fe.check(a[1], a[1])
        print(f"{v['domain']}: {v['action'].upper()}  score {v['score']}  tags {v['tags']}  "
              f"category {v['category']}" + (f"  — {v['why']}" if v["why"] else ""))
    elif cmd == "hardlog":
        for e in fe.hard_log_entries():
            print("\t".join(e.values()))
    elif cmd == "sealed":
        try:
            print(fe.SEALED_LOG.read_text() or "(empty)")
        except OSError:
            print("(empty)")
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
