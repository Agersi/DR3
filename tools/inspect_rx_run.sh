#!/bin/bash
# RX upload forensics for one user + UTC window: what the LO client sent over
# /lo/ (key fields from lo_debug.jsonl) and what landed in the DB
# (stage_runs rows + best_times rows). Read-only.
# Usage (via vps.py --run-script): tools/inspect_rx_run.sh <USER> <YYYY-MM-DD> <HH:MM> <HH:MM>
#   Last two args = window start/end, naive UTC (no spaces allowed in a single arg).
set -u
USER_F="${1:?user}"
DATE_F="${2:?date YYYY-MM-DD}"
START_HM="${3:?start HH:MM}"
END_HM="${4:?end HH:MM}"

echo "== lo_debug.jsonl /lo/ records for $USER_F on $DATE_F $START_HM-$END_HM =="
/opt/dr3/.venv/bin/python - "$USER_F" "${DATE_F} ${START_HM}" "${DATE_F} ${END_HM}" <<'EOF'
import json, sys
from datetime import datetime

user, start_s, end_s = sys.argv[1], sys.argv[2], sys.argv[3]

def parse(s):
    d = datetime.fromisoformat(s.replace('Z', '+00:00'))
    return d.replace(tzinfo=None) if d.tzinfo is not None else d

start, end = parse(start_s), parse(end_s)
try:
    f = open('/opt/dr3/web/lo_debug.jsonl')
except FileNotFoundError:
    print('(no lo_debug.jsonl)')
    sys.exit(0)
n = 0
for line in f:
    try:
        rec = json.loads(line)
    except Exception:
        continue
    if rec.get('user') != user:
        continue
    ts = rec.get('ts') or ''
    try:
        t = parse(ts)
    except Exception:
        continue
    if not (start <= t <= end):
        continue
    n += 1
    req = rec.get('req') or {}
    bits = []
    for k, v in req.items():
        s = repr(v)
        if len(s) > 200:
            s = s[:200] + '...<%d chars>' % len(s)
        bits.append('%s=%s' % (k, s))
    print(ts, rec.get('route'), rec.get('method'), 'st=' + str(rec.get('status')))
    for b in bits:
        print('   ', b)
print('(%d records)' % n)
EOF

echo
echo "== DB rows for $USER_F on $DATE_F $START_HM-$END_HM =="
/opt/dr3/.venv/bin/python - "$USER_F" "${DATE_F} ${START_HM}" "${DATE_F} ${END_HM}" <<'EOF'
import sys, pymysql, re

user, start_s, end_s = sys.argv[1], sys.argv[2], sys.argv[3]
env = {}
for line in open('/opt/dr3/web/.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)',
             env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                       user=m.group(1), password=m.group(2),
                       database=m.group(5).split('?')[0])
cur = conn.cursor()
print('-- stage_runs --')
cur.execute("""SELECT id, source_type, event_id, track_model_id, vehicle_id,
                      time_ms, splits_json, tyre_compound, received_at
               FROM stage_runs WHERE username=%s AND received_at BETWEEN %s AND %s
               ORDER BY received_at""", (user, start_s, end_s))
for row in cur.fetchall():
    print(row)
print('-- best_times --')
cur.execute("""SELECT id, track, conditions, vehicle_id, stage_time_ms,
                      tyre_compound, physics, run_id, submitted_at, splits_json
               FROM best_times WHERE username=%s AND submitted_at BETWEEN %s AND %s
               ORDER BY submitted_at""", (user, start_s, end_s))
for row in cur.fetchall():
    print(row)
EOF
