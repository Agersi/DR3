#!/bin/bash
# Backfill completed-but-uncredited club stage entries into a driver's
# club_results row. Fixes the pre-2026-12-21 stage-complete 500 (null
# penalties_ms) which persisted stage_runs + best_times but crashed BEFORE
# merging the entry into stages_json, so the championship total was short.
#
# For every flat_stage_index that has a clean finish in stage_runs
# (player_finished=1 AND player_end_status=0 AND time_ms>0) but is not yet
# credited in club_results.stages_json, it rebuilds the entry exactly the way
# api_game_stage_complete's non-DNF branch does: existing placeholder + the
# in_progress[str(idx)] setup snapshot + scoring fields (time_ms, penalties_ms,
# race_status=0, submitted_at) + ghost/telemetry splits when present. Then it
# drops the consumed in_progress keys and recomputes total_time_ms with the
# same formula as live code.
#
# DRY-RUN by default: prints the before/after diff and exits without writing.
# Pass --apply to commit the change. Idempotent: already-credited indices are
# left untouched.
#
# usage: repair_lost_stage_entries.sh <EVENT_ID> <USERNAME> [--apply]
cd /opt/dr3/web
E="${1:?event id required}"
U="${2:?username required}"
M="${3:-}"

/opt/dr3/.venv/bin/python - "$E" "$U" "$M" <<'EOF'
import json, re, sys
ev, un, mode = sys.argv[1], sys.argv[2], (sys.argv[3] or '')
APPLY = (mode == '--apply')

env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor(pymysql.cursors.DictCursor)

# --- event (index -> name/track for readable diff + sanity bound) ---
cur.execute('SELECT id, name, legs_json FROM events WHERE id=%s', (ev,))
event = cur.fetchone()
if not event:
    print(f'ERROR: event {ev} not found'); sys.exit(1)
legs = json.loads(event['legs_json'] or '[]')
idx_name, idx_track, total_stages = {}, {}, 0
for leg in legs:
    for st in leg.get('stages', []):
        idx_name[total_stages] = st.get('name')
        idx_track[total_stages] = st.get('track_id')
        total_stages += 1

# --- result row ---
cur.execute('SELECT * FROM club_results WHERE event_id=%s AND username=%s', (ev, un))
r = cur.fetchone()
if not r:
    print(f'ERROR: no club_results for {un} on {ev}'); sys.exit(1)

stages = json.loads(r['stages_json'] or '[]')
in_progress = json.loads(r['in_progress_json'] or '{}')
old_total = r['total_time_ms']

def credited_time(s):
    return (s.get('time_ms') or 0) if isinstance(s, dict) else 0

# --- clean completions per flat_stage_index (latest run wins) ---
cur.execute(
    'SELECT id, flat_stage_index, time_ms, penalties_ms, vehicle_id, splits_json, received_at '
    'FROM stage_runs '
    'WHERE event_id=%s AND username=%s '
    '  AND flat_stage_index IS NOT NULL AND time_ms > 0 '
    '  AND player_finished=1 AND player_end_status=0 '
    'ORDER BY id', (ev, un))
best = {}
for row in cur.fetchall():
    si = row['flat_stage_index']
    if si is None or si >= total_stages:
        continue
    prev = best.get(si)
    if prev is None or row['id'] > prev['id']:
        best[si] = row

# --- decide which indices to backfill ---
to_fill = []
for si in sorted(best):
    cur_entry = stages[si] if si < len(stages) else None
    if credited_time(cur_entry) > 0:
        continue  # already credited
    to_fill.append(si)

if not to_fill:
    print(f'NOTHING TO DO for {un} on {ev}: every clean completion is already credited.')
    sys.exit(0)

# --- build the new stages list (mirror game_api non-DNF merge) ---
new_stages = [dict(s) if isinstance(s, dict) else {} for s in stages]
def ensure(i):
    while len(new_stages) <= i:
        new_stages.append({'time_ms': 0, 'penalties_ms': 0, 'submitted_at': None})

new_in_progress = {k: v for k, v in in_progress.items()}
plan = []
for si in to_fill:
    ensure(si)
    run = best[si]
    snap = {k: v for k, v in (in_progress.get(str(si), {}) or {}).items() if v is not None}
    entry = {**(new_stages[si] or {}), **snap}
    entry['time_ms'] = run['time_ms']
    entry['penalties_ms'] = run['penalties_ms'] or 0
    entry['race_status'] = 0
    ra = run['received_at']
    entry['submitted_at'] = (ra.isoformat(sep=' ') if hasattr(ra, 'isoformat') else str(ra))
    if run.get('splits_json'):
        try:
            entry['splits'] = json.loads(run['splits_json'])
        except Exception:
            pass
    new_stages[si] = entry
    new_in_progress.pop(str(si), None)
    plan.append((si, idx_name.get(si), run['time_ms'], entry['penalties_ms'], run['id']))

new_total = sum(
    (s.get('time_ms') or 0) + (s.get('penalties_ms') or 0)
    for s in new_stages if (s.get('time_ms') or 0) > 0
)

# --- report ---
print(f'event   : {ev} ({event["name"]})  total stages={total_stages}')
print(f'driver  : {un}  club_results id={r["id"]}')
print(f'BEFORE  : total_time_ms={old_total}  credited_idx={[i for i,s in enumerate(stages) if credited_time(s)>0]}')
print(f'FILL    :')
for si, name, t, pen, rid in plan:
    print(f'   idx{si:>2} {str(name):<28} +{t}ms (pen {pen})  <- stage_run #{rid}')
print(f'AFTER   : total_time_ms={new_total}  credited_idx={[i for i,s in enumerate(new_stages) if (s.get("time_ms") or 0)>0]}')
print(f'in_progress keys: BEFORE {sorted(in_progress)}  AFTER {sorted(new_in_progress)}')
print(f'delta   : +{new_total - old_total}ms')

if not APPLY:
    print('\nDRY RUN — nothing written. Re-run with --apply to commit.')
    sys.exit(0)

cur.execute(
    'UPDATE club_results SET stages_json=%s, in_progress_json=%s, total_time_ms=%s WHERE id=%s',
    (json.dumps(new_stages), json.dumps(new_in_progress), new_total, r['id']))
conn.commit()
print(f'\nAPPLIED: {r["id"]} updated ({cur.rowcount} row).')
EOF
