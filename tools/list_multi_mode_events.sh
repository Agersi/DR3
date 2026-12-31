#!/bin/bash
# List events stored in multi mode (shared window, all stages drivable) —
# donor candidates for tools/create_test_event.py.
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - <<'EOF'
import json, re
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
cur.execute("""SELECT id, club_id, name, start_time, end_time, active,
                      JSON_LENGTH(legs_json) AS legs, settings_json
               FROM events
               WHERE settings_json LIKE '%"mode": "multi"%'
                  OR settings_json LIKE '%"mode":"multi"%'""")
for r in cur.fetchall():
    legs = r[6]
    settings = json.loads(r[7] or '{}')
    print(f'{r[0]} club={r[1]} "{r[2]}" {r[3]} -> {r[4]} active={r[5]} legs={legs} '
          f'settings={ {k: v for k, v in settings.items() if k != "vehicle_ids"} }')
EOF
