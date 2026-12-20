#!/bin/bash
# Ghost-blob inspector: stats on best_times.ghost_data_b64 + dumps N rows as
# JSON (id, username, track, vehicle_id, livery_id, stage_time_ms, physics,
# ghost_b64) after a ===DUMP=== marker so the local tools/ghost_decode_check.py
# can verify them. Read-only.
#   tools/inspect_ghost_blobs.sh [LIMIT] [PHYSICS] [ORDER]
#     LIMIT default 5, PHYSICS default any, ORDER desc|asc by blob size (default desc)
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$@" <<'EOF'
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

limit = int(sys.argv[1]) if len(sys.argv) > 1 else 5
physics = sys.argv[2] if len(sys.argv) > 2 else None
order = (sys.argv[3] if len(sys.argv) > 3 else "desc").lower()
if order not in ("asc", "desc"):
    sys.exit("ORDER must be asc or desc")

cur.execute("SELECT COUNT(*), SUM(ghost_data_b64 IS NOT NULL) FROM best_times")
total, with_ghost = cur.fetchone()
print(f'== best_times: {total} rows, {with_ghost} with ghost blob ==')

cur.execute("""SELECT COUNT(*), MIN(LENGTH(ghost_data_b64)), MAX(LENGTH(ghost_data_b64))
               FROM best_times WHERE ghost_data_b64 IS NOT NULL""")
n, lo, hi = cur.fetchone()
print(f'== base64 length: min {lo}, max {hi} (raw blob = ~3/4 of that) ==')

cur.execute("""SELECT physics, COUNT(*) FROM best_times
               WHERE ghost_data_b64 IS NOT NULL GROUP BY physics ORDER BY 2 DESC""")
print('== by physics ==')
for phys, c in cur.fetchall():
    print(f'   {phys}: {c}')

sql = ("SELECT id, username, track, vehicle_id, livery_id, stage_time_ms, physics, "
       "       submitted_at, ghost_data_b64 "
       "FROM best_times WHERE ghost_data_b64 IS NOT NULL")
args = []
if physics:
    sql += " AND physics=%s"
    args.append(physics)
sql += f" ORDER BY LENGTH(ghost_data_b64) {order.upper()} LIMIT %s"
args.append(limit)
cur.execute(sql, args)
dump = []
for r in cur.fetchall():
    dump.append({'id': r[0], 'username': r[1], 'track': int(r[2]), 'vehicle_id': r[3],
                 'livery_id': r[4], 'stage_time_ms': r[5], 'physics': r[6],
                 'submitted_at': str(r[7]), 'ghost_b64': r[8]})
print('===DUMP===')
print(json.dumps(dump))
EOF
