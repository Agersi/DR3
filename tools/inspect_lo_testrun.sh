#!/bin/bash
# End-to-end inspection of an LO test-build run against production.
#   1) DB truth: event row, stage_runs (exact received_at), club_results,
#      best_times rows linked via run_id, club membership.
#   2) network traces: dr3-web unit + journal ([LO] failures / gunicorn
#      access lines) and the nginx access log lines for /rally/lo/ + /api/game/.
# Usage: inspect_lo_testrun.sh [EVENT_ID]   (default evt-0b478a20)
EV="${1:-evt-0b478a20}"

echo "########## 1. DB ##########"
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$EV" <<'PYEOF'
import json, re, sys
ev = sys.argv[1]
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
user, pw, host, port, dbname = m.group(1), m.group(2), m.group(3), int(m.group(4) or 3306), m.group(5).split('?')[0]
import pymysql
conn = pymysql.connect(host=host, port=port, user=user, password=pw, database=dbname)
cur = conn.cursor()

def dump(label, sql, args=None):
    print(f'== {label} ==')
    cur.execute(sql, args or ())
    cols = [d[0] for d in cur.description]
    rows = cur.fetchall()
    print(f'({len(rows)} rows)')
    for r in rows:
        print(json.dumps(dict(zip(cols, r)), default=str))

dump('event', "SELECT * FROM events WHERE id=%s", (ev,))
dump('stage_runs', "SELECT * FROM stage_runs WHERE event_id=%s ORDER BY received_at", (ev,))
dump('club_results', "SELECT * FROM club_results WHERE event_id=%s", (ev,))
dump('best_times via run_id', """
    SELECT bt.id, bt.vclass, bt.track, bt.conditions, bt.category, bt.username,
           bt.stage_time_ms, bt.vehicle_id, bt.livery_id, bt.tyre_compound,
           bt.physics, bt.using_wheel, bt.using_assists, bt.run_id, bt.submitted_at
    FROM best_times bt JOIN stage_runs sr ON sr.id = bt.run_id
    WHERE sr.event_id=%s ORDER BY bt.submitted_at""", (ev,))
dump('club members', """
    SELECT cm.user_id, u.username, cm.role FROM club_members cm
    JOIN users u ON u.id=cm.user_id
    WHERE cm.club_id=(SELECT club_id FROM events WHERE id=%s)""", (ev,))
PYEOF

echo "########## 2. service unit ##########"
systemctl cat dr3-web.service 2>/dev/null | grep -Ev '^\s*#'

echo "########## 3. journal since Dec 14 (LO/dispatch/failures) ##########"
journalctl -u dr3-web.service --since "2026-12-14 00:00:00" --no-pager 2>/dev/null \
  | grep -E '\[LO\]|/lo/|dispatch|Traceback|Error' | tail -n 300

echo "########## 4. nginx log discovery ##########"
ls -la /var/log/nginx/ 2>/dev/null
nginx -T 2>/dev/null | grep -En 'server_name|access_log|location /rally|log_format' | head -n 60

echo "########## 5. nginx access lines: /rally/lo + /api/game since Dec 14 ##########"
for f in /var/log/nginx/access.log /var/log/nginx/*.log; do
  [ -f "$f" ] || continue
  case "$f" in /var/log/nginx/*.gz) continue;; esac
  hits=$(grep -cE '" (GET|POST|HEAD) /rally/(lo/|api/game/)' "$f" 2>/dev/null)
  if [ "${hits:-0}" -gt 0 ]; then
    echo "== $f ($hits lines) =="
    grep -E '" (GET|POST|HEAD) /rally/(lo/|api/game/)' "$f" | tail -n 400
  fi
done
