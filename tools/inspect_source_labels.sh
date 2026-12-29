#!/bin/bash
# Verify run-source labeling on the live DB: stage_runs.source_type
# distribution; 'event'-labeled rows lacking a best_times sibling (the ct=-1
# rule only files 'event' when a matching PostTime row exists, so any hit here
# is a mislabel); and samples of recent 'event' / 'unknown' rows ('unknown' is
# where TT DNFs/retires without PostTime must land).
# Usage (via vps.py --run-script): tools/inspect_source_labels.sh [LIMIT]
cd /opt/dr3/web
L=${1:-20}
/opt/dr3/.venv/bin/python - "$L" <<'EOF'
import re, sys
import pymysql

limit = int(sys.argv[1])
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()

print("== stage_runs.source_type distribution ==")
cur.execute("SELECT source_type, COUNT(*) FROM stage_runs GROUP BY source_type ORDER BY 2 DESC")
for r in cur.fetchall():
    print(f"   {r[0]}: {r[1]}")

print("== 'event' rows WITHOUT a best_times sibling (mislabel candidates) ==")
cur.execute("""
SELECT sr.id, sr.username, sr.track_model_id, sr.time_ms, sr.received_at
FROM stage_runs sr
WHERE sr.source_type = 'event' AND sr.time_ms > 0
  AND NOT EXISTS (
    SELECT 1 FROM best_times bt
    WHERE bt.username COLLATE utf8mb4_unicode_ci = sr.username COLLATE utf8mb4_unicode_ci
      AND bt.track COLLATE utf8mb4_unicode_ci = LEFT(CAST(sr.track_model_id AS CHAR), 8)
      AND ABS(bt.stage_time_ms - sr.time_ms) <= 10000
  )
ORDER BY sr.received_at DESC LIMIT %s""", (limit,))
rows = cur.fetchall()
print(f"   {len(rows)} rows:")
for r in rows:
    print("  ", r)

print("== latest 'event' rows ==")
cur.execute("""SELECT id, username, track_model_id, time_ms, received_at
FROM stage_runs WHERE source_type='event' ORDER BY received_at DESC LIMIT %s""", (limit,))
for r in cur.fetchall():
    print("  ", r)

print("== latest 'unknown' rows (TT DNF/retire without PostTime must land here) ==")
cur.execute("""SELECT id, username, track_model_id, time_ms, player_finished, received_at
FROM stage_runs WHERE source_type='unknown' ORDER BY received_at DESC LIMIT %s""", (limit,))
for r in cur.fetchall():
    print("  ", r)
EOF
