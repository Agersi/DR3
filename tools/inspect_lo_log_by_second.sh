#!/bin/bash
# For each given HH:MM:SS (server-local), grep ALL dr3_lo log files for that
# second and print whatever lines exist (any IP) - to map a user's lo_debug
# calls onto nginx lines even when the source IP rotates.
#
# Usage: python tools/vps.py --sudo --run-script tools/inspect_lo_log_by_second.sh HH:MM:SS [HH:MM:SS ...]
set -u
DAY=$(date +%d/%b/%Y)
for T in "$@"; do
  echo "== $T =="
  found=0
  for LOG in /var/log/nginx/dr3_lo.log /var/log/nginx/dr3_lo.log.1; do
    [ -f "$LOG" ] || continue
    while IFS= read -r line; do
      echo "  $line"
      found=1
    done < <(grep -F "$DAY:$T" "$LOG" 2>/dev/null)
  done
  # also catch +-2s drift (nginx logs on response end)
  if [ "$found" -eq 0 ]; then
    echo "  (no exact-second match; nearby lines:)"
    H=$(echo "$T" | cut -d: -f1); M=$(echo "$T" | cut -d: -f2); S=$(echo "$T" | cut -d: -f3)
    for d in -2 -1 1 2; do
      s=$(( S + d )); [ "$s" -lt 0 ] && continue; [ "$s" -gt 59 ] && continue
      SS=$(printf "%02d" "$s")
      grep -H -F "$DAY:$H:$M:$SS" /var/log/nginx/dr3_lo.log /var/log/nginx/dr3_lo.log.1 2>/dev/null | sed 's/^/  /'
    done
  fi
done
