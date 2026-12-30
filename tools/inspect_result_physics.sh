#!/bin/bash
# Read-only: list the event's stages_json entries whose physics tag is OUTSIDE
# the event's allowed physics scope (settings.physics; 'orig' = vanilla/untagged).
# These are the entries a physics-scoped board (in-game session board, per-model
# TT boards) would treat as "never driven" — the usual cause of a driven stage
# looking missing. Prints only the anomalies, with time/penalty/rs for context.
# Usage: inspect_result_physics.sh <EVENT_ID> [USERNAME]
cd /opt/dr3/web
E="${1:?usage: inspect_result_physics.sh EVENT_ID [USERNAME]}"
U="${2:-}"
/opt/dr3/.venv/bin/python - "$E" "$U" <<'EOF'
import json, re, sys
eid, uname = sys.argv[1], sys.argv[2]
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
cur.execute("SELECT settings_json FROM events WHERE id=%s", (eid,))
row = cur.fetchone()
if not row:
    sys.exit(f"no such event: {eid}")
try:
    settings = json.loads(row[0] or '{}')
except ValueError:
    settings = {}
scope = settings.get('physics')
scope = [str(p) for p in scope] if isinstance(scope, list) and scope else None
print(f"event {eid} settings.physics = {scope}")
cur.execute("SELECT username, stages_json FROM club_results WHERE event_id=%s", (eid,))
for u, sj in cur.fetchall():
    if uname and u != uname:
        continue
    st = json.loads(sj or '[]') or []
    bad = []
    for i, e in enumerate(st):
        if not isinstance(e, dict) or not e:
            continue
        t = int(e.get('time_ms') or 0)
        rs = int(e.get('race_status') or 0)
        if t <= 0 and rs == 0:
            continue
        tag = e.get('physics') or 'orig'
        if scope is not None and tag not in scope:
            bad.append(f"S{i+1}:{tag}(t={t},rs={rs},pen={int(e.get('penalties_ms') or 0)})")
    if bad:
        print(f"{u}: " + ', '.join(bad))
EOF
