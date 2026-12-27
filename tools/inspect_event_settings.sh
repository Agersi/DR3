#!/bin/bash
# Dump one championship's stored settings + leg layout (per-leg stage count,
# flat offset) — the shape scoring.py / results_view.py slice with.
# usage: inspect_event_settings.sh <EVENT_ID>
cd /opt/dr3/web || exit 1
EID="${1:?event id required}"

/opt/dr3/.venv/bin/python - "$EID" <<'EOF'
import json, re, sys
eid = sys.argv[1]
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
cur.execute("SELECT id, name, settings_json, legs_json FROM events WHERE id=%s", (eid,))
row = cur.fetchone()
if not row:
    print('NONE')
    sys.exit(0)
print(f'== event {row[0]} "{row[1]}" ==')
print('settings:', row[2])
legs = json.loads(row[3] or '[]')
offset = 0
for li, leg in enumerate(legs):
    n = len((leg or {}).get('stages') or [])
    print(f'  leg R{li+1} (idx {li}): {(leg or {}).get("location", "?")} flat[{offset}..{offset + n - 1}] ({n})')
    offset += n
print(f'  total flat stages: {offset}')
conn.close()
EOF
