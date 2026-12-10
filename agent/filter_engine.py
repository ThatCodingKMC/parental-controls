"""
Adam's blacklist filter (self-management mode) — the scoring engine.

Implements Adam's "Blacklist Filter System — Spec v3": every site gets a
0–10 score. Unknown sites are ALLOWED (blacklist, not whitelist) and the
pages he visits get written once to a weekly review file ("hard file") for
Kyle to sort with one key press. Judged sites never come back.

Score  meaning                                   result
  0    core infrastructure (CAPTCHA, logins), .edu, .gov   allow, silent
  1    judged fine (allow_exact / forever_allow)           allow, silent
  3    allow-word, unknown site, free time, 10-min pass    allow (+ hard file)
  5    blocked ending (.pro .fun .gg …)                    block (+ hard file)
  6    self-blocked during free time / rule says not now   block
  7    game / short-video word                             block (+ hard file)
  8    rank-3 adult suspicion                              block, SEALED log
  9    rank-2 adult                                        block, SEALED log
 10    rank-1 adult, or judged "never"                     block

Free time = blacklist-only: everything opens except forever-blocked sites,
rank-1/2 adult, and Adam's own self-block list.

Static word lists live in /etc/adam-control/lists/self/ (from the repo).
Everything that changes at runtime (Kyle's rulings, the bank, passes, the
logs) lives in /var/lib/adam-control/self/ (root-only).

Used by both the proxy (every request) and the daemon/status page.
"""

import fcntl
import json
import os
import re
import time
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

LISTS_DIR = Path("/etc/adam-control/lists/self")
STATE_DIR = Path("/var/lib/adam-control/self")

RULES_FILE     = STATE_DIR / "rules.txt"              # Kyle's per-site rulings
HARD_LOG       = STATE_DIR / "hard_log.txt"           # weekly review file
SEALED_LOG     = STATE_DIR / "sealed_adult_log.txt"   # adult suspects — never auto-shown
PASSES_FILE    = STATE_DIR / "temp_passes.json"       # 🚨 10-minute passes
BANK_FILE      = STATE_DIR / "bank.json"              # free-time bank + session
SELFBLOCK_FILE = STATE_DIR / "free_time_blocklist.txt"          # active list
SELFBLOCK_PENDING = STATE_DIR / "free_time_blocklist.pending"   # takes effect next session
RULE_USAGE     = STATE_DIR / "rule_usage.json"        # minutes used under daily_minutes rules

ALLOW_CATEGORIES = ("school", "driving", "jobs", "coding")
RULE_MODES = ("forever_block", "forever_allow", "free_time_only",
              "daily_minutes", "window", "ignore")

# Second-level labels under which the registrable domain is 3 labels long
# (bbc.co.uk, essex.ac.uk, abc.com.au).
_SLD = {"co", "com", "ac", "gov", "edu", "org", "net", "nhs", "sch", "ltd", "plc"}


# ── Parsing (Section 2 of the spec) ───────────────────────────────────────────

def normalize(host: str) -> str:
    """Hostname only: lowercase, no port, no trailing dot, no leading www."""
    host = (host or "").strip().lower().split("/")[0]
    if host.startswith("[") or host.count(":") > 1:   # IPv6 literal
        return host
    host = host.split(":")[0].rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host


def tokens_of(text: str) -> list:
    """Split on dots, dashes, underscores and digits: x-videos.io -> [x, videos, io]."""
    return [t for t in re.split(r"[^a-z]+", text.lower()) if t]


def tld_of(domain: str) -> str:
    """Only the text after the LAST dot of the hostname. iowa.gov -> gov."""
    return domain.rsplit(".", 1)[-1] if "." in domain else ""


def root_of(domain: str) -> str:
    """Registrable domain, approximately: smartapply.indeed.com -> indeed.com."""
    labels = domain.split(".")
    if len(labels) >= 3 and labels[-2] in _SLD and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:]) if len(labels) >= 2 else domain


def is_ip(domain: str) -> bool:
    return bool(re.fullmatch(r"[\d.]+", domain)) or ":" in domain or domain.startswith("[")


