#!/bin/bash
# Read-only: count a user's completed (player_finished=1) vs total stage_runs
# rows for one club event, plus the per-flat completion list — the exact
# aggregate the event page's "stages completed" count uses (views.py stages_done).
# Usage: probe_user_stages_done.sh <EVENT_ID> <USERNAME>
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "${1:?usage: EVENT_ID USERNAME}" "${2:?usage: EVENT_ID USERNAME}" <<'EOF'
import re, sys
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                       user=m.group(1), password=m.group(2),
                       database=m.group(5).split('?')[0])
cur = conn.cursor()
eid, uname = sys.argv[1], sys.argv[2]
cur.execute(
    "SELECT flat_stage_index, player_finished, time_ms, player_end_status "
    "FROM stage_runs WHERE source_type='club' AND event_id=%s AND username=%s "
    "ORDER BY flat_stage_index", (eid, uname))
rows = cur.fetchall()
done = sum(1 for r in rows if r[1])
print(f'{uname} evt={eid}: total run rows={len(rows)} finished(pf=1)={done}')
for f, pf, t, end in rows:
    print(f'  flat={f} pf={pf} time={t}ms end={end}')
EOF
