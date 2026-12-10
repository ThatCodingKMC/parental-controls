"""
Enforcement actions: session lock, app kills, /etc/hosts, and proxy management.
All functions require root privileges.
"""

import json
import logging
import os
import signal
import subprocess
import time
from pathlib import Path
from typing import List, Optional

log = logging.getLogger("enforcer")

HOSTS_FILE          = "/etc/hosts"
HOSTS_MARKER_START  = "# --- adam-control start ---"
HOSTS_MARKER_END    = "# --- adam-control end ---"

PROXY_PORT          = 8080
PROXY_ADDON         = "/opt/adam-control/proxy_addon.py"
PROXY_PID_FILE      = "/var/run/adam-control-proxy.pid"
IPTABLES_CHAIN      = "ADAM_PROXY"

DISPLAY_MANAGER     = "lightdm"   # Pi OS autologins adam via this


def _run(cmd: list):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except Exception as e:
        log.warning("cmd failed %s: %s", cmd, e)
        return None


# ── Off-hours logout (hard) ───────────────────────────────────────────────────

def enforce_logout(username: str, message: str = "", grace_seconds: int = 0):
    """Actually end the user's GUI session so games/apps stop.

    A plain screen lock is a no-op here (no locker is wired to the lock
    signal, and the machine autologins via lightdm). So we stop the display
    manager — otherwise autologin instantly respawns the session — then
    terminate the user's logind sessions and kill any leftover processes.
    Reversed at on-hours by restore_login().
    """
    if message:
        _notify(username, "Computer Off for the Night", message, urgency="critical")
    if grace_seconds:
        time.sleep(grace_seconds)
    _run(["systemctl", "stop", DISPLAY_MANAGER])   # prevents autologin respawn
    _run(["loginctl", "terminate-user", username])
    _run(["pkill", "-KILL", "-u", username])       # backstop for stragglers
    log.info("Enforced logout for %s", username)


def restore_login():
    """Bring the login screen back when on-hours resume."""
    _run(["systemctl", "start", DISPLAY_MANAGER])
    log.info("Restored login (started %s)", DISPLAY_MANAGER)


# ── Session lock / unlock (legacy, kept for reference) ────────────────────────

def lock_session(username: str, message: str = ""):
    try:
        if message:
            _notify(username, "Computer Locked", message, urgency="critical")
        subprocess.run(["loginctl", "lock-session"], timeout=10, capture_output=True)
        log.info("Locked session for %s", username)
    except Exception as e:
        log.warning("lock_session failed: %s", e)


def unlock_session(username: str):
    try:
        subprocess.run(["loginctl", "unlock-session"], timeout=10, capture_output=True)
        log.info("Unlocked session for %s", username)
    except Exception as e:
        log.warning("unlock_session failed: %s", e)


def send_warning(username: str, minutes_remaining: int):
    msg = f"You have {minutes_remaining} minute(s) of computer time left today."
    _notify(username, "⏰ Time Warning", msg, urgency="normal")
    log.info("Sent %d-min warning to %s", minutes_remaining, username)


def send_site_warning(username: str, site: str, minutes_remaining: int):
    msg = f"You have {minutes_remaining} minute(s) left on {site} today."
    _notify(username, f"⏰ {site}", msg, urgency="normal")


def send_app_warning(username: str, app: str, minutes_remaining: int):
    msg = f"You have {minutes_remaining} minute(s) left for {app} today."
    _notify(username, f"⏰ {app}", msg, urgency="normal")


def send_budget_warning(username: str, minutes_remaining: int):
    msg = (f"You have {minutes_remaining} minute(s) of free time left today. "
           f"When it ends the browser will close — save any schoolwork.")
    _notify(username, "⏰ Free Time Running Out", msg, urgency="normal")


BROWSERS = ["chromium", "chromium-browser", "firefox", "firefox-esr"]


BROWSER_POLICY_FILE = "/etc/chromium/policies/managed/adam-control-mode.json"
# Always allowed in the browser: internal pages (new tab, settings) and local
# files — Dad allows Adam's own projects and downloaded PDFs. (Chromium can't
# filter file:// by type, so this allows any local file.)
_BROWSER_ALWAYS_OK = ["chrome://*", "chrome-search://*", "about:blank", "file://*",
                      "devtools://*"]   # DevTools (coding/debugging); can't bypass the filter


