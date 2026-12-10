#!/usr/bin/env bash
# Desktop pings on THIS computer when Adam presses 🚨 or sends a request.
#
#   ./alerts.sh            — check once, notify about anything new
#   ./alerts.sh --install  — check every minute in the background (systemd user timer)
#   ./alerts.sh --remove   — stop the background checks
#
# Answer them with ./review.sh.
set -euo pipefail
TARGET="adams-pc"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SEEN="${XDG_STATE_HOME:-$HOME/.local/state}/adam-alerts-seen"
UNIT_DIR="$HOME/.config/systemd/user"

case "${1:-}" in
  --install)
    mkdir -p "$UNIT_DIR"
    cat > "$UNIT_DIR/adam-alerts.service" <<UNIT
[Unit]
Description=Ping Kyle about Adam's 🚨 alerts and requests

[Service]
Type=oneshot
ExecStart=$HERE/alerts.sh
UNIT
    cat > "$UNIT_DIR/adam-alerts.timer" <<UNIT
[Unit]
Description=Check Adam's 🚨 alerts and requests every minute

[Timer]
OnBootSec=1min
OnUnitActiveSec=1min

[Install]
WantedBy=timers.target
UNIT
    systemctl --user daemon-reload
    systemctl --user enable --now adam-alerts.timer
    echo "Installed: checking every minute. Remove with ./alerts.sh --remove"
    exit 0 ;;
  --remove)
    systemctl --user disable --now adam-alerts.timer 2>/dev/null || true
    rm -f "$UNIT_DIR/adam-alerts.service" "$UNIT_DIR/adam-alerts.timer"
    systemctl --user daemon-reload
    echo "Removed."
    exit 0 ;;
esac

mkdir -p "$(dirname "$SEEN")"; touch "$SEEN"
json="$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$TARGET" \
        "sudo python3 /opt/adam-control/selfctl.py pending --json" 2>/dev/null)" || exit 0
python3 - "$SEEN" "$json" <<'PY'
import json, subprocess, sys
seen_file, items = sys.argv[1], json.loads(sys.argv[2] or "[]")
seen = set(open(seen_file).read().split())
for i in items:
    if i["id"] in seen:
        continue
    print(f"{i['title']}: {i['body']}")
    try:
        subprocess.run(["notify-send", "-u", "critical", "-a", "Adam", i["title"],
                        i["body"] + "\nAnswer with ./review.sh"], timeout=10)
    except Exception:
        pass
    seen.add(i["id"])
open(seen_file, "w").write("\n".join(sorted(seen)[-500:]))
PY
