#!/bin/bash
# Deep-dive on one driver's club result row + its event shape (legs/stages/bogey),
# for reconstructing an LO session. Usage: inspect_lo_result.sh <EVENT_ID> <USERNAME>
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$1" "$2" <<'PYEOF'
import json, re, sys
ev, un = sys.argv[1], sys.argv[2]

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
cur = conn.cursor(pymysql.cursors.DictCursor)

def show(label, sql, args=()):
    print(f'\n== {label} ==')
    cur.execute(sql, args)
    for r in cur.fetchall():
        print(json.dumps(r, default=str))

show('event', 'SELECT * FROM events WHERE id=%s', (ev,))
show('club', 'SELECT id, name FROM clubs WHERE id=(SELECT club_id FROM events WHERE id=%s)', (ev,))
cur.execute('SELECT * FROM club_results WHERE event_id=%s AND username=%s', (ev, un))
r = cur.fetchone()
if r:
    print('\n== club_results row ==')
    for k in ('id', 'username', 'car', 'vehicle_id', 'total_time_ms', 'attempts_used'):
        print(f'{k} = {r[k]!r}')
    print('stages_json:')
    for i, s in enumerate(json.loads(r['stages_json'] or '[]')):
        print(f'  [{i}]', json.dumps(s, default=str))
    print('in_progress_json:', r['in_progress_json'])
PYEOF
