#!/usr/bin/env bash
# Kyle's side of Adam's rules (self-management mode).
#
#   ./review.sh                 — go through 🚨 alerts, Adam's requests, then the
#                                 weekly "hard file" (new sites), one key each:
#                                 b block forever · a allow forever · f free time only
#                                 m N min/day · w time window · s stop asking
#   ./review.sh pending         — just list what's waiting
#   ./review.sh rules           — list every site rule
#   ./review.sh rule fandom.com daily_minutes 30
#   ./review.sh rule scratch.mit.edu window 16:00-18:00
#   ./review.sh rule twitch.tv free_time_only      (also: forever_block, forever_allow, ignore)
#   ./review.sh unrule fandom.com
#   ./review.sh check some-site.io    — how the filter scores a site right now
#   ./review.sh hardlog         — print the hard file
#   ./review.sh sealed          — print the sealed adult-suspect log (only on purpose)
set -euo pipefail
TARGET="adams-pc"
CMD="${1:-review}"; shift || true
ARGS=""
for a in "$@"; do ARGS+=" $(printf '%q' "$a")"; done
ssh -t "$TARGET" "sudo python3 /opt/adam-control/selfctl.py $CMD$ARGS"
