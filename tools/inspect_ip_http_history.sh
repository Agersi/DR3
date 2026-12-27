#!/bin/bash
# Dump every nginx line for given IPs on a day (all /rally/ paths, incl. /lo/)
# - to see if any request failed before reaching the app (resets, 4xx, 5xx).
# Usage: python tools/vps.py --sudo --run-script tools/inspect_ip_http_history.sh IP [IP...] [DAY]
set -u
cd /var/log/nginx
IPS=("$@")
DAY="${LAST:-}"
# arg layout: IPs..., optional DAY last
if [ "$#" -gt 0 ]; then
  LASTARG="${!#}"
fi
# simpler fixed layout: IP1 IP2 DAY
IP1="$1"; IP2="${2:-}"; DAY="${3:-$(date +%d/%b/%Y)}"
echo "== $DAY all lines for $IP1 ${IP2:+and $IP2} =="
for LOG in dr3_lo.log access.log; do
  [ -f "$LOG" ] || continue
  echo "-- $LOG --"
  if [ -n "$IP2" ]; then
    P="^($IP1|$IP2) "
  else
    P="^$IP1 "
  fi
  grep -E "$P" "$LOG" 2>/dev/null | grep -F "$DAY"
done
echo "== done =="