def set_browser_lockdown(allow_domains: Optional[List[str]]):
    """Enforce the whitelist INSIDE Chromium via admin policy.

    The proxy only sees network traffic, so a game saved as a local file, a
    page served from the browser's offline cache (service worker), or a
    localhost server never reaches it. URLBlocklist ["*"] + URLAllowlist makes
    Chromium itself refuse everything not on the school list — localhost
    servers and offline-cached pages included (local files are allowed).
    Pass None to lift it (earned time).
    Chromium watches this directory, so changes apply without a restart.
    Only rewritten when the content changes.
    """
    p = Path(BROWSER_POLICY_FILE)
    if allow_domains is None:
        if p.exists():
            p.unlink()
            log.info("Browser lockdown lifted")
        return
    text = json.dumps({
        "URLBlocklist": ["*"],
        "URLAllowlist": sorted(set(allow_domains)) + _BROWSER_ALWAYS_OK,
    }, indent=2)
    try:
        if p.exists() and p.read_text() == text:
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        log.info("Browser lockdown applied (%d allowed domains)", len(allow_domains))
    except Exception as e:
        log.warning("Could not write browser policy: %s", e)


def close_browsers(username: str, message: str, grace_seconds: int = 5):
    """Close every browser in the user's session when free time ends.

    A game already loaded in a tab keeps running without making any new
    request, so the proxy alone can't stop it. SIGTERM goes to each browser's
    main (oldest) process so Chromium shuts down cleanly and saves its session
    (school tabs restore on reopen; game tabs then hit the block page). Anything
    still alive after a few seconds is SIGKILLed.
    """
    _notify(username, "⏰ Free time is over", message, urgency="critical")
    time.sleep(grace_seconds)
    for b in BROWSERS:
        _run(["pkill", "-TERM", "-o", "-u", username, "-x", b])
    time.sleep(4)
    for b in BROWSERS:
        _run(["pkill", "-KILL", "-u", username, "-x", b])
    log.info("Closed browsers for %s (free time ended)", username)


def send_activity_counting(username: str, trigger: str, kind: str,
                           free_remaining: int, is_new_site: bool = False):
    if kind == "vpn":
        title = "⏱️ Free time counting — VPN detected"
        msg   = (f"A VPN ({trigger}) is active. Free time counts while a VPN is on. "
                 f"{free_remaining} min remaining.")
    elif kind == "site" and is_new_site:
        title = "⏱️ Free time counting — new site"
        msg   = (f'"{trigger}" is not on the school whitelist, so free time is counting. '
                 f"{free_remaining} min remaining. "
                 f"If this is a school site, ask Dad to add it.")
    elif kind == "site":
        title = "⏱️ Free time counting"
        msg   = f"{trigger} detected. {free_remaining} min remaining."
    else:
        title = "⏱️ Free time counting"
        msg   = f"{trigger} is running. {free_remaining} min remaining."
    _notify(username, title, msg, urgency="normal")


def send_activity_paused(username: str, free_remaining: int):
    msg = f"No free-time activity detected — timer paused. {free_remaining} min remaining."
    _notify(username, "✅ Free time paused", msg, urgency="low")


# ── VPN detection ─────────────────────────────────────────────────────────────

# Interface name prefixes that indicate an active VPN tunnel
_VPN_IFACES = ("tun", "wg", "ppp", "tap", "nordlynx", "proton", "utun", "ipsec")

# Process names associated with VPN clients
_VPN_PROCS = (
    "openvpn", "wireguard", "wg-quick",
    "nordvpn", "expressvpn", "protonvpn", "mullvad",
    "windscribe", "surfshark", "ipvanish", "cyberghost",
    "privateinternetaccess", "pia", "tunnelbear", "hotspot",
)


def vpn_active() -> tuple:
    """
    Return (detected: bool, iface_or_proc: str).
    Checks for active VPN network interfaces first (most reliable),
    then falls back to process name scanning.
    Note: browser-extension VPNs (SOCKS-proxy type) are not detected here.
    """
    # Network interface check — VPN tunnel must be UP to count
    try:
        result = subprocess.run(
            ["ip", "link", "show"], capture_output=True, text=True, timeout=5
        )
        current_iface = ""
        for line in result.stdout.splitlines():
            # Lines like "5: tun0: <...FLAGS...>"
            if line and line[0].isdigit():
                current_iface = line.split(":")[1].strip().split("@")[0]
            if any(current_iface.startswith(p) for p in _VPN_IFACES):
                if "UP" in line and "LOWER_UP" in line:
                    return True, current_iface
    except Exception:
        pass

    # Process name fallback
    try:
        result = subprocess.run(
            ["ps", "-eo", "comm"], capture_output=True, text=True, timeout=5
        )
        running = result.stdout.lower()
        for proc in _VPN_PROCS:
            if proc in running:
                return True, proc
    except Exception:
        pass

    return False, ""


