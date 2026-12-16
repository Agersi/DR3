#!/bin/bash
# Self-contained LO run reconstruction (needs root). No time args (they get mangled in
# transit) - the journal window is derived server-side from the DB submitted_at values.
#   1) raw nginx /rally/lo/ access lines (last 250)  -> the exact EgoNet call sequence + timestamps + IP
#   2) run window computed from club_results.stages_json submitted_at (min-10m .. max+10m)
#   3) full dr3-web journal in that window           -> in-process dispatcher [STAGE]/[SPLITS]/[LB] logs
# Usage: inspect_lo_calls.sh [EVENT_ID]
EV="${1:-evt-0b478a20}"

echo "## /rally/lo/ access lines (last 250, all files) ##"
for f in /var/log/nginx/access.log*; do
  case "$f" in *.gz) continue;; esac
  [ -f "$f" ] || continue
  grep -E '/rally/lo/' "$f"
done | tail -n 250

echo "## run window derived from DB submitted_at for $EV ##"
mysql -N dr3 -e "SELECT stages_json FROM club_results WHERE event_id='$EV'" 2>/dev/null > /tmp/stj.json
python3 -c "
import json, datetime
raw = open('/tmp/stj.json').read().strip()
try:
    arr = json.loads(raw)
except Exception as e:
    print('PARSE-FAIL', e); raise SystemExit
ts = [s.get('submitted_at') for s in arr if isinstance(s, dict) and s.get('submitted_at')]
if not ts:
    print('NO-TIMESTAMPS'); raise SystemExit
lo = datetime.datetime.fromisoformat(min(ts)) - datetime.timedelta(minutes=10)
hi = datetime.datetime.fromisoformat(max(ts)) + datetime.timedelta(minutes=10)
print(lo.strftime('%Y-%m-%d %H:%M:%S'))
print(hi.strftime('%Y-%m-%d %H:%M:%S'))
" > /tmp/win.txt
W1="$(sed -n 1p /tmp/win.txt)"; W2="$(sed -n 2p /tmp/win.txt)"
echo "window: $W1 .. $W2"

echo "## dr3-web journal FULL in window ##"
journalctl -u dr3-web.service --since "$W1" --until "$W2" --no-pager 2>&1 | tail -n 400
