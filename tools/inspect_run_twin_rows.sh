#!/bin/bash
# Find best_times rows in the last N hours whose run_id is shared by >1 row
# (a failed merge: one run, two best rows) and dump both the best_times rows
# (all columns, blobs as lengths) and the linked stage_runs rows.
#
# Usage: python tools/vps.py --run-script tools/inspect_run_twin_rows.sh [HOURS=24] [LIMIT=50]
set -euo pipefail
cd /opt/dr3/web
HOURS="${1:-24}"
LIMIT="${2:-50}"
/opt/dr3/.venv/bin/python - "$HOURS" "$LIMIT" <<'EOF'
import re, sys
hours = int(sys.argv[1])
limit = int(sys.argv[2])

env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1),
                       password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()

# Twin run_ids in the window (window on the newest row of the group).
cur.execute("""
SELECT run_id, COUNT(*) n, MIN(id) min_id, MAX(id) max_id,
       MAX(submitted_at) newest
FROM best_times
WHERE run_id IS NOT NULL
  AND submitted_at >= NOW() - INTERVAL %s HOUR
GROUP BY run_id
HAVING COUNT(*) > 1
ORDER BY newest DESC
LIMIT %s
""", (hours, limit))
twin_ids = [r[0] for r in cur.fetchall()]
print(f'twin run_ids in last {hours}h: {len(twin_ids)}')

if twin_ids:
    q = ','.join(['%s'] * len(twin_ids))
    cur.execute(f"""SELECT * FROM best_times WHERE run_id IN ({q})
                    ORDER BY run_id, id""", tuple(twin_ids))
    cols = [c[0] for c in cur.description]
    for r in cur.fetchall():
        print(f'== best_times run_id={r[cols.index("run_id")]} ==')
        for k, v in zip(cols, r):
            if k in ('ghost_data_b64', 'splits_json'):
                print(f'  {k} = <{len(v or b"")} bytes>')
            else:
                print(f'  {k} = {v!r}')
    # The linked stage_runs rows.
    cur.execute(f"""SELECT * FROM stage_runs WHERE id IN ({q})
                    ORDER BY id""", tuple(twin_ids))
    scols = [c[0] for c in cur.description]
    for r in cur.fetchall():
        print(f'== stage_runs id={r[0]} ==')
        for k, v in zip(scols, r):
            if k in ('tuning_setup_b64', 'comp_damage_json', 'splits_json'):
                print(f'  {k} = <{len(v or b"")} bytes>')
            else:
                print(f'  {k} = {v!r}')
else:
    # Widen: any twins regardless of window (census of the oldest).
    cur.execute("""SELECT run_id, COUNT(*) n, GROUP_CONCAT(id) ids
                   FROM best_times WHERE run_id IS NOT NULL
                   GROUP BY run_id HAVING COUNT(*) > 1
                   ORDER BY MAX(id) DESC LIMIT %s""", (limit,))
    rows = cur.fetchall()
    print(f'census: {len(rows)} twin run_ids total')
    for rid, n, ids in rows:
        print(f'  run_id={rid} rows={n} best_ids={ids}')
EOF
