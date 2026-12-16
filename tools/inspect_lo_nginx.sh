#!/bin/bash
# Network-side trace of LO traffic on the VPS (needs root):
#   1) nginx -T vhost -> access_log map
#   2) full dr3-web journal windows around known anomalies
#   3) every nginx access log file, lines touching /rally/(lo|api/game)
# Usage: inspect_lo_nginx.sh [WIN1_SINCE WIN1_UNTIL WIN2_SINCE WIN2_UNTIL]
W1S="${1:-2026-12-14 13:25:00}"; W1U="${2:-2026-12-14 13:40:00}"
W2S="${3:-2026-12-14 18:55:00}"; W2U="${4:-2026-12-14 19:10:00}"

echo "## vhost -> log map ##"
nginx -T 2>/dev/null | grep -En 'server_name|access_log|error_log'

echo "## journal window 1 ($W1S .. $W1U) FULL ##"
journalctl -u dr3-web.service --since "$W1S" --until "$W1U" --no-pager 2>&1 | tail -n 250

echo "## journal window 2 ($W2S .. $W2U) FULL ##"
journalctl -u dr3-web.service --since "$W2S" --until "$W2U" --no-pager 2>&1 | tail -n 250

echo "## all journal [LO]/[STREAM] lines since Dec 14 ##"
journalctl -u dr3-web.service --since "2026-12-14 00:00:00" --no-pager 2>&1 \
  | grep -E '\[LO\]|\[STREAM\]' | tail -n 200

echo "## nginx access lines /rally/(lo|api/game) in every log file ##"
for f in /var/log/nginx/access.log*; do
  case "$f" in *.gz) continue;; esac
  [ -f "$f" ] || continue
  n=$(grep -cE '/rally/(lo/|api/game/)' "$f")
  echo "== $f ($n lines) =="
  grep -E '/rally/(lo/|api/game/)' "$f" | tail -n 400
done
