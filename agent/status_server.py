"""
Adam's status page + buttons (self-management mode).

Served by the daemon (root) on http://localhost:8765 and also written to
/var/lib/adam-control/status.html every cycle (its forms post to localhost,
so they work from the file too).

Adam's controls (Spec v3, Section 7):
  - Start free time (minutes input) / End free time (refunds unused minutes)
  - 🚨 Hey Brother, look now   (/alert — also linked from every block page)
  - Request form               (daily minutes / time window / free-time-only / always allow)
  - Self-block editor          (his free-time block list; changes start next session)
Plus what he can see: bank, session countdown, Kyle's rulings with today's
use, today's usage by category, app time, and "Recently blocked … while on".

Nothing here can add time to the bank — only Kyle can (award.sh).
"""

import html
import http.server
import json
import secrets
import threading
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import bank
import filter_engine as fe
import inbox

PORT = 8765
BASE = f"http://localhost:{PORT}"
STATUS_HTML = "/var/lib/adam-control/status.html"
SITE_FILE = "/var/lib/adam-control/site_usage.json"
USAGE_FILE = "/var/lib/adam-control/usage.json"
BLOCKED_FILE = "/var/lib/adam-control/blocked_recent.json"

TOKEN = secrets.token_urlsafe(16)   # forms must carry it (stops other sites posting here)

CAT_LABEL = {"school": "School", "driving": "Driving", "jobs": "Jobs", "coding": "Coding",
             "gov": "Government", "entertainment": "Entertainment",
             "infrastructure": "Behind-the-scenes", "unknown": "Unknown"}

E = html.escape


def _read(path, default=None):
    try:
        return json.loads(Path(path).read_text())
    except Exception:
        return {} if default is None else default


def _form(action: str, inner: str, cls: str = "") -> str:
    return (f'<form method="post" action="{BASE}{action}" class="{cls}">'
            f'<input type="hidden" name="t" value="{TOKEN}">{inner}</form>')


# ── Sections ─────────────────────────────────────────────────────────────────

def _free_time_html() -> str:
    d = bank.load()
    bal = bank.balance_minutes(d)
    start_form = _form("/start", f'<input type="number" name="minutes" min="1" max="{max(bal, 1)}" '
                       'placeholder="minutes" required> <button class="btn">{label}</button>', "inline")
    if bank.active(d):
        left = (bank.session_left_seconds(d) + 59) // 60
        end = bank.session_end(d)
        box = (f'<div class="status-box counting">▶ Free time is running: <strong>{left} min left</strong> '
               f'(ends {end:%-I:%M %p}). Everything is open except adult sites, sites Kyle blocked '
               f'for good, and your own free-time block list.</div>')
        controls = _form("/end", '<button class="btn end">End free time (save the rest)</button>', "inline")
        if bal:
            controls += start_form.replace("{label}", "Add from bank")
    else:
        box = ('<div class="status-box work">📚 Normal mode: the web is open, except games, '
               'short videos, blocked endings (.pro .fun .gg), free-time-only sites, and adult sites.</div>')
        controls = (start_form.replace("{label}", "Start free time") if bal else
                    '<p class="hint">No free time saved. Ask Kyle to award some for chores or schoolwork.</p>')
    return f"""
    <div class="section">
      <div class="section-title">Free time</div>
      {box}
      <div class="bank">Bank: <strong>{bal} min</strong> saved</div>
      {controls}
    </div>"""


def _rules_html() -> str:
    rows = ""
    for r in sorted(fe.rules().values(), key=lambda x: x["domain"]):
        if r["mode"] == "ignore":
            continue
        extra = ""
        if r["mode"] == "daily_minutes":
            extra = f"{fe.rule_minutes_used(r['domain'])} of {r['params']} min used today"
        rows += (f"<tr><td><code>{E(r['domain'])}</code></td>"
                 f"<td>{E(inbox.describe(r['mode'], r['params']))}</td><td>{E(extra)}</td></tr>")
    if not rows:
        return ""
    return f"""
    <div class="section">
      <div class="section-title">Site rules</div>
      <table><tr><th>Site</th><th>Rule</th><th>Today</th></tr>{rows}</table>
    </div>"""


