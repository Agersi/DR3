#!/bin/bash
# Incident investigation: where did a driver's results land (or not)?
#
# Usage: inspect_upload_incidents.sh [USERS_CSV] [EVENTS_CSV] [DAYS]
#   USERS_CSV  comma-separated usernames (default: palidator,GS540,Filipe411)
#   EVENTS_CSV comma-separated web event ids (default: evt-3faeff71,evt-02f8519f)
#   DAYS       lookback window for stage_runs (default 7)
#
# Dumps per event: every club_results row with stage coverage; per user:
# recent stage_runs and best_times rows. Read-only.
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$@" <<'EOF'
import json, re, sys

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

users = [u.strip() for u in (sys.argv[1] if len(sys.argv) > 1 else 'palidator,GS540,Filipe411').split(',') if u.strip()]
events = [e.strip() for e in (sys.argv[2] if len(sys.argv) > 2 else 'evt-3faeff71,evt-02f8519f').split(',') if e.strip()]
days = int(sys.argv[3]) if len(sys.argv) > 3 else 7

for eid in events:
    print(f'== club_results for {eid} ==')
    cur.execute("SELECT username, total_time_ms, attempts_used, stages_json, in_progress_json FROM club_results WHERE event_id=%s ORDER BY id", (eid,))
    for r in cur.fetchall():
        stages = json.loads(r[3] or '[]')
        flat = [s.get('flat_stage_index') for s in stages if isinstance(s, dict)]
        ip = json.loads(r[4] or '{}')
        print(f'  {r[0]}: total={r[1]}ms attempts={r[2]} stages={len(stages)} flat={flat} in_progress_keys={list(ip.keys())}')

for u in users:
    print(f'== stage_runs for {u} (last {days}d) ==')
    cur.execute("""SELECT id, received_at, source_type, event_id, track_model_id, vehicle_id, time_ms,
                          player_finished, penalties_ms, flat_stage_index, conditions_id, tyre_compound
                   FROM stage_runs WHERE username=%s AND received_at >= NOW() - INTERVAL %s DAY
                   ORDER BY received_at""", (u, days))
    for r in cur.fetchall():
        print(f'  id={r[0]} {r[1]} src={r[2]} evt={r[3]} track={r[4]} car={r[5]} time={r[6]}ms fin={r[7]} pen={r[8]} flat={r[9]} cond={r[10]} tyre={r[11]}')

    print(f'== best_times for {u} (recent 30) ==')
    cur.execute("""SELECT vclass, track, conditions, category, physics, tyre_compound, stage_time_ms,
                          submitted_at, run_id, penalties_ms, vehicle_id
                   FROM best_times WHERE username=%s ORDER BY submitted_at DESC LIMIT 30""", (u,))
    for r in cur.fetchall():
        print(f'  vclass={r[0]} track={r[1]} cond={r[2]} cat={r[3]} phys={r[4]} tyre={r[5]} time={r[6]}ms at={r[7]} run_id={r[8]} pen={r[9]} car={r[10]}')
EOF
