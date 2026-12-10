#!/usr/bin/env bash
# Adam's free-time bank (self-management mode).
#
#   ./award.sh           — his bank, whether free time is running, today's summary
#   ./award.sh 30        — add 30 min to his bank (he starts it when he chooses,
#                          from his status page; he can never add time himself)
#   ./award.sh take 30   — remove 30 min from his bank
#   ./award.sh stop      — end his running free time now (unused minutes go back
#                          to his bank)
set -euo pipefail
TARGET="adams-pc"
CTL="sudo python3 /opt/adam-control/selfctl.py"
case "${1:-status}" in
  status) ssh "$TARGET" "$CTL status" ;;
  stop)   ssh "$TARGET" "$CTL end" ;;
  take)   [[ "${2:-}" =~ ^[0-9]+$ ]] || { echo "Usage: ./award.sh take <minutes>"; exit 1; }
          ssh "$TARGET" "$CTL take $2" ;;
  *)      [[ "$1" =~ ^[0-9]+$ ]] || { echo "Usage: ./award.sh [<minutes> | take <minutes> | stop]"; exit 1; }
          ssh "$TARGET" "$CTL award $1" ;;
esac
