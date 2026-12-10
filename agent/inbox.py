"""
Adam ⇄ Kyle messages for the self-management filter:

  🚨 alerts   — Adam presses "Hey Brother, look now" on a blocked site.
                Non-adult: he gets a 10-minute pass while Kyle decides.
                Adult-suspect: no pass; Kyle is shown that sealed entry.
                Self-blocked (his own free-time list): refused.
  requests    — Adam asks for a standing rule ("fandom.com 30 min/day",
                "scratch.mit.edu 16:00-18:00", free-time-only, forever allow).
  rulings     — Kyle's decisions, written to rules.txt (one line per site).

Kyle's side is selfctl.py (run over ssh by review.sh / award.sh).
Adam's side is the status page (status_server.py).
"""

import json
import re
import secrets
import time
from datetime import date, datetime

import filter_engine as fe

ALERTS_FILE   = fe.STATE_DIR / "alerts.json"
REQUESTS_FILE = fe.STATE_DIR / "requests.json"
PASS_MINUTES  = 10

_DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def _load(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def _save(path, data):
    fe._atomic_write(path, json.dumps(data, indent=2), mode=0o600)


def _now_iso():
    return datetime.now().replace(microsecond=0).isoformat()


def clean_domain(text: str) -> str:
    """Accept 'https://www.Fandom.com/wiki/x' and return 'fandom.com' (or '')."""
    text = (text or "").strip().lower()
    text = re.sub(r"^[a-z]+://", "", text)
    d = fe.normalize(text)
    return d if _DOMAIN_RE.match(d) else ""


# ── 🚨 alerts ─────────────────────────────────────────────────────────────────

def raise_alert(domain: str, page: str = "") -> tuple:
    """Adam pressed 🚨. Returns (ok, message_for_adam)."""
    domain = clean_domain(domain)
    if not domain:
        return False, "That doesn't look like a website address."
    page = clean_domain(page)
    v = fe.check(domain)
    tags = v["tags"]
    if v["action"] == "allow":
        return False, f"{domain} isn't blocked right now."
    if "user-self-blocked" in tags:
        return False, ("You put this site on your own free-time block list. "
                       "It stays blocked for this session; edit your list for next time.")

    adult = v["log"] == "sealed"
    forever = "forever-block" in tags
    root = v["root"]
    with fe.locked(ALERTS_FILE):
        alerts = _load(ALERTS_FILE, [])
        today = str(date.today())
        # One pass per site per day while Kyle hasn't decided; pressing again re-pings.
        used_today = any(a["root"] == root and a["when"].startswith(today) and a.get("pass_until")
                         for a in alerts)
        give_pass = not adult and not forever and not used_today
        a = {"id": secrets.token_hex(3), "when": _now_iso(), "domain": domain, "root": root,
             "page": page, "score": v["score"], "tags": tags, "why": v["why"],
             "adult": adult, "status": "new", "pass_until": None}
        if adult:
            a["sealed_entry"] = _sealed_entry_for(root)
        if give_pass:
            until = time.time() + PASS_MINUTES * 60
            a["pass_until"] = datetime.fromtimestamp(until).replace(microsecond=0).isoformat()
            with fe.locked(fe.PASSES_FILE):
                p = _load(fe.PASSES_FILE, {})
                p[root] = {"until": until, "alert": a["id"]}
                _save(fe.PASSES_FILE, p)
        alerts.append(a)
        _save(ALERTS_FILE, alerts[-300:])

    if adult:
        return True, "Kyle has been asked to look. Sites flagged as possibly adult don't get a 10-minute pass."
    if forever:
        return True, "Kyle has been asked to look again. He blocked this site for good before, so there's no 10-minute pass."
    if not give_pass:
        return True, "Kyle has been pinged again. You already used today's 10-minute pass for this site."
    return True, (f"Kyle has been pinged. You have {PASS_MINUTES} minutes on {root} while he decides. "
                  "Reload the page.")


def _sealed_entry_for(root: str) -> str:
    try:
        lines = fe.SEALED_LOG.read_text().splitlines()
    except OSError:
        return ""
    # sealed line: date \t time \t site \t rank \t word \t while_on
    hits = [l for l in lines if len(l.split("\t")) > 2 and fe.suffix_match(l.split("\t")[2], root)]
    return hits[-1] if hits else ""


def expire_passes() -> list:
    """Drop expired passes; mark their alerts 'expired-pass'. Returns expired roots."""
    now = time.time()
    with fe.locked(fe.PASSES_FILE):
        p = _load(fe.PASSES_FILE, {})
        gone = {d: e for d, e in p.items() if float(e.get("until", 0)) <= now}
        if not gone:
            return []
        for d in gone:
            del p[d]
        _save(fe.PASSES_FILE, p)
    with fe.locked(ALERTS_FILE):
        alerts = _load(ALERTS_FILE, [])
        ids = {e.get("alert") for e in gone.values()}
        for a in alerts:
            if a["id"] in ids and a["status"] == "new":
                a["status"] = "expired-pass"
        _save(ALERTS_FILE, alerts)
    return list(gone)


def alerts(open_only: bool = False) -> list:
    al = _load(ALERTS_FILE, [])
    return [a for a in al if a["status"] in ("new", "expired-pass")] if open_only else al


def close_alert(alert_id: str, status: str):
    with fe.locked(ALERTS_FILE):
        al = _load(ALERTS_FILE, [])
        for a in al:
            if a["id"] == alert_id:
                a["status"] = status
        _save(ALERTS_FILE, al)


# ── Requests ─────────────────────────────────────────────────────────────────

REQUEST_TYPES = ("daily_minutes", "window", "free_time_only", "forever_allow")


def validate_rule(mode: str, params: str) -> tuple:
    """Returns (ok, cleaned_params_or_error)."""
    params = (params or "").strip()
    if mode == "daily_minutes":
        if not params.isdigit() or int(params) <= 0 or int(params) > 1440:
            return False, "Minutes per day must be a number from 1 to 1440."
        return True, str(int(params))
    if mode == "window":
        m = re.fullmatch(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})", params)
        if not m:
            return False, "Use a time window like 16:00-18:00."
        h1, m1, h2, m2 = map(int, m.groups())
        if not (h1 < 24 and h2 < 24 and m1 < 60 and m2 < 60):
            return False, "Those aren't real times."
        if (h2, m2) <= (h1, m1):
            return False, "The end time has to be after the start time."
        return True, f"{h1:02d}:{m1:02d}-{h2:02d}:{m2:02d}"
    if mode in ("free_time_only", "forever_allow", "forever_block", "ignore"):
        return True, ""
    return False, "Unknown rule type."