def _inbox_html() -> str:
    rows = ""
    for r in reversed(inbox.requests_list()[-10:]):
        status = {"pending": "⏳ waiting", "approved": "✅ approved",
                  "denied": "❌ denied"}.get(r["status"], r["status"])
        ans = f" — {E(r['answer'])}" if r.get("answer") else ""
        rows += (f"<tr><td>{E(r['when'][:10])}</td><td><code>{E(r['domain'])}</code></td>"
                 f"<td>{E(inbox.describe(r['mode'], r['params']))}</td><td>{status}{ans}</td></tr>")
    for a in reversed(inbox.alerts()[-10:]):
        status = {"new": "⏳ Kyle pinged", "expired-pass": "⏳ pass ended, waiting",
                  "approved": "✅ allowed", "denied": "❌ kept blocked",
                  "seen": "👀 seen"}.get(a["status"], a["status"])
        rows += (f"<tr><td>{E(a['when'][:10])}</td><td><code>{E(a['domain'])}</code></td>"
                 f"<td>🚨 look now</td><td>{status}</td></tr>")
    if not rows:
        return ""
    return f"""
    <div class="section">
      <div class="section-title">My requests and 🚨 alerts</div>
      <table><tr><th>Date</th><th>Site</th><th>Asked for</th><th>Answer</th></tr>{rows}</table>
    </div>"""


def _request_form_html() -> str:
    inner = """
      <div class="row"><label>Website</label><input name="domain" placeholder="fandom.com" required></div>
      <div class="row"><label>I'm asking for</label>
        <select name="mode">
          <option value="daily_minutes">some minutes each day</option>
          <option value="window">a time window each day</option>
          <option value="free_time_only">free time only</option>
          <option value="forever_allow">always allowed</option>
        </select></div>
      <div class="row"><label>Minutes per day</label><input type="number" name="minutes" min="1" max="1440" placeholder="30"></div>
      <div class="row"><label>Time window</label><input type="time" name="start"> to <input type="time" name="end"></div>
      <div class="row"><label>Why (optional)</label><input name="reason" maxlength="300"></div>
      <button class="btn">Send request to Kyle</button>"""
    return f"""
    <div class="section">
      <div class="section-title">Ask for a site rule</div>
      <p class="hint">Examples: fandom.com — 30 min each day · scratch.mit.edu — 16:00 to 18:00.
      Kyle approves or denies it, and approved rules work automatically.</p>
      {_form("/request", inner)}
    </div>"""


def _selfblock_html() -> str:
    active = "\n".join(fe.selfblock_list())
    pending = fe.SELFBLOCK_PENDING.read_text() if fe.SELFBLOCK_PENDING.exists() else None
    shown = pending if pending is not None else active
    note = ("<p class='hint'>⏳ Your edits are saved and start with your next free-time session.</p>"
            if pending is not None else "")
    inner = (f'<textarea name="list" rows="5" placeholder="crazygames.com">{E(shown)}</textarea>'
             '<button class="btn">Save my list</button>')
    return f"""
    <div class="section">
      <div class="section-title">My free-time block list</div>
      <p class="hint">Sites you want blocked even during free time, so they can't eat it
      (one per line). Changes start next session, and the 🚨 button won't unblock them.</p>
      {note}{_form("/selfblock", inner)}
    </div>"""


