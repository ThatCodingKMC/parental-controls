#!/usr/bin/env bash
# Go back to the strict setup archived in git tag `control-v1` (school-only
# whitelist, earned free time, 12:30–6:30 lock, Discord windows, app limits),
# replacing self-management mode. Commits the restore and deploys it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
git diff --quiet && git diff --cached --quiet || { echo "Commit or stash your changes first."; exit 1; }

echo "Adam's free-time bank right now (re-award it afterwards with ./award.sh N):"
ssh adams-pc "sudo python3 /opt/adam-control/selfctl.py status" 2>/dev/null | head -2 || true
read -rp "Restore the strict control-v1 setup and deploy it now? [y/N] " a
[[ "$a" == [yY]* ]] || { echo "Cancelled."; exit 0; }

./alerts.sh --remove >/dev/null 2>&1 || true
git read-tree --reset -u control-v1          # working tree = archived setup
git commit -qm "Restore strict control-v1 setup (end self-management mode)"
./deploy.sh
echo "Restored. Adam is back in school-only mode with earned free time."
