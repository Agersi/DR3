#!/bin/bash
# Dump the stored club_results stage arrays for one championship event —
# per driver: total_time_ms + one line per flat stage ordinal with
# time_ms / race_status / penalties_ms (the shape scoring.py consumes).
# usage: inspect_event_entries.sh <EVENT_ID> [USERNAME]
cd /opt/dr3/web || exit 1
EID="${1:?event id required}"
U="${2:-}"

/opt/dr3/.venv/bin/python - "$EID" "$U" <<'EOF'
import json, re, sys
eid, u = sys.argv[1], sys.argv[2]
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
sql = "SELECT username, total_time_ms, stages_json FROM club_results WHERE event_id=%s"
params = [eid]
if u:
    sql += " AND username=%s"
    params.append(u)
sql += " ORDER BY username"
cur.execute(sql, params)
rows = cur.fetchall()
if not rows:
    print('NONE')
for name, total, sj in rows:
    stages = json.loads(sj or '[]')
    print(f'== {name} total_time_ms={total} ({len(stages)} stages) ==')
    for i, s in enumerate(stages):
        t = int((s or {}).get('time_ms', 0) or 0)
        rs = int((s or {}).get('race_status', 0) or 0)
        pen = int((s or {}).get('penalties_ms', 0) or 0)
        if t == 0 and rs == 0 and pen == 0:
            print(f'  S{i+1}: -')
        else:
            print(f'  S{i+1}: t={t} rs={rs} pen={pen}')
conn.close()
EOF
