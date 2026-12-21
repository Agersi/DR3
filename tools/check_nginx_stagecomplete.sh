#!/bin/bash
# Read-only (root): confirm the stage-complete 500 window in nginx access logs.
# Shows status-code distribution for /api/game/stage-complete & stage-detail and
# sample 500 lines with timestamps across current + rotated logs.
for f in /var/log/nginx/access.log /var/log/nginx/access.log.[123]; do
  [ -f "$f" ] || continue
  echo "=== $f ==="
  grep -E 'stage-(complete|detail)' "$f" | awk '{print $9}' | sort | uniq -c | sed 's/^/   status /'
  echo "   sample 500 lines (up to 8):"
  grep -E 'stage-(complete|detail)' "$f" | grep -E '" 500 ' | head -n 8 | sed 's/^/     /'
done
