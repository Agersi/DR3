#!/bin/bash
# Post-deploy diagnostic: find every /api/game/stage-complete POST in the nginx
# access log for a date window (external clients only - the web dispatcher's
# loopback submissions hit gunicorn directly and never pass through nginx).
# Usage: inspect_stagecomplete_posts.sh [DATE]  (DATE = "19/Dec/2026", default today)
set -u
DATE="${1:-$(date +%d/%b/%Y)}"

echo "== nginx access.log: stage-complete/stage-detail POSTs on $DATE =="
for LOG in /var/log/nginx/access.log /var/log/nginx/access.log.1; do
  [ -f "$LOG" ] || continue
  echo "-- $LOG"
  grep -F "$DATE" "$LOG" | grep -E "stage-complete|stage-detail|stage-begin" | tail -n 60
done

echo
echo "== gunicorn (dr3-web) stage-complete activity on $DATE =="
journalctl -u dr3-web.service --since "$(date +%d/%b/%Y) 00:00" --no-pager 2>/dev/null \
  | grep -E "stage-complete|stage-detail" | tail -n 80

echo
echo "== gunicorn log file (if any) =="
LG=$(systemctl cat dr3-web.service 2>/dev/null | grep -oP 'StandardOutput=append:\K[^ ]+' || true)
if [ -n "$LG" ] && [ -f "$LG" ]; then
  echo "-- $LG"
  grep -E "stage-complete|stage-detail" "$LG" | tail -n 80
else
  echo "(no append: log; journal only)"
fi
