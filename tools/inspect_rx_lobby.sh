#!/bin/bash
# Inspect rallycross uploads on the live DR3 DB — the "lobby RX full-time" probe.
#   1) stage_runs with source_type='lobby' (all tracks, lookback window)
#   2) best_times rows on RX tracks (the TT leaderboard source)
#   3) non-club stage_runs on RX tracks (the recent-times source)
#   4) club stage_runs on RX tracks (comparison: per-lap PostTime behaviour)
#   5) lo_debug.jsonl lobby-route lines, when DR3_LO_DEBUG is enabled
# Usage (via vps.py --run-script): tools/inspect_rx_lobby.sh [DAYS]
# DAYS = lookback window for the stage_runs sections (default 30). Token never printed.
cd /opt/dr3/web
DAYS=${1:-30}
echo "== lo_debug.jsonl presence =="
ls -la /opt/dr3/web/*.jsonl 2>/dev/null || echo "(no jsonl dumps in /opt/dr3/web)"
/opt/dr3/.venv/bin/python - "$DAYS" <<'EOF'
import re, sys, pymysql

days = int(sys.argv[1])
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()

# RX track model ids (dr2server/game_data.Track — the freeplay/TT RX set).
RX_TRACKS = (639, 565, 436, 638, 536, 640, 641, 478, 537, 642, 538, 476, 643)

print("== 1) stage_runs source_type='lobby' (last %d days) ==" % days)
cur.execute("""SELECT id, username, track_model_id, vehicle_id, time_ms, splits_json,
                      tyre_compound, received_at
               FROM stage_runs WHERE source_type='lobby'
                 AND received_at >= NOW() - INTERVAL %s DAY
               ORDER BY received_at DESC""", (days,))
for row in cur.fetchall():
    print(row)

print("== 2) best_times on RX tracks (all history) ==")
cur.execute("""SELECT id, username, vehicle_id, track, conditions, stage_time_ms,
                      tyre_compound, physics, run_id, submitted_at, splits_json
               FROM best_times WHERE track IN %s
               ORDER BY submitted_at DESC""", (RX_TRACKS,))
for row in cur.fetchall():
    print(row)

print("== 3) non-club stage_runs on RX tracks (last %d days) ==" % days)
cur.execute("""SELECT id, username, source_type, track_model_id, vehicle_id, time_ms,
                      splits_json, tyre_compound, received_at
               FROM stage_runs WHERE track_model_id IN %s AND source_type <> 'club'
                 AND received_at >= NOW() - INTERVAL %s DAY
               ORDER BY received_at DESC""", (RX_TRACKS, days))
for row in cur.fetchall():
    print(row)

print("== 4) club stage_runs on RX tracks (last %d days) ==" % days)
cur.execute("""SELECT id, username, event_id, track_model_id, vehicle_id, time_ms,
                      splits_json, received_at
               FROM stage_runs WHERE track_model_id IN %s AND source_type='club'
                 AND received_at >= NOW() - INTERVAL %s DAY
               ORDER BY received_at DESC""", (RX_TRACKS, days))
for row in cur.fetchall():
    print(row)

print("== 5) lo_debug.jsonl lobby-route digest ==")
try:
    import json as _json
    n = 0
    with open('/opt/dr3/web/lo_debug.jsonl') as f:
        for line in f:
            try:
                rec = _json.loads(line)
            except Exception:
                continue
            if rec.get('route') == 'lobby':
                n += 1
                print(rec.get('ts'), rec.get('user'), rec.get('method'), rec.get('status'))
    if n == 0:
        print("(no lobby-route records)")
except FileNotFoundError:
    print("(lo_debug.jsonl not present — DR3_LO_DEBUG off)")
EOF
