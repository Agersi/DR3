#!/bin/bash
# Print server time + exact DB timestamps for a club event's results, to target journal windows precisely.
EV="${1:-evt-0b478a20}"
echo "## server date (UTC) ##"
date -u
echo "## timezone ##"
cat /etc/timezone 2>/dev/null; timedatectl 2>/dev/null | grep -Ei 'time zone|local time'
echo "## club_results rows for $EV (all columns, vertical) ##"
mysql -N dr3 -e "SELECT * FROM club_results WHERE event_id='$EV'\G" 2>&1 | head -n 80
echo "## recent [STAGE]/[STREAM] journal lines (last 40, any time) ##"
journalctl -u dr3-web.service --no-pager 2>&1 | grep -E '\[STAGE\]|\[STREAM\]|\[SPLITS\]' | tail -n 40
