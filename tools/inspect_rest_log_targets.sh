#!/bin/bash
# Sanity-check where /rally/ REST traffic is logged: count /rally/ lines per
# log file today, find any stage-detail / time-trial-submit POSTs anywhere,
# and (optionally) probe one IP across access.log.
# Usage: python tools/vps.py --sudo --run-script tools/inspect_rest_log_targets.sh [IP]
set -u
cd /var/log/nginx
DAY=$(date +%d/%b/%Y)
echo "== /rally/ line counts today (non-gz) =="
for LOG in access.log dr3_lo.log; do
  [ -f "$LOG" ] || continue
  printf "%s: " "$LOG"
  grep -c -F "$DAY" <(grep -F "/rally/" "$LOG" 2>/dev/null) 2>/dev/null || echo 0
done
echo
echo "== sample /rally/api/ lines from access.log today =="
grep -F "$DAY" access.log 2>/dev/null | grep -F "/rally/api/" | head -8
echo
echo "== stage-detail POSTs in access.log today (any IP) =="
grep -F "$DAY" access.log 2>/dev/null | grep -F "stage-detail" | head -10
echo
IP="${1:-}"
if [ -n "$IP" ]; then
  echo "== $IP in access.log today =="
  grep -F "$DAY" access.log 2>/dev/null | grep -F "$IP " | head -20
fi
echo "== done =="
