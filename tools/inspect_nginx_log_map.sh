#!/bin/bash
# Where did a user's /lo/ calls get logged? Maps every nginx access_log of the
# byagersi.com vhost, greps ALL of them (incl. rotated + default access.log)
# for the IP with NO path exclusion, and shows dr3-web's stdout target + any
# matching app-print lines in that file.
#
# Usage: python tools/vps.py --sudo --run-script tools/inspect_nginx_log_map.sh [IP]
set -euo pipefail
# NB: no apostrophes inside ${...} in dquotes - bash treats squote as active there
IP="${1:?need an IP}"
DAY=$(date +%d/%b/%Y)

echo "== dr3_lo* files =="
ls -la /var/log/nginx/ | grep -iE "dr3|total" || true

echo
echo "== byagersi.com vhost file (numbered) =="
cat -n /etc/nginx/sites-available/byagersi.com 2>/dev/null || nginx -T 2>/dev/null | grep -n "byagersi" | head -30

echo
echo "== ALL nginx logs: $IP on $DAY (no path filter) =="
for LOG in /var/log/nginx/access.log /var/log/nginx/access.log.1 /var/log/nginx/dr3_lo.log; do
  [ -f "$LOG" ] || continue
  n=$(grep -Fc "$IP" "$LOG" 2>/dev/null || echo 0)
  echo "-- $LOG ($n lines)"
  grep -F "$DAY" "$LOG" | grep -F "$IP" | tail -n 40
done

echo
echo "== dr3-web.service stdout target =="
systemctl cat dr3-web.service 2>/dev/null | grep -E "StandardOutput|StandardError|ExecStart" || true
LG=$(systemctl cat dr3-web.service 2>/dev/null | grep -oP 'StandardOutput=append:\K[^ ]+' || true)
if [ -n "${LG:-}" ] && [ -f "$LG" ]; then
  echo "-- $LG: lines for $IP or PostTime around today =="
  grep -E "PostTime|time-trial|submit_time_trial|Traceback" "$LG" | tail -n 40 || true
fi