def _usage_html() -> str:
    today = str(date.today())
    data = _read(SITE_FILE)
    ranked = sorted(((len(set(b)), k.rsplit(":", 1)[0]) for k, b in data.items()
                     if k.endswith(f":{today}") and b), key=lambda x: -x[0])
    rows = ""
    for m, d in ranked[:40]:
        cat = fe.category_of(d)
        rows += (f"<tr><td><code>{E(d)}</code></td><td>{m}m</td>"
                 f"<td><span class='tag {cat}'>{CAT_LABEL.get(cat, cat)}</span></td></tr>")
    usage = _read(USAGE_FILE)
    apps = sorted(((k.split(":")[1], v // 60) for k, v in usage.items()
                   if k.startswith("app:") and k.endswith(today) and v >= 60), key=lambda x: -x[1])
    app_rows = "".join(f"<tr><td>{E(a)}</td><td>{m}m</td></tr>" for a, m in apps)
    out = ""
    if rows:
        out += f"""
    <div class="section">
      <div class="section-title">Today's sites, by time</div>
      <table><tr><th>Site</th><th>Time</th><th>Type</th></tr>{rows}</table>
    </div>"""
    if app_rows:
        out += f"""
    <div class="section">
      <div class="section-title">Today's apps</div>
      <table><tr><th>App</th><th>Time</th></tr>{app_rows}</table>
    </div>"""
    return out


def _recent_blocks_html(limit: int = 10) -> str:
    data = _read(BLOCKED_FILE)
    cutoff = time.time() - 24 * 3600
    rows = []
    for root, e in sorted(data.items(), key=lambda kv: -kv[1].get("last", 0)):
        if e.get("last", 0) < cutoff or "tags" not in e:   # skip entries from the old system
            continue
        try:
            site = urlsplit(e.get("sample", "")).hostname or root
        except Exception:
            site = root
        page = e.get("page", "")
        when = datetime.fromtimestamp(e["last"]).strftime("%-I:%M %p")
        on = f"<code>{E(page)}</code>" if page else '<span class="dim">—</span>'
        btn = "" if "user-self-blocked" in e["tags"] else (
            f'<a class="mini" title="Hey Brother, look now" '
            f'href="{BASE}/alert?{E(urlencode({"d": site, "p": page}))}">🚨</a>')
        rows.append(f"<tr><td>{when}</td><td><code>{E(site)}</code></td><td>{on}</td>"
                    f"<td>{E(str(e.get('reason', '')))}</td><td>{btn}</td></tr>")
        if len(rows) >= limit:
            break
    body = "".join(rows) or '<tr><td colspan="5" class="dim">Nothing blocked in the last 24 hours.</td></tr>'
    return f"""
    <div class="section">
      <div class="section-title">Recently blocked</div>
      <p class="hint">If a page breaks (a CAPTCHA fails, a login hangs, a page looks wrong), look
      here right after. "Blocked site" is what got stopped; "While on" is the page you were using.
      Press 🚨 to ping Kyle and get 10 minutes on it while he decides.</p>
      <table><tr><th>Time</th><th>Blocked site</th><th>While on</th><th>Why</th><th></th></tr>{body}</table>
    </div>"""


CSS = """
  * { box-sizing:border-box; margin:0; padding:0 }
  body { font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
         background:#0f0f1a; color:#e0e0e0; padding:24px; max-width:900px; margin:auto }
  h1 { font-size:22px; margin-bottom:4px }
  .sub { color:#777; font-size:13px; margin-bottom:16px }
  .msg { background:#1d2d1d; border:1px solid #4caf50; border-radius:10px; padding:12px 16px; margin-bottom:16px }
  .msg.bad { background:#2d1d1d; border-color:#f44336 }
  .section { background:#1a1a2e; border:1px solid #2a2a4a; border-radius:12px; padding:18px; margin-bottom:16px }
  .section-title { font-size:12px; text-transform:uppercase; letter-spacing:.08em; color:#777; margin-bottom:10px }
  .status-box { border-radius:10px; padding:14px 16px; font-size:15px; line-height:1.5; margin-bottom:10px }
  .status-box.counting { background:#0d2010; border:1px solid #4caf50 }
  .status-box.work { background:#0d1a2d; border:1px solid #2196f3 }
  .bank { margin:8px 0 }
  .hint { font-size:13px; color:#888; line-height:1.5; margin:6px 0 10px }
  code { background:#111; padding:2px 6px; border-radius:4px; font-family:monospace; font-size:13px }
  table { width:100%; border-collapse:collapse; font-size:13px }
  th { text-align:left; color:#666; font-weight:600; padding:4px 6px 8px }
  td { padding:5px 6px; border-top:1px solid #1e1e3a; vertical-align:middle }
  .dim { color:#555 }
  form { margin-top:8px } form.inline { display:inline-block; margin-right:8px }
  input, select, textarea { background:#111; color:#eee; border:1px solid #333; border-radius:6px;
                            padding:7px 9px; font-size:14px }
  textarea { width:100%; font-family:monospace; margin-bottom:8px }
  .row { margin-bottom:8px } .row label { display:inline-block; width:150px; color:#aaa; font-size:13px }
  .btn { background:#2196f3; color:#fff; border:0; border-radius:8px; padding:9px 16px;
         font-weight:700; cursor:pointer; font-size:14px }
  .btn.end { background:#ff9800 } .btn.red { background:#e94560 }
  a.mini { text-decoration:none; font-size:16px }
  a { color:#4caf50 }
  .tag { display:inline-block; padding:2px 8px; border-radius:10px; font-size:11px; font-weight:600;
         background:#222; color:#aaa; border:1px solid #333 }
  .tag.school,.tag.coding,.tag.jobs,.tag.driving,.tag.gov { color:#4caf50; border-color:#2d5a3d }
  .tag.entertainment { color:#ffb74d; border-color:#664400 }
"""


def _page(body: str, title: str = "My Computer", msg: str = "", bad: bool = False,
          refresh: bool = True) -> str:
    m = f'<div class="msg{" bad" if bad else ""}">{E(msg)}</div>' if msg else ""
    meta = '<meta http-equiv="refresh" content="60">' if refresh else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">{meta}
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{E(title)}</title><style>{CSS}</style></head>
<body>{m}{body}</body></html>"""


def build_main(msg: str = "", bad: bool = False) -> str:
    waiting = len(fe.hard_log_entries())
    body = f"""
<h1>My Computer</h1>
<div class="sub">Self-management mode: these are your own rules. Updated {datetime.now():%-I:%M %p}
 · <a href="{BASE}/">refresh</a></div>
{_free_time_html()}
{_inbox_html()}
{_rules_html()}
{_recent_blocks_html()}
{_usage_html()}
{_request_form_html()}
{_selfblock_html()}
<p class="hint">{waiting} new site(s) are waiting for Kyle's weekly review. Once he sorts a site,
it never comes up again.</p>"""
    # A page showing a one-time message shouldn't auto-refresh into a re-post.
    return _page(body, msg=msg, bad=bad, refresh=not msg)


def _alert_confirm(domain: str, page: str) -> str:
    d = inbox.clean_domain(domain)
    if not d:
        return _page("<h1>🚨</h1><p>That isn't a website address.</p>", refresh=False)
    v = fe.check(d)
    if v["action"] == "allow":
        return _page(f"<h1>{E(d)}</h1><p class='hint'>This site isn't blocked right now. "
                     f"Try reloading it.</p><p><a href='{BASE}/'>Back</a></p>", refresh=False)
    if "user-self-blocked" in v["tags"]:
        return _page(f"<h1>{E(d)}</h1><p class='hint'>You put this site on your own free-time "
                     "block list, so the 🚨 button can't unblock it this session.</p>"
                     f"<p><a href='{BASE}/'>Back</a></p>", refresh=False)
    note = ("Sites flagged as possibly adult don't get a 10-minute pass; Kyle just gets asked to look."
            if v["log"] == "sealed" else
            "Kyle gets pinged now. If you haven't already used a pass for this site today, "
            "you get 10 minutes on it while he decides.")
    inner = (f'<input type="hidden" name="d" value="{E(d)}"><input type="hidden" name="p" value="{E(page)}">'
             '<button class="btn red">🚨 Hey Brother, look now</button>')
    body = (f"<h1>{E(d)}</h1><div class='sub'>Blocked: {E(v['why'])} (score {v['score']}/10)"
            f"{' · while on ' + E(page) if page else ''}</div>"
            f"<div class='section'><p class='hint'>{note}</p>{_form('/alert', inner)}</div>"
            f"<p><a href='{BASE}/'>Back to my status</a></p>")
    return _page(body, title="Hey Brother, look now", refresh=False)


# ── HTTP ─────────────────────────────────────────────────────────────────────

class _Handler(http.server.BaseHTTPRequestHandler):
    def _send(self, content: str, code: int = 200):
        b = content.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _redirect(self, msg: str, ok: bool):
        self.send_response(303)
        self.send_header("Location", f"{BASE}/?" + urlencode({"msg": msg, "ok": "1" if ok else "0"}))
        self.end_headers()

    def do_GET(self):
        try:
            u = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path == "/alert":
                self._send(_alert_confirm(q.get("d", ""), q.get("p", "")))
            elif u.path == "/":
                self._send(build_main(q.get("msg", ""), q.get("ok") == "0"))
            else:
                self.send_error(404)
        except Exception:
            self.send_error(500)

    def do_POST(self):
        try:
            n = min(int(self.headers.get("Content-Length", 0)), 20000)
            f = {k: v[0] for k, v in parse_qs(self.rfile.read(n).decode("utf-8", "replace"),
                                              keep_blank_values=True).items()}
            if not secrets.compare_digest(f.get("t", ""), TOKEN):
                return self._redirect("That page was out of date. Try again.", False)
            path = urlsplit(self.path).path
            if path == "/start":
                try:
                    ok, msg = bank.start(int(f.get("minutes", "0")))
                except ValueError:
                    ok, msg = False, "Enter how many minutes to use."
            elif path == "/end":
                ok, msg = bank.end("Adam")
            elif path == "/alert":
                ok, msg = inbox.raise_alert(f.get("d", ""), f.get("p", ""))
            elif path == "/request":
                mode = f.get("mode", "")
                params = (f.get("minutes", "") if mode == "daily_minutes" else
                          f"{f.get('start', '')}-{f.get('end', '')}" if mode == "window" else "")
                ok, msg = inbox.add_request(f.get("domain", ""), mode, params, f.get("reason", ""))
            elif path == "/selfblock":
                ok, msg = save_selfblock(f.get("list", ""))
            else:
                return self.send_error(404)
            self._redirect(msg, ok)
        except Exception:
            self.send_error(500)

    def log_message(self, *args):
        pass


def save_selfblock(text: str) -> tuple:
    """Adam's free-time block list. Takes effect at the next session start
    (or right away when no session is running)."""
    domains, bad = [], []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        d = inbox.clean_domain(line)
        (domains if d else bad).append(d or line)
    if bad:
        return False, f"These don't look like websites: {', '.join(bad[:5])}"
    content = "".join(f"{d}\n" for d in dict.fromkeys(domains))
    if bank.active():
        fe._atomic_write(fe.SELFBLOCK_PENDING, content, mode=0o600)
        return True, f"Saved {len(domains)} site(s). They start with your next free-time session."
    fe._atomic_write(fe.SELFBLOCK_FILE, content, mode=0o600)
    if fe.SELFBLOCK_PENDING.exists():
        fe.SELFBLOCK_PENDING.unlink()
    return True, f"Saved {len(domains)} site(s) on your free-time block list."


def write_file():
    try:
        p = Path(STATUS_HTML)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(build_main())
        tmp.chmod(0o644)
        tmp.replace(p)
    except Exception:
        pass


class _Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


def start():
    try:
        server = _Server(("127.0.0.1", PORT), _Handler)
        threading.Thread(target=server.serve_forever, daemon=True, name="status-server").start()
        return PORT
    except OSError:
        return None
