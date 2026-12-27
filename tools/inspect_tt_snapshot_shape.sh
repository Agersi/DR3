#!/bin/bash
# (1) source_type distribution of stage_runs overall + who has timetrial runs;
# (2) best_times rows WITH a run_id: what source types do those runs have;
# (3) full call list for one user from lo_debug.jsonl.
# Usage: python tools/vps.py --run-script tools/inspect_tt_snapshot_shape.sh [USERNAME]
set -euo pipefail
cd /opt/dr3/web
U="${1:-Niko666}"

/opt/dr3/.venv/bin/python - "$U" <<'EOF'
import re, sys, json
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

print("== stage_runs source_type distribution (all time) ==")
cur.execute("SELECT source_type, COUNT(*) FROM stage_runs GROUP BY source_type")
for r in cur.fetchall():
    print(f"  {r[0]}: {r[1]}")

print("\n== timetrial stage_runs: any? last 5 ==")
cur.execute("""SELECT id, username, event_id, stage_index, vehicle_id, track_model_id,
                      LENGTH(splits_json), received_at
               FROM stage_runs WHERE source_type='timetrial' ORDER BY id DESC LIMIT 5""")
rows = cur.fetchall()
print(f"  ({len(rows)} shown)")
for r in rows:
    print(f"  run={r[0]} user={r[1]} event={r[2]} stage={r[3]} vid={r[4]} trk={r[5]} splits_len={r[6]} at={r[7]}")

print("\n== best_times rows with run_id: source types of the runs ==")
cur.execute("""SELECT sr.source_type, COUNT(*) FROM best_times bt JOIN stage_runs sr ON sr.id=bt.run_id
               GROUP BY sr.source_type""")
for r in cur.fetchall():
    print(f"  {r[0]}: {r[1]}")

print("\n== timetrial runs per user (last 30 days) ==")
cur.execute("""SELECT username, COUNT(*) FROM stage_runs
               WHERE source_type='timetrial' AND received_at > NOW() - INTERVAL 30 DAY
               GROUP BY username ORDER BY 2 DESC LIMIT 15""")
for r in cur.fetchall():
    print(f"  {r[0]}: {r[1]}")

print(f"\n== lo_debug calls for {u} (today) ==")
day = None
for line in open('lo_debug.jsonl', 'r', errors='replace'):
    if not line.strip():
        continue
    try:
        rec = json.loads(line)
    except Exception:
        continue
    if rec.get('user') != u:
        continue
    ts = rec.get('ts', '')
    day = ts[:10]
    print(f"  {ts} phy={rec.get('physics')} route={rec.get('route')} fn={rec.get('method')} status={rec.get('status')} note={rec.get('note','')}")
print(f"  (day={day}, total printed above)")
EOF
