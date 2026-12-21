#!/bin/bash
# Inspect the nginx /lo/ access log (dr3_lo.log + rotated .N[.gz]).
# usage: inspect_lo_nginx.sh [IP] [START="DD/Mon/YYYY:HH:MM"] [END="DD/Mon/YYYY:HH:MM"]
# timestamps compared lexicographically on the $3 field (fine within one month).
cd /var/log/nginx || exit 1
IP="${1:-}"
S="${2:-}"
E="${3:-}"
{ cat dr3_lo.log; for f in dr3_lo.log.*; do case "$f" in *.gz) zcat "$f";; *) cat "$f";; esac; done; } | \
awk -v ip="$IP" -v s="$S" -v e="$E" '
  { ts = $3; sub(/^\[/, "", ts) }
  (ip == "" || $1 == ip) && (s == "" || ts >= s) && (e == "" || ts <= e)
'
