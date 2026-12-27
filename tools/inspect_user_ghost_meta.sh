#!/bin/bash
# Decode the stored GhostData meta for a user's best_times rows (penalty +
# sector count) - to confirm where a row's penalties_ms came from.
# Usage: python tools/vps.py --run-script tools/inspect_user_ghost_meta.sh [USERNAME]
set -euo pipefail
cd /opt/dr3/web
U="${1:-Niko666}"

/opt/dr3/.venv/bin/python - "$U" <<'EOF'
import importlib.util, re, sys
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
u = sys.argv[1]
cur.execute("SELECT id, track, vclass, stage_time_ms, penalties_ms, ghost_data_b64 "
            "FROM best_times WHERE username=%s ORDER BY id", (u,))
spec = importlib.util.spec_from_file_location('ghost', '/opt/dr3/web/app/ghost.py')
ghost = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ghost)
print(f"user={u}")
for rid, track, vclass, tms, pen, g in cur.fetchall():
    if not g:
        print(f"  row {rid}: no ghost")
        continue
    meta = ghost.decode_meta(g)
    if meta is None:
        print(f"  row {rid}: GHOST DECODE FAILED (b64 len={len(g)})")
        continue
    secs = meta['sector_times_ms']
    print(f"  row {rid}: track={track} vclass={vclass} time_ms={tms} stored_pen={pen}")
    print(f"    ghost: total={meta['total_time_ms']} penalty={meta['penalty_ms']} "
          f"sectors={len(secs)} route={meta['route_id']} veh={meta['vehicle_id']}")
    print(f"    sector tail: {secs[-4:]}")
EOF