def _user_session_env(username: str) -> dict:
    uid = _get_uid(username)
    return {
        **os.environ,
        "DISPLAY": _get_display(username),
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus",
        "XDG_RUNTIME_DIR": f"/run/user/{uid}",
    }


def _notify(username: str, title: str, body: str, urgency: str = "normal"):
    env = _user_session_env(username)
    try:
        subprocess.run(
            ["sudo", "-u", username, "notify-send",
             "-u", urgency, "-t", "10000", title, body],
            env=env, timeout=5, capture_output=True,
        )
    except Exception:
        pass


CHIME_FILE = "/var/lib/adam-control/chime.wav"


def _ensure_chime() -> Optional[str]:
    """Generate a short two-note chime WAV once (stdlib only — no extra
    packages). Returns its path, or None if generation failed."""
    p = Path(CHIME_FILE)
    if p.exists():
        return str(p)
    try:
        import wave, math, struct
        rate = 44100
        frames = bytearray()

        def tone(freq: float, dur: float, vol: float = 0.4):
            n = int(rate * dur)
            for i in range(n):
                env = max(0.0, min(i / (0.01 * rate), 1.0, (n - i) / (0.05 * rate)))
                frames.extend(struct.pack(
                    "<h", int(vol * env * 32767 * math.sin(2 * math.pi * freq * i / rate))
                ))

        tone(880.0, 0.12)    # A5
        tone(1318.5, 0.20)   # E6
        p.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(p), "w") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(bytes(frames))
        return str(p)
    except Exception:
        return None


def _play_sound(username: str):
    """Play a short alert chime in Adam's session. Tries several players so it
    works whether the Pi has PulseAudio, PipeWire, or ALSA; all failures are
    swallowed (a missing sound must never break enforcement)."""
    env = _user_session_env(username)
    attempts = []
    chime = _ensure_chime()
    if chime:
        attempts.append(["aplay", "-q", chime])
    attempts += [
        ["canberra-gtk-play", "-i", "message"],
        ["paplay", "/usr/share/sounds/freedesktop/stereo/message.oga"],
        ["aplay", "-q", "/usr/share/sounds/alsa/Front_Center.wav"],
    ]
    for cmd in attempts:
        try:
            r = subprocess.run(
                ["sudo", "-u", username, *cmd],
                env=env, timeout=5, capture_output=True,
            )
            if r.returncode == 0:
                return
        except Exception:
            continue


def send_discord_window_open(username: str):
    """Fired on the rising edge of a Discord access window — chime + toast so
    Adam knows he can hop on for the next few minutes."""
    _play_sound(username)
    _notify(
        username,
        "💬 Discord is open",
        "Discord is available for the next few minutes.",
        urgency="normal",
    )


# ── App blocking and tracking ─────────────────────────────────────────────────

def get_running_apps(tracked_apps: List[str]) -> List[str]:
    """Return which apps from tracked_apps are currently running (by name match)."""
    running = []
    try:
        result = subprocess.run(
            ["ps", "-eo", "comm,args"],
            capture_output=True, text=True
        )
        proc_text = result.stdout.lower()
        for app in tracked_apps:
            if app.lower() in proc_text:
                running.append(app)
    except Exception as e:
        log.warning("get_running_apps failed: %s", e)
    return running


def kill_blocked_apps(blocked_apps: List[str]):
    try:
        result = subprocess.run(
            ["ps", "-eo", "pid,comm,args"],
            capture_output=True, text=True
        )
        for line in result.stdout.splitlines()[1:]:
            parts = line.split(None, 2)
            if len(parts) < 2:
                continue
            pid, comm = parts[0], parts[1]
            args = parts[2] if len(parts) > 2 else ""
            for blocked in blocked_apps:
                if blocked.lower() in comm.lower() or blocked.lower() in args.lower():
                    try:
                        os.kill(int(pid), signal.SIGTERM)
                        log.info("Killed blocked app: %s (pid %s)", comm, pid)
                    except ProcessLookupError:
                        pass
    except Exception as e:
        log.warning("kill_blocked_apps failed: %s", e)


# ── /etc/hosts (fast domain blocking, no proxy needed) ───────────────────────

def apply_hosts_blocklist(domains: List[str]):
    _write_hosts_block(domains)


def clear_hosts_rules():
    _write_hosts_block([])
    log.info("Cleared hosts rules")


