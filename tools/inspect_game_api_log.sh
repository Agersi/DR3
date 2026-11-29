#!/bin/bash
# Inspect nginx access log for game-API traffic (needs root).
# Args: [day]  nginx local date, e.g. "29/Nov/2026" (default: today)
LOG=/var/log/nginx/access.log
DAY="${1:-$(date +%d/%b/%Y)}"
echo "== access log lines for $DAY: $(grep -c "\[$DAY" "$LOG")"
echo
echo "== game-API requests on $DAY:"
grep "\[$DAY" "$LOG" | grep '/rally/api/game' || echo "(none)"
echo
echo "== all /rally/ requests on $DAY (status summary):"
grep "\[$DAY" "$LOG" | grep '/rally/' | awk '{print $9}' | sort | uniq -c | sort -rn
echo
echo "== non-2xx/301/304 /rally/ responses on $DAY:"
grep "\[$DAY" "$LOG" | grep '/rally/' | awk '$9 != "200" && $9 != "301" && $9 != "304" {print}' | head -50 || true
