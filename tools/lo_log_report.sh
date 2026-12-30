#!/bin/bash
# Report all /lo/ DataEvent + PostTime lines in a time window from an nginx
# lo access log (daily-rotated, .gz for older days). For each line the IP,
# DLL version (in the path), fn= and HTTP status are visible, so it answers
# "did the PostTime reach nginx for the snapshot that did arrive, and which
# DLL version sent it".
# Usage (via vps.py --sudo --run-script): tools/lo_log_report.sh <logfile> <FROM> <TO>
#   <logfile>: e.g. /var/log/nginx/dr3_lo.log.1 (use zcat automatically for .gz)
#   FROM/TO: DD/Mon/YYYY:HH:MM, same day, same month (lexicographic compare)
#   e.g. tools/lo_log_report.sh /var/log/nginx/dr3_lo.log.1 29/Dec/2026:06:00 29/Dec/2026:09:00
F=${1:?logfile path}
A=${2:?from DD/Mon/YYYY:HH:MM}
B=${3:?to DD/Mon/YYYY:HH:MM}
# FROM/TO are DD/Mon/YYYY:HH:MM — pad the upper bound to include all seconds
B="${B}:59"
if [[ "$F" == *.gz ]]; then zcat "$F"; else cat "$F"; fi | \
  awk -v a="$A" -v b="$B" '
  match($0, /\[[0-9]{2}\/[A-Za-z]{3}\/[0-9]{4}:[0-9]{2}:[0-9]{2}:[0-9]{2}/) {
    ts = substr($0, RSTART + 1, RLENGTH - 1)
    if (ts >= a && ts <= b) print
  }' | \
  grep -E 'fn="(TimeTrial\.PostTime|DataMining\.DataEvent)"' || true
