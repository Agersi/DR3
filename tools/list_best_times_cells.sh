#!/bin/bash
# List the most-populated (vclass, track, conditions) cells in best_times so a
# live TT-board probe (tools/inspect_tt_lb.sh) can target real data.
# Usage: via vps.py --run-script tools/list_best_times_cells.sh [LIMIT]
cd /opt/dr3/web
LIMIT=${1:-8}
/opt/dr3/.venv/bin/python - "$LIMIT" <<'EOF'
import re, sys, pymysql
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()
cur.execute("SELECT vclass, track, conditions, COUNT(*), MIN(stage_time_ms) FROM best_times GROUP BY vclass, track, conditions ORDER BY COUNT(*) DESC, MIN(stage_time_ms) LIMIT %s", (int(sys.argv[1]),))
for row in cur.fetchall():
    print(f"vclass={row[0]} track={row[1]} conditions={row[2]} rows={row[3]} best_ms={row[4]}")
EOF
