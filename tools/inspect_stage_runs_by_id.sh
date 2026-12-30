#!/bin/bash
# Dump specific stage_runs rows by id (plus any best_times rows linked via
# run_id). Read-only. Use after a repair to spot-check what landed.
# Complements inspect_stage_runs.sh, which dumps by event id + filter.
# Usage: inspect_stage_runs_by_id.sh id1,id2,...
cd /opt/dr3/web
IDS="${1:?usage: inspect_stage_runs_by_id.sh id1,id2,...}"
/opt/dr3/.venv/bin/python - "$IDS" <<'EOF'
import re, sys
ids = [int(x) for x in sys.argv[1].split(',') if x.strip()]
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
ph = ','.join(['%s'] * len(ids))
cur.execute(
    "SELECT id, username, received_at, source_type, event_id, challenge_id, "
    "event_index, stage_index, flat_stage_index, track_model_id, location_id, "
    "vehicle_id, time_ms, player_finished, LENGTH(splits_json) AS splits_len "
    f"FROM stage_runs WHERE id IN ({ph}) ORDER BY id", ids)
print("=== stage_runs ===")
for r in cur.fetchall():
    print(f"  #{r[0]} {r[1]} recv={r[2]} src={r[3]} evt={r[4]} chal={r[5]} "
          f"eidx={r[6]} stidx={r[7]} flat={r[8]} track={r[9]} loc={r[10]} "
          f"vid={r[11]} ms={r[12]} fin={r[13]} splits_len={r[14]}")
cur.execute(
    "SELECT id, username, track, vehicle_id, stage_time_ms, run_id "
    "FROM best_times WHERE run_id IN (%s)" % ph, ids)
print("=== best_times (run_id in list) ===")
for r in cur.fetchall():
    print(f"  bt#{r[0]} {r[1]} track={r[2]} vid={r[3]} ms={r[4]} run_id={r[5]}")
EOF
