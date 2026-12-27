#!/bin/bash
# Dump ALL of a user's stage_runs + best_times rows (any track).
# usage: check_user_stage_runs.sh <username>
cd /opt/dr3/web
U="${1:?username required}"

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

print('== stage_runs (all tracks) ==')
cur.execute("SELECT id, source_type, event_id, challenge_id, event_index, stage_index, track_model_id, vehicle_id, time_ms, player_end_status, penalties_ms, flat_stage_index, conditions_id, LEFT(splits_json, 120), received_at FROM stage_runs WHERE username=%s ORDER BY received_at", (u,))
rows = cur.fetchall()
for r in rows:
    print(r)
if not rows:
    print('NONE')

print('== best_times (all tracks) ==')
cur.execute("SELECT id, track, vehicle_id, physics, conditions, category, stage_time_ms, run_id, submitted_at FROM best_times WHERE username=%s ORDER BY submitted_at", (u,))
rows = cur.fetchall()
for r in rows:
    print(r)
if not rows:
    print('NONE')
EOF