def suffix_match(domain: str, entry: str) -> bool:
    """smartapply.indeed.com matches indeed.com (and indeed.com itself)."""
    entry = normalize(entry)
    return bool(entry) and (domain == entry or domain.endswith("." + entry))


def word_match(tokens: list, domain: str, entry: str) -> bool:
    """An allow/game/infra word matches if its tokens appear consecutively in
    the domain's tokens ("docs.google" in docs.google.com, "road-test" in
    road-test.example.com), or if it's a full domain the host is under."""
    want = tokens_of(entry)
    if not want:
        return False
    n = len(want)
    if any(tokens[i:i + n] == want for i in range(len(tokens) - n + 1)):
        return True
    return "." in entry and suffix_match(domain, entry)


# ── List loading (cached, reloaded when a file changes) ───────────────────────

def _clean(text: str) -> list:
    out = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip().lower()
        if line:
            out.append(line)
    return out


class _FileCache:
    """Re-reads a file only when its mtime changes (checked at most every 2s)."""

    def __init__(self):
        self._c = {}   # path -> (checked_at, mtime, value)

    def get(self, path: Path, parse, default):
        now = time.monotonic()
        hit = self._c.get(path)
        if hit and now - hit[0] < 2:
            return hit[2]
        try:
            mtime = path.stat().st_mtime_ns
        except OSError:
            self._c[path] = (now, None, default)
            return default
        if hit and hit[1] == mtime:
            self._c[path] = (now, mtime, hit[2])
            return hit[2]
        try:
            value = parse(path.read_text())
        except Exception:
            value = default
        self._c[path] = (now, mtime, value)
        return value


_cache = _FileCache()


def word_list(name: str) -> list:
    return _cache.get(LISTS_DIR / name, _clean, [])


def selfblock_list() -> list:
    return _cache.get(SELFBLOCK_FILE, _clean, [])


def _parse_rules(text: str) -> dict:
    """rules.txt:  domain | mode | params | date | note   (one per domain)."""
    rules = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2 or parts[1] not in RULE_MODES:
            continue
        rules[normalize(parts[0])] = {
            "domain": normalize(parts[0]), "mode": parts[1],
            "params": parts[2] if len(parts) > 2 else "",
            "date": parts[3] if len(parts) > 3 else "",
            "note": parts[4] if len(parts) > 4 else "",
        }
    return rules


def rules() -> dict:
    return _cache.get(RULES_FILE, _parse_rules, {})


def rule_for(domain: str):
    """Most specific rule covering this host (sub.example.com before example.com)."""
    r = rules()
    labels = domain.split(".")
    for i in range(len(labels) - 1):
        hit = r.get(".".join(labels[i:]))
        if hit:
            return hit
    return None


def passes() -> dict:
    return _cache.get(PASSES_FILE, lambda t: json.loads(t), {})


def bank_state() -> dict:
    return _cache.get(BANK_FILE, lambda t: json.loads(t), {})


def free_time_active(now: float = None) -> bool:
    s = bank_state().get("session") or {}
    try:
        return datetime.fromisoformat(s["end"]).timestamp() > (now or time.time())
    except Exception:
        return False


# ── Adult ranks (Section 4) ──────────────────────────────────────────────────

def _scrub_exceptions(domain: str) -> str:
    """Blank out known-innocent words (essex, middlesex, sextant, stripe…)
    before substring checks, so they can't trigger a match."""
    for exc in sorted(word_list("word_exceptions.txt"), key=len, reverse=True):
        domain = domain.replace(exc, "~")
    return domain


def _rank_hit(rank: int, domain: str, tokens: list) -> str:
    """Return the matching word for an adult rank, or ''.
    Ranks 1–2 (strong words): substring of the domain, exceptions removed.
    Rank 3 (weak words): whole tokens only; 're:' entries are regexes."""
    scrubbed = _scrub_exceptions(domain)
    scrubbed_tokens = tokens_of(scrubbed)
    for w in word_list(f"rank{rank}_words.txt"):
        if w.startswith("re:"):
            try:
                if re.search(w[3:], scrubbed):
                    return w
            except re.error:
                pass
        elif rank <= 2:
            if w in scrubbed:
                return w
        elif word_match(scrubbed_tokens, scrubbed, w):
            return w
    return ""


