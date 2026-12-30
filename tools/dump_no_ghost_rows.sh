#!/bin/bash
# Dump best_times rows in a window that have NO ghost blob — i.e. rows whose
# PostTime never arrived (the ghost blob is the PostTime completeness flag).
# Club rows normally DO carry ghosts (Dec-20+ census: 575/583), so a ghost-less
# club row is a lost PostTime; only src=lobby (RX) rows are ghost-less by
# design (snapshot-only uploads, no PostTime). Prints username,
# class/track/cat/livery/physics so each row can be classified at a glance.
# Companion to tools/inspect_posttime_loss.sh.
# Usage (via vps.py --run-script): tools/dump_no_ghost_rows.sh FROM_ISO TO_ISO
F=${1:?from datetime YYYY-MM-DDTHH:MM:SS}
T=${2:?to datetime YYYY-MM-DDTHH:MM:SS}
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$F" "$T" <<'EOF'
import re, sys
import pymysql

def norm(s):
    return s.replace("T", " ", 1)

from_iso, to_iso = norm(sys.argv[1]), norm(sys.argv[2])

env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                       user=m.group(1), password=m.group(2),
                       database=m.group(5).split('?')[0])
cur = conn.cursor()

cur.execute(
    "SELECT b.submitted_at, b.username, b.vclass, b.track, b.conditions,"
    " b.category, b.stage_time_ms, b.vehicle_id, b.livery_id, b.physics,"
    " r.source_type, r.event_id, r.player_finished"
    " FROM best_times b LEFT JOIN stage_runs r ON r.id = b.run_id"
    " WHERE b.ghost_data_b64 IS NULL AND b.submitted_at BETWEEN %s AND %s"
    " ORDER BY b.submitted_at", (from_iso, to_iso))
for (at, u, vc, trk, cd, cat, t, car, liv, phys, src, ev, fin) in cur.fetchall():
    kind = "club" if src == "club" else (src or "?")
    print(f"  {at} {u} vclass={vc} track={trk} cond={cd} cat={cat} t={t}"
          f" car={car} liv={liv} phys={phys} src={kind} ev={ev} fin={fin}")
EOF
