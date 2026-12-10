"""
mitmproxy addon for adam-control — self-management mode.

Every request is scored by filter_engine (Adam's blacklist spec). The proxy:
  - blocks what the engine blocks, with a block page that has the 🚨
    "Hey Brother, look now" button;
  - writes each newly seen page (top-level navigation) once to the weekly
    review file, and adult suspects only to the sealed log;
  - keeps the "Recently blocked … while on" list (never adult sites);
  - records per-site minutes for usage tracking and daily_minutes rules;
  - enforces SafeSearch (kept from the original setup: it backs up Adam's
    own adult-content rules and blocks nothing);
  - re-checks open WebSockets so a free-time-only game socket stops when
    free time ends.

Rules and lists are read straight from disk (no daemon round-trip), so
restarts of the daemon never cause a moment of blocking.
"""

import html
import json
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import filter_engine as fe   # noqa: E402

from mitmproxy import http   # noqa: E402

USAGE_FILE   = "/var/lib/adam-control/site_usage.json"
BLOCKED_FILE = "/var/lib/adam-control/blocked_recent.json"
WS_RECHECK_SECS = 2
STATUS_URL = "http://localhost:8765"

BLOCK_HTML = """\
<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Blocked — {site}</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         background: #0f0f1a; color: #e0e0e0; display: flex; align-items: center;
         justify-content: center; min-height: 100vh; }}
  .card {{ background: #1a1a2e; border: 1px solid #2a2a4a; border-radius: 16px;
          padding: 40px; max-width: 520px; text-align: center; }}
  .icon {{ font-size: 56px; margin-bottom: 12px; }}
  h1 {{ font-size: 24px; color: #e94560; margin-bottom: 8px; word-break: break-all; }}
  .reason {{ display: inline-block; background: #12122a; border-radius: 8px;
            padding: 8px 18px; color: #ffb74d; font-size: 15px; margin: 12px 0; }}
  .score {{ color: #666; font-size: 13px; margin-bottom: 18px; }}
  p {{ color: #999; line-height: 1.6; margin: 10px 0; }}
  a.btn {{ display: inline-block; margin-top: 14px; padding: 12px 22px; border-radius: 10px;
          background: #e94560; color: #fff; font-weight: 700; text-decoration: none; }}
  a.alt {{ color: #4caf50; }}
</style></head>
<body><div class="card">
  <div class="icon">🔒</div>
  <h1>{site}</h1>
  <div class="reason">{why}</div>
  <div class="score">score {score}/10 · {tags}</div>
  {body}
  <p><a class="alt" href="{status}">Open my computer status</a></p>
</div></body></html>
"""


