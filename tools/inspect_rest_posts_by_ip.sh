#!/bin/bash
# Grep nginx access logs for direct REST (/rally/api/) requests from given
# IPs in a time window - to see stage-detail / time-trial-submit follow-ups
# after a PostTime.
# Usage: python tools/vps.py --sudo --run-script tools/inspect_rest_posts_by_ip.sh IP1 [IP2] FROM_HHMM TO_HHMM [DAY]
set -u
cd /var/log/nginx
IP1="$1"; IP2="${2:-}"; FROM="$3"; TO="$4"; DAY="${5:-$(date +%d/%b/%Y)}"
echo "== $DAY window $FROM..$TO =="
for LOG in access.log access.log.1; do
  [ -f "$LOG" ] || continue
  echo "-- $LOG --"
  if [ -n "$IP2" ]; then
    PATTERN="^($IP1|$IP2) "
  else
    PATTERN="^$IP1 "
  fi
  grep -E "$PATTERN" "$LOG" 2>/dev/null | grep -F "$DAY" \
    | awk -v f="$FROM" -v t="$TO" '{n=split($4,a,":"); ts=a[2] ":" a[3] ":" a[4]; if (ts>=f && ts<=t) print}' \
    | grep -F "/rally/api/"
done
echo "== done =="
