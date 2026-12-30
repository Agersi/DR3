#!/bin/bash
# Read-only census: every stage_runs row whose flat_stage_index IS NULL (invisible
# to per-stage board run-joins) or whose event_id IS NULL (no event link at all).
# Prints row id, username, event, local stage index, track, time, finish status,
# penalty, splits count, submitted_at — enough to judge each row individually.
# Usage: scan_flat_null_runs.sh
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - <<'EOF'
import re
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
cur.execute("SELECT COUNT(*) FROM stage_runs WHERE flat_stage_index IS NULL AND event_id IS NULL")
print(f"(flat NULL + event NULL = TT rows, expected: {cur.fetchone()[0]})")
print("--- flat_stage_index IS NULL, event_id NOT NULL (club rows) ---")
cur.execute("""
    SELECT id, username, event_id, stage_index, track_id, location_id, time_ms,
           player_finished, player_end_status, penalties_ms, splits_json IS NOT NULL,
           received_at
    FROM stage_runs WHERE flat_stage_index IS NULL AND event_id IS NOT NULL
    ORDER BY received_at
""")
for r in cur.fetchall():
    print(f"  #{r[0]} {r[1]} evt={r[2]} stidx={r[3]} trk={r[4]} loc={r[5]} "
          f"ms={r[6]} fin={r[7]} pes={r[8]} pen={r[9]} splits={r[10]} at={r[11]}")
print("--- event_id IS NULL ---")
cur.execute("""
    SELECT id, username, stage_index, track_id, location_id, time_ms,
           flat_stage_index, player_finished, player_end_status, received_at
    FROM stage_runs WHERE event_id IS NULL
    ORDER BY received_at
""")
for r in cur.fetchall():
    print(f"  #{r[0]} {r[1]} stidx={r[2]} trk={r[3]} loc={r[4]} ms={r[5]} "
          f"flat={r[6]} fin={r[7]} pes={r[8]} at={r[9]}")
EOF