class AdamControl:
    def __init__(self):
        self._blocked: dict = {}
        self._blocked_write = 0.0
        try:
            self._blocked = json.loads(Path(BLOCKED_FILE).read_text())
        except Exception:
            pass
        self._hard_seen: set = set()
        self._hard_mtime = None
        self._sealed_seen: set = set()   # (root, day)

    # ── Logs ──────────────────────────────────────────────────────────────────

    def _log_block(self, v: dict, url: str, page: str = ""):
        """'Recently blocked … while on' list shown on the status page.
        Adult suspects never go here — only to the sealed log."""
        if v["log"] == "sealed":
            return
        root = v["root"]
        now = time.time()
        e = self._blocked.get(root, {"count": 0})
        is_new = now - e.get("last", 0) > 60
        e.update(count=e["count"] + 1, last=now, reason=v["why"], sample=url[:200],
                 tags=v["tags"], score=v["score"])
        if page and fe.root_of(fe.normalize(page)) != root:
            e["page"] = page
        self._blocked[root] = e
        if len(self._blocked) > 150:
            oldest = min(self._blocked, key=lambda k: self._blocked[k]["last"])
            del self._blocked[oldest]
        if is_new or now - self._blocked_write >= 5:
            self._blocked_write = now
            try:
                Path(BLOCKED_FILE).write_text(json.dumps(self._blocked, default=str))
            except Exception:
                pass

    def _hard_log(self, v: dict, page: str):
        """Weekly review file: each site once, until Kyle rules on it."""
        try:
            mtime = fe.HARD_LOG.stat().st_mtime_ns
        except OSError:
            mtime = None
        if mtime != self._hard_mtime:   # re-sync after Kyle's review edits it
            self._hard_mtime = mtime
            self._hard_seen = {e["site"] for e in fe.hard_log_entries()}
        root = v["root"]
        if root in self._hard_seen or fe.already_judged(root):
            return
        self._hard_seen.add(root)
        now = datetime.now()
        entries = fe.hard_log_entries()
        entries.append({"date": f"{now:%Y-%m-%d}", "time": f"{now:%H:%M}", "site": root,
                        "score": v["score"], "tags": ",".join(v["tags"] + [v["category"]]),
                        "while_on": fe.normalize(page) if page else "",
                        "status": "blocked" if v["action"] == "block" else "allowed"})
        fe.write_hard_log(entries)
        try:
            self._hard_mtime = fe.HARD_LOG.stat().st_mtime_ns
        except OSError:
            pass

    def _sealed_log(self, v: dict, page: str):
        key = (v["root"], str(date.today()))
        if key in self._sealed_seen:
            return
        self._sealed_seen.add(key)
        now = datetime.now()
        rank = next((t for t in v["tags"] if t.startswith("adult-rank")), "")
        fe.append_line(fe.SEALED_LOG, "\t".join([
            f"{now:%Y-%m-%d}", f"{now:%H:%M}", v["domain"], rank, str(v["score"]),
            fe.normalize(page) if page else ""]))

    @staticmethod
    def _page_host(flow) -> str:
        for h in ("Referer", "Origin"):
            val = flow.request.headers.get(h, "")
            if val:
                try:
                    return (urlsplit(val).hostname or "").lower()
                except Exception:
                    pass
        return ""

    # ── Block page ────────────────────────────────────────────────────────────

    @staticmethod
    def _block_page(v: dict, page: str) -> str:
        site = v["domain"]
        tags = v["tags"]
        alert = f"{STATUS_URL}/alert?d={quote(site)}&p={quote(page or '')}"
        if "user-self-blocked" in tags:
            body = ("<p>You put this site on your own free-time block list, so it stays "
                    "blocked during free time. You can change your list on the status page; "
                    "changes start next session.</p>")
        elif v["log"] == "sealed":
            body = ("<p>This site looks like it might be an adult site. If that's wrong, you can "
                    "ask Kyle to look. There's no 10-minute pass for this kind of site.</p>"
                    f'<a class="btn" href="{alert}">🚨 Ask Kyle to look</a>')
        elif "forever-block" in tags:
            body = ("<p>Kyle blocked this site for good. You can still ask him to look again.</p>"
                    f'<a class="btn" href="{alert}">🚨 Hey Brother, look now</a>')
        elif v["score"] in (5, 7) or "free-time-only" in tags:
            body = ("<p>This kind of site is for free time. Start free time from the status page, "
                    "or if you need it for school, work or driving, press the button: Kyle gets "
                    "pinged and you get 10 minutes while he decides.</p>"
                    f'<a class="btn" href="{alert}">🚨 Hey Brother, look now</a>')
        else:
            body = ("<p>If you need this site now, press the button: Kyle gets pinged and you get "
                    "10 minutes while he decides.</p>"
                    f'<a class="btn" href="{alert}">🚨 Hey Brother, look now</a>')
        return BLOCK_HTML.format(site=html.escape(site), why=html.escape(v["why"]),
                                 score=v["score"], tags=html.escape(", ".join(tags)),
                                 body=body, status=STATUS_URL)

    # ── Usage ─────────────────────────────────────────────────────────────────

    def _record_visit(self, host: str):
        root = fe.root_of(fe.normalize(host))
        today = str(date.today())
        key = f"{root}:{today}"
        try:
            p = Path(USAGE_FILE)
            data: dict = json.loads(p.read_text()) if p.exists() else {}
            minute = int(time.time() // 60)
            buckets = data.get(key, [])
            if minute in buckets:
                return
            buckets.append(minute)
            data[key] = buckets
            cutoff = date.today().toordinal() - 30
            data = {k: v for k, v in data.items() if _key_ordinal(k) >= cutoff}
            p.write_text(json.dumps(data))
        except Exception:
            pass

    # ── SafeSearch ────────────────────────────────────────────────────────────

    @staticmethod
    def _enforce_safe_search(flow: http.HTTPFlow):
        host = flow.request.pretty_host.lower()
        path = flow.request.path.split("?")[0]
        q = flow.request.query
        if re.search(r"(^|\.)google\.", host) and path in ("/search", "/"):
            if q.get("safe") != "active":
                q["safe"] = "active"
        elif re.search(r"(^|\.)bing\.com$", host) and path.startswith(("/search", "/images", "/videos")):
            if q.get("adlt") != "strict":
                q["adlt"] = "strict"
        elif re.search(r"(^|\.)duckduckgo\.com$", host):
            if q.get("kp") != "1":
                q["kp"] = "1"
        elif re.search(r"(^|\.)yahoo\.com$", host) and "/search" in path:
            if q.get("vm") != "r":
                q["vm"] = "r"
        elif re.search(r"(^|\.)search\.brave\.com$", host):
            if q.get("safesearch") != "strict":
                q["safesearch"] = "strict"

    # ── mitmproxy hooks ───────────────────────────────────────────────────────

    def request(self, flow: http.HTTPFlow):
        host = flow.request.pretty_host
        url = flow.request.pretty_url
        page = self._page_host(flow)
        is_doc = flow.request.headers.get("Sec-Fetch-Dest", "") == "document"
        try:
            v = fe.check(host, url)
        except Exception:
            return   # never break browsing because of a filter bug

        if v["log"] == "sealed":
            self._sealed_log(v, page)
        elif v["log"] == "hard" and is_doc:
            self._hard_log(v, page)

        if v["action"] == "block":
            self._log_block(v, url, page)
            flow.response = http.Response.make(
                403, self._block_page(v, page),
                {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"})
            return

        if v.get("rule_domain"):
            fe.record_rule_minute(v["rule_domain"])
        self._enforce_safe_search(flow)
        if flow.request.method in ("GET", "POST"):
            self._record_visit(host)

    def websocket_message(self, flow: http.HTTPFlow):
        """Re-check open WebSockets: one opened during free time (a game,
        say) goes dead when free time ends instead of running forever."""
        meta = flow.metadata
        msg = flow.websocket.messages[-1]
        if meta.get("ac_cut"):
            msg.drop()
            return
        now = time.monotonic()
        if now - meta.get("ac_checked", 0.0) < WS_RECHECK_SECS:
            return
        meta["ac_checked"] = now
        try:
            v = fe.check(flow.request.pretty_host, flow.request.pretty_url)
        except Exception:
            return
        if v["action"] == "block":
            meta["ac_cut"] = True
            v = dict(v, why=v["why"] + " (open connection cut)")
            self._log_block(v, flow.request.pretty_url)
            msg.drop()
            return
        minute = int(time.time() // 60)
        if meta.get("ac_recorded") != minute:
            meta["ac_recorded"] = minute
            self._record_visit(flow.request.pretty_host)
            if v.get("rule_domain"):
                fe.record_rule_minute(v["rule_domain"])


def _key_ordinal(key: str) -> int:
    try:
        return date.fromisoformat(key.rsplit(":", 1)[1]).toordinal()
    except Exception:
        return 0


addons = [AdamControl()]