def _write_hosts_block(domains: List[str]):
    current = Path(HOSTS_FILE).read_text()
    lines = current.splitlines()

    # Strip old block
    new_lines, inside = [], False
    for line in lines:
        if line.strip() == HOSTS_MARKER_START:
            inside = True
        elif line.strip() == HOSTS_MARKER_END:
            inside = False
        elif not inside:
            new_lines.append(line)

    if domains:
        new_lines.append(HOSTS_MARKER_START)
        seen = set()
        for domain in domains:
            domain = domain.strip()
            if domain.startswith("www."):   # prefix strip, not lstrip (which
                domain = domain[4:]         # would eat leading w/. chars)
            if domain in seen:
                continue
            seen.add(domain)
            new_lines.append(f"127.0.0.1 {domain}")
            new_lines.append(f"127.0.0.1 www.{domain}")
        new_lines.append(HOSTS_MARKER_END)

    Path(HOSTS_FILE).write_text("\n".join(new_lines) + "\n")
    _flush_dns()


def _flush_dns():
    for cmd in [
        ["systemd-resolve", "--flush-caches"],
        ["resolvectl",      "flush-caches"],
        ["service",         "nscd", "restart"],
    ]:
        try:
            subprocess.run(cmd, capture_output=True, timeout=5)
            return
        except Exception:
            continue


# ── Transparent proxy (mitmproxy) ─────────────────────────────────────────────

