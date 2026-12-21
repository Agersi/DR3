#!/bin/bash
# Read-only: print the flat_stage_index -> (round, stage-in-round, name, track_id) map
# for a season/championship event, so we can locate a specific rally's stages.
# usage: inspect_event_stage_map.sh <event_id>
cd /opt/dr3/web
E="${1:?event id required}"

/opt/dr3/.venv/bin/python - "$E" <<'EOF'
import json, re, sys
ev = sys.argv[1]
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
cur.execute('SELECT id, name, legs_json FROM events WHERE id=%s', (ev,))
row = cur.fetchone()
if not row:
    print('event not found'); sys.exit(1)
legs = json.loads(row[2] or '[]')
flat = 0
for ri, leg in enumerate(legs):
    loc = leg.get('location') or leg.get('name') or '?'
    stages = leg.get('stages', [])
    print(f'ROUND {ri}  {loc!r}  ({len(stages)} stages)')
    for si, st in enumerate(stages):
        print(f'   flat={flat:>2}  s{si+1}  track={st.get("track_id")}  {st.get("name")!r}')
        flat += 1
print(f'\ntotal flat stages = {flat}')
EOF