# ── Categories (for usage reports and the hard file) ──────────────────────────

def category_of(domain: str) -> str:
    domain = normalize(domain)
    if is_ip(domain) or not domain:
        return "unknown"
    toks = tokens_of(domain)
    tld = tld_of(domain)
    if tld in ("edu",):
        return "school"
    for cat in ALLOW_CATEGORIES:
        if any(word_match(toks, domain, w) for w in word_list(f"allow_{cat}.txt")):
            return cat
    if tld == "gov":
        return "gov"
    if any(word_match(toks, domain, w) for w in word_list("game_video_words.txt")):
        return "entertainment"
    r = rule_for(domain)
    if r and r["mode"] == "free_time_only":
        return "entertainment"
    if any(word_match(toks, domain, w) for w in word_list("core_infra.txt")):
        return "infrastructure"
    return "unknown"


# ── Per-site rule usage (daily_minutes) ───────────────────────────────────────

def rule_minutes_used(domain: str, day: str = None) -> int:
    day = day or str(date.today())
    try:
        data = json.loads(RULE_USAGE.read_text())
    except Exception:
        return 0
    return len(set(data.get(f"{domain}:{day}", [])))


def record_rule_minute(domain: str):
    """Count one wall-clock minute of use under a daily_minutes rule."""
    key = f"{domain}:{date.today()}"
    bucket = int(time.time() // 60)
    with locked(RULE_USAGE):
        try:
            data = json.loads(RULE_USAGE.read_text())
        except Exception:
            data = {}
        b = data.setdefault(key, [])
        if bucket in b:
            return
        b.append(bucket)
        today = str(date.today())
        data = {k: v for k, v in data.items() if k.endswith(today)}  # midnight reset
        _atomic_write(RULE_USAGE, json.dumps(data))


def _in_window(spec: str, now: datetime) -> bool:
    try:
        a, b = [x.strip() for x in spec.split("-")]
        start = datetime.strptime(a, "%H:%M").time()
        end = datetime.strptime(b, "%H:%M").time()
    except Exception:
        return False
    t = now.time()
    return start <= t < end if start <= end else (t >= start or t < end)


# ── The check (Section 3) ────────────────────────────────────────────────────

def check(host: str, url: str = "", now: float = None) -> dict:
    """Score one request. Returns
    {action: allow|block, score, tags, why, domain, root, category,
     log: None|'hard'|'sealed', rule_domain (when a daily_minutes rule allowed it)}"""
    now = now or time.time()
    domain = normalize(host)
    v = {"action": "allow", "score": 3, "tags": [], "why": "", "domain": domain,
         "root": root_of(domain), "category": "unknown", "log": None, "rule_domain": ""}

    def done(action, score, why, *tags, log=None):
        v.update(action=action, score=score, why=why, log=log)
        v["tags"] += list(tags)
        v["category"] = category_of(domain)
        return v

    if not domain or is_ip(domain) or "." not in domain:
        return done("allow", 3, "", "ip-or-local")

    tokens = tokens_of(domain)
    tld = tld_of(domain)
    rule = rule_for(domain)
    free = free_time_active(now)

    # Kyle's explicit "forever allow" also overturns a false adult match.
    if rule and rule["mode"] == "forever_allow":
        return done("allow", 1, "", "forever-allow")

    # A. Sealed adult check first, before anything is logged anywhere else.
    w = _rank_hit(1, domain, tokens)
    if w:
        return done("block", 10, "Adult site (sure)", "adult-rank1", "auto-rank1", log="sealed")
    w = _rank_hit(2, domain, tokens)
    if w:
        return done("block", 9, "Adult site (likely)", "adult-rank2", log="sealed")

    # B. Hard lists
    if (rule and rule["mode"] == "forever_block") or any(
            suffix_match(domain, e) for e in word_list("block_exact.txt")):
        return done("block", 10, "Kyle blocked this site for good", "forever-block")
    if any(word_match(tokens, domain, e) for e in word_list("core_infra.txt")):
        return done("allow", 0, "", "core-infra")
    if tld in ("edu", "gov"):
        return done("allow", 0, "", f"{tld}")
    if any(suffix_match(domain, e) for e in word_list("allow_exact.txt")):
        return done("allow", 1, "", "allow-exact")

    # 🚨 10-minute pass (never for adult or forever-blocked: handled above)
    for d, exp in passes().items():
        if suffix_match(domain, d) and float(exp.get("until", 0)) > now:
            return done("allow", 3, "", "10min-pass")

    # C. Per-site rules
    if rule:
        mode, params = rule["mode"], rule["params"]
        if mode == "ignore":
            return done("allow", 2, "", "stop-asking")
        if mode == "free_time_only":
            if free:
                return done("allow", 3, "", "free-time")
            return done("block", 6, "Free-time-only site", "free-time-only")
        if mode == "daily_minutes":
            if not free:
                try:
                    limit = int(params)
                except ValueError:
                    limit = 0
                if rule_minutes_used(rule["domain"]) < limit:
                    v["rule_domain"] = rule["domain"]
                    return done("allow", 3, "", "scheduled-rule")
                return done("block", 6, f"Daily {limit} min used up", "daily-limit")
        if mode == "window":
            if free or _in_window(params, datetime.fromtimestamp(now)):
                return done("allow", 3, "", "scheduled-rule")
            return done("block", 6, f"Only open {params}", "outside-window")

    # D. Free time = blacklist mode
    if free:
        if any(suffix_match(domain, e) for e in selfblock_list()):
            return done("block", 6, "You self-blocked this for free time", "user-self-blocked")
        return done("allow", 3, "", "free-time-open")

    # E. Allow-words override everything below (TLD, game words)
    for cat in ALLOW_CATEGORIES:
        if any(word_match(tokens, domain, w) for w in word_list(f"allow_{cat}.txt")):
            return done("allow", 3, "", "allow-word", f"allow-{cat}", log="hard")

    # F. Weak adult suspicion
    w = _rank_hit(3, domain, tokens)
    if w:
        return done("block", 8, "Might be an adult site", "adult-rank3", log="sealed")

    # G. Game / short video (domain words, plus known short-video paths)
    if any(word_match(tokens, domain, w) for w in word_list("game_video_words.txt")):
        return done("block", 7, "Game / short-video site (free time only)", "game-video", log="hard")
    low_url = (url or "").lower()
    for p in word_list("video_paths.txt"):
        if p and p in low_url:
            return done("block", 7, "Short videos (free time only)", "short-video", log="hard")

    # H. Blocked endings
    if tld in word_list("block_tlds.txt"):
        return done("block", 5, f".{tld} sites (free time only)", "blocked-tld", log="hard")

    # I. Unknown: blacklist philosophy — allow it, but flag it for review.
    return done("allow", 3, "", "unknown", log="hard")


# ── Logs ──────────────────────────────────────────────────────────────────────

@contextmanager
def locked(path: Path):
    """Exclusive lock shared by the proxy, daemon and Kyle's review tool."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(str(path) + ".lock", "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lf, fcntl.LOCK_UN)


def _atomic_write(path: Path, text: str, mode: int = 0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def append_line(path: Path, line: str):
    with locked(path):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        with open(path, "a") as f:
            f.write(line.rstrip("\n") + "\n")
        if new:
            os.chmod(path, 0o600)


HARD_HEADER = "# date\ttime\tsite\tscore\ttags\twhile_on\tstatus\n"


def hard_log_entries() -> list:
    """[{date,time,site,score,tags,while_on,status}] — one line per site."""
    out = []
    try:
        lines = HARD_LOG.read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        if not line.strip() or line.startswith("#"):
            continue
        p = line.split("\t")
        while len(p) < 7:
            p.append("")
        out.append(dict(zip(("date", "time", "site", "score", "tags", "while_on", "status"), p)))
    return out


def write_hard_log(entries: list):
    with locked(HARD_LOG):
        body = "".join(
            "\t".join(str(e.get(k, "")) for k in
                      ("date", "time", "site", "score", "tags", "while_on", "status")) + "\n"
            for e in entries)
        _atomic_write(HARD_LOG, HARD_HEADER + body)


def already_judged(root: str) -> bool:
    return rule_for(root) is not None or any(
        suffix_match(root, e) for e in word_list("allow_exact.txt") + word_list("block_exact.txt"))
