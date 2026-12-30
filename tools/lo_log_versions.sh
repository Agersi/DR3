#!/bin/bash
# Census of DLL versions seen on /lo/ DataEvent + PostTime lines in one nginx
# lo access log file (daily-rotated, .gz for older days). The DLL version is
# the third path segment: /rally/lo/<physics>/<route>/<version>/...
# Answers "which DLL version sent the snapshots / PostTimes this day".
# Usage (via vps.py --sudo --run-script): tools/lo_log_versions.sh <logfile>
F=${1:?logfile path}
for fn in TimeTrial.PostTime DataMining.DataEvent; do
  echo "== $fn =="
  if [[ "$F" == *.gz ]]; then zcat "$F"; else cat "$F"; fi | \
    grep "fn=\"$fn\"" | \
    grep -oE '/rally/lo/[a-z]+/[a-z]+/[0-9][0-9.]+' | sort | uniq -c
done
