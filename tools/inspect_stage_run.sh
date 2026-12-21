#!/bin/bash
# Dump one stage_run row by id (all board-relevant columns) for forensics.
# usage: inspect_stage_run.sh <run_id> [more_ids ...]
cd /opt/dr3/web
IDS="${*:-}"

/opt/dr3/.venv/bin/python - "$IDS" <<'EOF'
import re, sys
ids = [int(x) for x in sys.argv[1].split(',') if x.strip().isdigit()]
if not ids:
    print('usage: inspect_stage_run.sh <run_id>[,<id>...]')
    raise SystemExit(1)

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
fmt = ','.join(['%s'] * len(ids))
cur.execute(f"""SELECT id, event_id, username, flat_stage_index, time_ms, player_finished, player_end_status,
                       input_method, camera_position, tyre_compound, splits_json, comp_damage_json, received_at
               FROM stage_runs WHERE id IN ({fmt})""", ids)
cols = ['id','event_id','username','flat_stage_index','time_ms','player_finished','player_end_status',
        'input_method','camera_position','tyre_compound','splits_json','comp_damage_json','received_at']
for row in cur.fetchall():
    print('---')
    for c, v in zip(cols, row):
        if c in ('splits_json','comp_damage_json'):
            v = f'<len={len(v)}>' if isinstance(v, str) else v
        print(f'   {c} = {v}')
EOF
