#!/bin/bash
# Dump one driver's persisted run detail — stage_runs + best_times rows in a
# time window — to answer "why did my upload not land / land incomplete".
# Prints every field that the recent-times / TT boards render, so a missing
# value is visible at a glance.
# Usage (via vps.py --run-script): tools/inspect_user_uploads.sh [USER] [FROM_ISO] [TO_ISO]
#   USER: exact username or SQL LIKE pattern (e.g. %gs%); default agersi
#   FROM/TO: naive-UTC datetimes, default last 72 h
cd /opt/dr3/web
U=${1:-agersi}
/opt/dr3/.venv/bin/python - "$U" "${2:-}" "${3:-}" <<'EOF'
import re, sys
import pymysql

uname = sys.argv[1]
from_iso, to_iso = sys.argv[2], sys.argv[3]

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

like = uname if '%' in uname else uname.replace('_', '\\_')
clause, params = "username=%s", [uname]
if '%' in uname:
    clause, params = "username LIKE %s", [uname]

print("== users ==")
cur.execute(f"SELECT id, username FROM users WHERE {clause} ORDER BY id", params)
for r in cur.fetchall():
    print("  ", r)

where = f"{clause}" + (" AND received_at BETWEEN %s AND %s" if from_iso and to_iso else "")
bp = list(params) + ([from_iso, to_iso] if from_iso and to_iso else [])

print(f"== stage_runs ({uname}) ==")
cur.execute(
    "SELECT id, received_at, source_type, event_id, challenge_id, track_model_id,"
    " vehicle_id, vehicle_class_id, time_ms, player_finished, player_end_status,"
    " race_position, conditions_id, tyre_compound, input_method, camera_position,"
    " flat_stage_index, penalties_ms, LENGTH(splits_json), LENGTH(comp_damage_json),"
    " event_index, stage_index FROM stage_runs WHERE " + where +
    " ORDER BY received_at LIMIT 60", bp)
for r in cur.fetchall():
    print("  id={} {} src={} ev={}/ch={} track={} car={} cls={} t={} fin={} end={} pos={} cond={} comp={} in={} cam={} flat={} pen={} splits={} dmg={} eidx/sidx={}/{}".format(*r))

print(f"== best_times ({uname}) ==")
cur.execute(
    "SELECT id, submitted_at, vclass, track, conditions, category, stage_time_ms,"
    " vehicle_id, livery_id, tyre_compound, physics, nationality_id, run_id,"
    " LENGTH(ghost_data_b64), penalties_ms FROM best_times WHERE " + where.replace('received_at', 'submitted_at') +
    " ORDER BY submitted_at LIMIT 60", bp)
for r in cur.fetchall():
    print("  id={} {} vclass={} track={} cond={} cat={} t={} car={} liv={} comp={} phys={} nat={} run={} ghost={} pen={}".format(*r))
EOF
