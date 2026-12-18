#!/bin/bash
# Find a user's TT/stage uploads in best_times + their recent /lo/ IPs from the nginx log.
# usage: lo_user_activity.sh <username> [HH:MM window start] [HH:MM window end]  (UTC, today)
cd /opt/dr3/web
U="${1:?username required}"
W0="${2:-}"
W1="${3:-}"

/opt/dr3/.venv/bin/python - "$U" <<'EOF'
import re, sys
u = sys.argv[1]
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()

print('== user ==')
cur.execute("SELECT id, username, email_verified, created_at FROM users WHERE username=%s", (u,))
print(cur.fetchall() or 'NOT FOUND')

print('== best_times (all rows, newest first) ==')
cur.execute("""SELECT id, vehicle_id, track, conditions, category, tyre_compound, physics,
                      stage_time_ms, run_id, submitted_at
               FROM best_times WHERE username=%s ORDER BY submitted_at DESC LIMIT 30""", (u,))
for r in cur.fetchall():
    print(r)

print('== stage_runs (last 10) ==')
cur.execute("""SELECT id, source_type, event_id, stage_index, time_ms, player_end_status, received_at
               FROM stage_runs WHERE username=%s ORDER BY received_at DESC LIMIT 10""", (u,))
for r in cur.fetchall():
    print(r)
EOF

if [ -n "$W0" ] && [ -n "$W1" ]; then
  echo "== dr3_lo.log lines in window $W0-$W1 (today) =="
  grep "POST /rally/lo/" /var/log/nginx/dr3_lo.log \
    | awk -v w0="$W0" -v w1="$W1" '{split($3, a, ":"); t = a[2] ":" a[3]; if (t >= w0 && t <= w1) print $1, $3, $8, $9, $10}' \
    | sort | uniq -c | sort -rn | head -n 40 || true
fi