def add_request(domain: str, mode: str, params: str, reason: str) -> tuple:
    domain = clean_domain(domain)
    if not domain:
        return False, "Enter a website, like fandom.com."
    if mode not in REQUEST_TYPES:
        return False, "Pick what you're asking for."
    ok, params = validate_rule(mode, params)
    if not ok:
        return False, params
    reason = (reason or "").strip().replace("\n", " ")[:300]
    with fe.locked(REQUESTS_FILE):
        reqs = _load(REQUESTS_FILE, [])
        if any(r["domain"] == domain and r["status"] == "pending" for r in reqs):
            return False, f"You already have a request waiting for {domain}."
        reqs.append({"id": secrets.token_hex(3), "when": _now_iso(), "domain": domain,
                     "mode": mode, "params": params, "reason": reason,
                     "status": "pending", "answer": ""})
        _save(REQUESTS_FILE, reqs[-300:])
    return True, f"Request sent: {describe(mode, params)} for {domain}. Kyle will be notified."


def requests_list(pending_only: bool = False) -> list:
    r = _load(REQUESTS_FILE, [])
    return [x for x in r if x["status"] == "pending"] if pending_only else r


def answer_request(req_id: str, approve: bool, note: str = "") -> tuple:
    with fe.locked(REQUESTS_FILE):
        reqs = _load(REQUESTS_FILE, [])
        r = next((x for x in reqs if x["id"] == req_id), None)
        if not r:
            return False, "No such request."
        r["status"] = "approved" if approve else "denied"
        r["answer"] = note
        _save(REQUESTS_FILE, reqs)
    if approve:
        set_rule(r["domain"], r["mode"], r["params"], note or "approved request")
    return True, f"{r['status']}: {r['domain']} — {describe(r['mode'], r['params'])}"


def describe(mode: str, params: str) -> str:
    return {
        "daily_minutes": f"{params} min each day",
        "window": f"open {params} each day",
        "free_time_only": "free time only",
        "forever_allow": "always allowed",
        "forever_block": "blocked for good",
        "ignore": "allowed, stop asking",
    }.get(mode, mode)


# ── Kyle's rulings ────────────────────────────────────────────────────────────

RULES_HEADER = ("# Kyle's per-site rulings.  domain | mode | params | date | note\n"
                "# modes: forever_block forever_allow free_time_only daily_minutes window ignore\n")


def set_rule(domain: str, mode: str, params: str = "", note: str = "") -> tuple:
    domain = clean_domain(domain)
    if not domain:
        return False, "Bad domain."
    ok, params = validate_rule(mode, params)
    if not ok:
        return False, params
    with fe.locked(fe.RULES_FILE):
        r = dict(fe._parse_rules(fe.RULES_FILE.read_text()) if fe.RULES_FILE.exists() else {})
        r[domain] = {"domain": domain, "mode": mode, "params": params,
                     "date": str(date.today()), "note": note.replace("|", "/")}
        _write_rules(r)
    _forget_from_hard_log(domain)
    if mode in ("forever_allow", "forever_block"):
        _drop_pass(domain)
    return True, f"{domain}: {describe(mode, params)}"


def remove_rule(domain: str) -> tuple:
    domain = clean_domain(domain)
    with fe.locked(fe.RULES_FILE):
        r = dict(fe._parse_rules(fe.RULES_FILE.read_text()) if fe.RULES_FILE.exists() else {})
        if domain not in r:
            return False, f"No rule for {domain}."
        del r[domain]
        _write_rules(r)
    return True, f"Removed the rule for {domain}."


def _write_rules(r: dict):
    body = "".join(f"{x['domain']} | {x['mode']} | {x['params']} | {x['date']} | {x['note']}\n"
                   for x in sorted(r.values(), key=lambda x: x["domain"]))
    fe._atomic_write(fe.RULES_FILE, RULES_HEADER + body, mode=0o644)


def _forget_from_hard_log(domain: str):
    entries = fe.hard_log_entries()
    keep = [e for e in entries if not fe.suffix_match(e["site"], domain)]
    if len(keep) != len(entries):
        fe.write_hard_log(keep)


def _drop_pass(domain: str):
    with fe.locked(fe.PASSES_FILE):
        p = _load(fe.PASSES_FILE, {})
        for d in [d for d in p if fe.suffix_match(d, domain)]:
            del p[d]
        _save(fe.PASSES_FILE, p)
