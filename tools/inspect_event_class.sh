#!/bin/bash
# Inspect a championship event's vehicle-class fields: top-level car_class,
# mode, and per-leg location/car_class (legs_json). Usage: inspect_event_class.sh <event_id>
set -e
EVENT_ID="$1"
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$EVENT_ID" <<'EOF'
import json, re, sys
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
event_id = sys.argv[1]
cur.execute("SELECT id, name, car_class, settings_json, legs_json, start_time, end_time FROM events WHERE id=%s", (event_id,))
row = cur.fetchone()
if not row:
    print(f'event {event_id} not found')
    sys.exit(1)
eid, name, top_class, settings_json, legs_json, start_time, end_time = row
settings = json.loads(settings_json or '{}')
legs = json.loads(legs_json or '[]')
print(f'event: {eid}')
print(f'name: {name}')
print(f'mode: {settings.get("mode")}')
print(f'top-level car_class (Event.car_class): {top_class!r}')
print(f'start_time: {start_time}  end_time: {end_time}')

def leg_hours(leg):
    d = leg.get('duration') or {}
    return ((d.get('days') or 0) * 24 + (d.get('hours') or 0)) + (d.get('mins') or 0) / 60

from datetime import timedelta
t = start_time
for i, leg in enumerate(legs):
    h = leg_hours(leg)
    print(f'leg {i}: window={t} -> {t + timedelta(hours=h)} location={leg.get("location")!r} car_class={leg.get("car_class")!r} stages={len(leg.get("stages", []))}')
    t = t + timedelta(hours=h)
EOF
