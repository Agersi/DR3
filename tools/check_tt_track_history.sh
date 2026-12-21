#!/bin/bash
# Check a user's TT/stage history for specific tracks (default: Pikes Peak Gravel 677-680).
# usage: check_tt_track_history.sh <username> [TRACK_CSV]
cd /opt/dr3/web
U="${1:?username required}"
TRACKS="${2:-677,678,679,680}"

/opt/dr3/.venv/bin/python - "$U" "$TRACKS" <<'EOF'
import re, sys
u = sys.argv[1]
tracks = [int(t) for t in sys.argv[2].split(',') if t]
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

print('== best_times total ==')
cur.execute("SELECT COUNT(*) FROM best_times WHERE username=%s", (u,))
print(cur.fetchone())

inlist = ",".join(str(int(t)) for t in tracks)  # ints only -> safe to inline

print(f'== best_times for tracks {tracks} ==')
q = ("SELECT id, track, vehicle_id, physics, conditions, category, stage_time_ms, run_id, submitted_at "
     "FROM best_times WHERE username=%%s AND track IN (%s) ORDER BY submitted_at") % inlist
cur.execute(q, (u,))
rows = cur.fetchall()
print(rows or 'NONE')

print(f'== stage_runs for tracks {tracks} ==')
q2 = ("SELECT id, source_type, event_id, track_model_id, vehicle_id, time_ms, player_end_status, received_at "
      "FROM stage_runs WHERE username=%%s AND track_model_id IN (%s) ORDER BY received_at") % inlist
cur.execute(q2, (u,))
rows = cur.fetchall()
print(rows or 'NONE')

print('== best_times span ==')
cur.execute("SELECT MIN(submitted_at), MAX(submitted_at) FROM best_times WHERE username=%s", (u,))
print(cur.fetchone())
EOF
