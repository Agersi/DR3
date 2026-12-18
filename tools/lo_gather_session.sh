#!/bin/bash
# Gather all nginx log lines for one player's session (LO log + main access log)
# into a single flat file for sharing with Filipe. Needs root (reads /var/log/nginx).
# Usage: lo_gather_session.sh <IP> [SINCE_DATE]   (default IP 86.40.134.91, date 18/Dec/2026)
IP="${1:-86.40.134.91}"
DAY="${2:-18/Dec/2026}"
OUT=/tmp/gs_nginx_logs.txt

{
  echo "### DR3 nginx logs - GS Test Club session, $DAY"
  echo "### player IP: $IP   (Test Club = club-302ec2f1, event evt-7082512a)"
  echo "### LO DLL version in path: 0.7.40, physics route: orig"
  echo
  echo "==================================================================="
  echo "## SECTION 1: /var/log/nginx/dr3_lo.log - ALL lines from $IP (full session)"
  echo "## format: IP - [time] \"METHOD /rally/lo/<physics>/clubs/<dllver>/...\" STATUS BYTES fn=\"<EgoNet method>\" gv= ua="
  echo "==================================================================="
  grep "^$IP" /var/log/nginx/dr3_lo.log
  for f in /var/log/nginx/dr3_lo.log.1; do
    [ -f "$f" ] && grep "^$IP" "$f"
  done
  echo
  echo "==================================================================="
  echo "## SECTION 2: /var/log/nginx/access.log - $IP on $DAY (non-static, full)"
  echo "## browser + DR3 local app (Python-urllib) traffic around the session"
  echo "==================================================================="
  grep "^$IP" /var/log/nginx/access.log | grep "$DAY" | grep -v '/rally/static/'
} > "$OUT"
chown dr3:dr3 "$OUT" 2>/dev/null || true

echo "wrote $OUT ($(wc -l < "$OUT") lines)"
