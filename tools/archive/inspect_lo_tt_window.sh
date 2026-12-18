#!/bin/bash
# Where did the TT traffic go? Check every nginx log for the player IP in the
# session window (any path, not just /lo/), plus a broad journal sweep.
echo "## all nginx logs: lines from 93.160.209.8 on Dec 17 00:30-01:25 ##"
for f in /var/log/nginx/*.log*; do
  hits=$(grep '93\.160\.209\.8' "$f" 2>/dev/null | grep -c '17/Dec/2026:0[01]:')
  if [ "${hits:-0}" -gt 0 ]; then
    echo "--- $f ($hits lines) ---"
    grep '93\.160\.209\.8' "$f" | grep '17/Dec/2026:0[01]:' | awk '$4 >= "[17/Dec/2026:00:30" && $4 < "[17/Dec/2026:01:25"'
  fi
done
echo "## broad journal sweep 00:30-01:25 (TT/LB/POST lines, any level) ##"
journalctl -u dr3-web.service --since '2026-12-17 00:30:00' --until '2026-12-17 01:25:00' --no-pager 2>&1 \
 | grep -E '\[TT\]|\[LB\]|\[LO\]|time-trial|PostTime|leaderboard|POST http|GET http' | tail -n 150
