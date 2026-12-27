#!/bin/bash
# Evidence probe: which clients POST /api/game/stage-detail through nginx?
# The LO DLL is expected to call this endpoint directly (its stage-detail
# channel), so external client IPs here prove the direct-REST path — as
# opposed to loopback, which would be the legacy local dispatcher.
# Usage: inspect_stage_detail_posts.sh [DAYS]  (default 7)
set -u
DAYS="${1:-7}"

echo "== nginx access.log: stage-detail POSTs, last $DAYS days =="
for LOG in /var/log/nginx/access.log /var/log/nginx/access.log.1 /var/log/nginx/access.log.2.gz; do
  [ -e "$LOG" ] || continue
  echo "-- $LOG"
  case "$LOG" in
    *.gz) zgrep "stage-detail" "$LOG" ;;
    *) grep "stage-detail" "$LOG" ;;
  esac | tail -n 100
done

echo
echo "== per-client summary (IP : count), external only =="
for LOG in /var/log/nginx/access.log /var/log/nginx/access.log.1; do
  [ -f "$LOG" ] || continue
  grep "stage-detail" "$LOG" | awk '{print $1}' | sort | uniq -c | sort -rn
done
