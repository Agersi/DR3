#!/bin/bash
# Identify per-IP session windows in the LO nginx logs + any /rally/ traffic from the same IP in access.log
for f in /var/log/nginx/dr3_lo.log /var/log/nginx/dr3_lo.log.1; do
  [ -f "$f" ] || continue
  echo "== $f =="
  awk '{print $1}' "$f" | sort | uniq -c | sort -rn
  echo "-- first line:"; head -n 1 "$f"
  echo "-- last line:"; tail -n 1 "$f"
done

echo "## access.log: lines from 86.40.134.91 (last 150) ##"
for f in /var/log/nginx/access.log*; do
  case "$f" in *.gz) continue;; esac
  [ -f "$f" ] || continue
  n=$(grep -c '^86\.40\.134\.91' "$f")
  echo "== $f ($n lines from that IP) =="
  grep '^86\.40\.134\.91' "$f" | tail -n 150
done
