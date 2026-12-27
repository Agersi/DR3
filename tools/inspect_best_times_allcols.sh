#!/bin/bash
# Dump every non-blob column of one user's best_times rows.
# Usage: python tools/vps.py --run-script tools/inspect_best_times_allcols.sh [USERNAME]
set -euo pipefail
cd /opt/dr3/web
U="${1:-Niko666}"
/opt/dr3/.venv/bin/python - "$U" <<'EOF'
import re, sys
u = sys.argv[1]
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
cur.execute("""SELECT * FROM best_times WHERE username=%s ORDER BY id""", (u,))
cols = [c[0] for c in cur.description]
for r in cur.fetchall():
    print(f"== id={r[0]} ==")
    for k, v in zip(cols, r):
        if k in ('ghost_data_b64', 'splits_json'):
            print(f"  {k} = <{len(v or '')} chars>")
        else:
            print(f"  {k} = {v!r}")
EOF