def start_proxy():
    """Start mitmproxy in transparent mode with iptables redirect."""
    if _proxy_running():
        return
    try:
        proc = subprocess.Popen(
            [
                "mitmdump",
                "--mode",       "transparent",
                "--listen-port", str(PROXY_PORT),
                "--set",        "block_global=false",
                "--ssl-insecure",  # needed for some sites; CA cert handles trust
                "-s",           PROXY_ADDON,
                "-q",           # quiet — our addon logs to its own file
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        Path(PROXY_PID_FILE).write_text(str(proc.pid))
        _setup_iptables()
        log.info("Proxy started (pid %d)", proc.pid)
    except FileNotFoundError:
        log.error("mitmdump not found — install with: pip3 install mitmproxy")
    except Exception as e:
        log.error("Failed to start proxy: %s", e)


def stop_proxy():
    """Stop mitmproxy and remove iptables rules."""
    _teardown_iptables()
    pid_file = Path(PROXY_PID_FILE)
    if pid_file.exists():
        try:
            pid = int(pid_file.read_text().strip())
            os.kill(pid, signal.SIGTERM)
            pid_file.unlink(missing_ok=True)
            log.info("Proxy stopped")
        except Exception as e:
            log.warning("stop_proxy: %s", e)


def _proxy_running() -> bool:
    pid_file = Path(PROXY_PID_FILE)
    if not pid_file.exists():
        return False
    try:
        pid = int(pid_file.read_text().strip())
        os.kill(pid, 0)  # signal 0 = existence check
        return True
    except (ProcessLookupError, ValueError):
        pid_file.unlink(missing_ok=True)
        return False


def _setup_iptables():
    """Redirect non-root HTTP/HTTPS traffic through the local proxy."""
    cmds = [
        ["iptables", "-t", "nat", "-N", IPTABLES_CHAIN],
        # Redirect HTTP and HTTPS for all users except root (to avoid loop)
        ["iptables", "-t", "nat", "-A", IPTABLES_CHAIN,
         "-p", "tcp", "--dport", "80",
         "-m", "owner", "!", "--uid-owner", "0",
         "-j", "REDIRECT", "--to-port", str(PROXY_PORT)],
        ["iptables", "-t", "nat", "-A", IPTABLES_CHAIN,
         "-p", "tcp", "--dport", "443",
         "-m", "owner", "!", "--uid-owner", "0",
         "-j", "REDIRECT", "--to-port", str(PROXY_PORT)],
        ["iptables", "-t", "nat", "-A", "OUTPUT", "-j", IPTABLES_CHAIN],
    ]
    for cmd in cmds:
        try:
            subprocess.run(cmd, capture_output=True, timeout=5)
        except Exception as e:
            log.warning("iptables setup: %s", e)


def _teardown_iptables():
    """Remove proxy iptables rules."""
    cmds = [
        ["iptables", "-t", "nat", "-D", "OUTPUT", "-j", IPTABLES_CHAIN],
        ["iptables", "-t", "nat", "-F", IPTABLES_CHAIN],
        ["iptables", "-t", "nat", "-X", IPTABLES_CHAIN],
    ]
    for cmd in cmds:
        try:
            subprocess.run(cmd, capture_output=True, timeout=5)
        except Exception:
            pass


# ── Close proxy-bypass holes (IPv6 + QUIC) ────────────────────────────────────

def _ensure_output_rule(cmd: str, rule: list):
    """Idempotently append a rule to the filter OUTPUT chain."""
    try:
        present = subprocess.run([cmd, "-w", "-C", "OUTPUT", *rule],
                                 capture_output=True, timeout=5).returncode == 0
        if not present:
            subprocess.run([cmd, "-w", "-A", "OUTPUT", *rule],
                           capture_output=True, timeout=5)
    except Exception as e:
        log.debug("%s rule skipped (%s): %s", cmd, e, rule)


def block_proxy_bypass():
    """Force the user's web traffic through the IPv4/TCP transparent proxy.

    The redirect only covers IPv4 TCP, leaving two holes that skip ALL
    filtering and usage tracking:
      * IPv6 — no redirect exists for it, and Chromium prefers it
      * QUIC (UDP/443) — the redirect matches TCP only
    Drop/reject both for non-root so browsers fall back to proxied IPv4 TCP.
    Root is exempt, so mitmproxy's own upstream still works over v6/QUIC.
    """
    NONROOT = ["-m", "owner", "!", "--uid-owner", "0"]
    # IPv4: kill QUIC so Chrome falls back to TCP (which we redirect)
    _ensure_output_rule("iptables", ["-p", "udp", "--dport", "443", *NONROOT, "-j", "DROP"])
    # IPv6: no redirect exists, so reject web + kill QUIC → forces IPv4 fallback
    _ensure_output_rule("ip6tables", ["-p", "tcp", "--dport", "443", *NONROOT,
                                      "-j", "REJECT", "--reject-with", "tcp-reset"])
    _ensure_output_rule("ip6tables", ["-p", "tcp", "--dport", "80", *NONROOT,
                                      "-j", "REJECT", "--reject-with", "tcp-reset"])
    _ensure_output_rule("ip6tables", ["-p", "udp", "--dport", "443", *NONROOT, "-j", "DROP"])


# ── Helpers ───────────────────────────────────────────────────────────────────

def _get_uid(username: str) -> int:
    import pwd
    return pwd.getpwnam(username).pw_uid


def _get_display(username: str) -> str:
    try:
        result = subprocess.run(
            ["sudo", "-u", username, "bash", "-c",
             "echo ${DISPLAY:-:0}"],
            capture_output=True, text=True, timeout=5,
        )
        d = result.stdout.strip()
        return d if d else ":0"
    except Exception:
        return ":0"


# ── Screenshots (for Dad to review) ───────────────────────────────────────────

SCREENS_DIR = "/var/lib/adam-control/screens"   # root-only (0700); Adam can't see it
SCREENS_KEEP_HOURS = 24


def take_screenshot(username: str, label: str) -> Optional[str]:
    """Capture Adam's screen as a JPEG under SCREENS_DIR/<date>/<time>_<label>.jpg.
    grim runs inside his Wayland session and streams PNG to stdout, so nothing
    is written anywhere he can reach. Returns the saved path, or None."""
    uid = _get_uid(username)
    rt = f"/run/user/{uid}"
    if not os.path.exists(f"{rt}/wayland-0"):
        return None   # not logged in to a desktop
    try:
        r = subprocess.run(
            ["sudo", "-u", username, "env", f"XDG_RUNTIME_DIR={rt}",
             "WAYLAND_DISPLAY=wayland-0", "grim", "-l", "1", "-"],
            capture_output=True, timeout=20,
        )
        if r.returncode != 0 or not r.stdout:
            log.debug("Screenshot failed: %s", r.stderr.decode(errors="replace").strip())
            return None
        import io
        from datetime import datetime
        from PIL import Image
        now = datetime.now()
        day = Path(SCREENS_DIR) / now.strftime("%Y-%m-%d")
        day.mkdir(parents=True, exist_ok=True)
        os.chmod(SCREENS_DIR, 0o700)
        out = day / f"{now:%H%M%S}_{label}.jpg"
        Image.open(io.BytesIO(r.stdout)).convert("RGB").save(out, quality=60)
        return str(out)
    except Exception as e:
        log.debug("Screenshot error: %s", e)
        return None


def prune_screenshots(keep_hours: int = SCREENS_KEEP_HOURS):
    """Delete screenshots older than keep_hours, and empty day folders."""
    root = Path(SCREENS_DIR)
    if not root.is_dir():
        return
    cutoff = time.time() - keep_hours * 3600
    for d in root.iterdir():
        if not d.is_dir():
            continue
        for f in d.glob("*.jpg"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
            except FileNotFoundError:
                pass
        try:
            d.rmdir()   # only succeeds if empty
        except OSError:
            pass
