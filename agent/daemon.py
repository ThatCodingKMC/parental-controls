#!/usr/bin/env python3
"""
adam-control daemon — SELF-MANAGEMENT MODE (since 2026-12-10).

Kyle's strict setup (school whitelist, overnight lock, Discord windows, app
limits) is archived in git tag `control-v1`; ./restore-control-v1.sh puts
it back. Now the only rules are Adam's own (his blacklist spec, enforced by
the proxy through filter_engine.py), and this daemon just observes:

  - keeps traffic going through the proxy (closes IPv6/QUIC bypasses) so
    tracking and Adam's rules see everything
  - runs the free-time bank clock: warnings, ending sessions on time
  - expires 🚨 10-minute passes
  - tracks session time, per-app time and VPN use
  - takes screenshots (~every 7 min, kept 24 h)
  - writes the status page and serves Adam's buttons on localhost:8765

Nothing is ever locked, logged out, or killed.
"""

import json
import logging
import os
import signal
import sys
import time
from datetime import datetime
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent))
import enforcer
import tracker
import filter_engine as fe
import bank
import inbox

CONFIG_PATH = "/etc/adam-control/schedule.yaml"
LOG_PATH = "/var/log/adam-control.log"
ACTIVITY_STATE = "/var/lib/adam-control/activity_state.json"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[logging.FileHandler(LOG_PATH), logging.StreamHandler(sys.stdout)],
)
log = logging.getLogger("daemon")

_free_now = False
_warned: set = set()          # (session start, minutes) already warned
_last_vpn = ""


def load_config() -> dict:
    with open(CONFIG_PATH) as f:
        return yaml.safe_load(f) or {}


def _session_warnings(username: str):
    d = bank.load()
    s = d.get("session")
    if not s or not bank.active(d):
        return
    left = (bank.session_left_seconds(d) + 59) // 60
    crossed = [m for m in (10, 5, 1) if left <= m and (s["start"], m) not in _warned]
    if crossed:
        for m in crossed:
            _warned.add((s["start"], m))
        enforcer._notify(username, "⏰ Free time running out",
                         f"{left} min of free time left. Press End free time on the "
                         "status page to save what's left instead.")


def run_cycle(config: dict, tick: int):
    global _free_now, _last_vpn
    username = config.get("target_user", "adam")

    enforcer.block_proxy_bypass()   # keep IPv6/QUIC holes closed

    if bank.tick():
        enforcer._notify(username, "⏰ Free time is over",
                         "Your free-time session ended. Game and short-video sites are "
                         "blocked again until you start more free time.")
        log.info("Free-time session ended")
    _session_warnings(username)
    free = bank.active()
    if free != _free_now:
        log.info("Free time %s", "ON" if free else "OFF")
        _free_now = free

    for root in inbox.expire_passes():
        enforcer._notify(username, "🚨 10-minute pass ended",
                         f"Your pass for {root} ran out. If Kyle approves it, it opens for good.")
        log.info("Pass expired: %s", root)

    # ── Observation ──
    active = tracker.is_user_active(username)
    apps_running = []
    vpn = ""
    if active:
        tracker.add_session_time(username, tick)
        if free:
            tracker.add_free_time(username, tick)
        watched = (config.get("observe") or {}).get("apps") or []
        apps_running = enforcer.get_running_apps(watched)
        for app in apps_running:
            tracker.add_app_time(app, tick)
        hit, name = enforcer.vpn_active()
        vpn = name if hit else ""
    if vpn != _last_vpn:
        log.info("VPN %s", f"ON ({vpn}) — his traffic may bypass tracking" if vpn else "off")
        _last_vpn = vpn

    try:
        Path(ACTIVITY_STATE).write_text(json.dumps({
            "mode": "free" if free else "normal",
            "user_active": active,
            "apps_running": apps_running,
            "vpn": vpn,
            "updated": datetime.now().isoformat(timespec="seconds"),
        }, indent=2))
    except Exception as e:
        log.warning("activity state: %s", e)

    import status_server
    status_server.write_file()


def _switch_to_self_management():
    """Undo everything the strict setup may have left behind. Idempotent."""
    fe.STATE_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(fe.STATE_DIR, 0o700)
    enforcer.clear_hosts_rules()             # adam-control block in /etc/hosts
    enforcer.set_browser_lockdown(None)      # Chromium whitelist policy
    enforcer.restore_login()                 # in case the overnight lock had stopped lightdm
    try:
        Path("/var/lib/adam-control/proxy_rules.json").unlink()
    except FileNotFoundError:
        pass
    msg = bank.migrate_old_grant()
    if msg:
        log.info("Old grant carried into the free-time bank: %s", msg)


def main():
    log.info("adam-control daemon starting (self-management mode)")
    if os.geteuid() != 0:
        log.error("Must run as root")
        sys.exit(1)

    _switch_to_self_management()
    _start_screenshot_thread()

    import status_server
    port = status_server.start()
    if port:
        log.info("Status page: http://localhost:%s", port)
    else:
        log.warning("Status server could not start (port in use?)")

    def handle_signal(signum, frame):
        log.info("Signal %d — shutting down", signum)
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    elapsed = None
    while True:
        started = time.monotonic()
        interval = 30
        try:
            config = load_config()
            interval = int(config.get("check_interval", 30))
            run_cycle(config, interval if elapsed is None else max(0, min(int(elapsed), interval)))
        except Exception as e:
            log.exception("Unexpected error: %s", e)
        # Wake early when the bank changes (Adam started/ended free time,
        # Kyle awarded time) so warnings and the page update at once.
        stamp = _stamp(fe.BANK_FILE)
        while time.monotonic() - started < interval:
            time.sleep(1)
            if _stamp(fe.BANK_FILE) != stamp:
                break
        elapsed = time.monotonic() - started


def _stamp(path):
    try:
        st = os.stat(path)
        return (st.st_ino, st.st_mtime_ns)
    except FileNotFoundError:
        return None


def _start_screenshot_thread():
    """Screenshot Adam's screen about every 7 min (randomly 5–9) while he's
    logged in. Filenames carry 'free' or 'normal' (free-time session or not)."""
    import random
    import threading

    def loop():
        while True:
            time.sleep(random.uniform(300, 540))
            try:
                user = load_config().get("target_user", "adam")
                if not tracker.is_user_active(user):
                    continue
                path = enforcer.take_screenshot(user, "free" if bank.active() else "normal")
                if path:
                    log.debug("Screenshot: %s", path)
                enforcer.prune_screenshots()
            except Exception as e:
                log.warning("Screenshot thread: %s", e)

    threading.Thread(target=loop, name="screenshots", daemon=True).start()
    log.info("Screenshots on: every ~7 min, kept %d h in %s",
             enforcer.SCREENS_KEEP_HOURS, enforcer.SCREENS_DIR)


if __name__ == "__main__":
    main()
