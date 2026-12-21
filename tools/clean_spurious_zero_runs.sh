#!/bin/bash
# Remove spurious stage_runs that shadow a valid run on the events-tab board.
# _stage_runs_by_user() (results_view.py) picks the LATEST-by-received_at run per
# (user,flat) with NO validity filter, so a malformed time_ms=0 "finished" run
# submitted after a good one makes the board show blank input/camera/splits/tyre.
# Board TIMES come from club_results.stages_json (credited entries), never from
# stage_runs — deleting these rows cannot change any displayed time.
#
# A row is a candidate when: time_ms=0, flat_stage_index set, AND a valid run
# exists for the same (event,user,flat) (time>0, end=0, finished). player_finished
# is NOT required on the zero-run — _stage_runs_by_user() filters on nothing, so a
# not-finished 0ms half-merged record still shadows a good run. Only such shadowing
# noise is removed; a zero-run that is the ONLY record for a slot is left alone.
# Idempotent (re-run finds nothing once cleaned).
#
# DRY-RUN by default; pass --apply to delete.
# usage: clean_spurious_zero_runs.sh [days] [--apply]   (default 3)
cd /opt/dr3/web
D="${1:-3}"
M="${2:-}"

/opt/dr3/.venv/bin/python - "$D" "$M" <<'EOF'
import re, sys
from datetime import timedelta
days = int(sys.argv[1])
APPLY = (len(sys.argv) > 2 and sys.argv[2] == '--apply')

env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)', env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306), user=m.group(1), password=m.group(2), database=m.group(5).split('?')[0])
cur = conn.cursor()

# candidate spurious zero-runs in window
cur.execute("""SELECT id, event_id, username, flat_stage_index, time_ms, player_finished, player_end_status, received_at
               FROM stage_runs
               WHERE time_ms=0 AND flat_stage_index IS NOT NULL
                 AND received_at >= NOW() - INTERVAL %s DAY
               ORDER BY event_id, username, flat_stage_index, id""", (days,))
cands = cur.fetchall()

# valid runs per slot
cur.execute("""SELECT event_id, username, flat_stage_index, id, time_ms, received_at
               FROM stage_runs
               WHERE time_ms>0 AND player_end_status=0 AND player_finished=1 AND flat_stage_index IS NOT NULL""")
valid = {}
for ev, u, flat, rid, t, at in cur.fetchall():
    valid.setdefault((ev, u, flat), []).append((rid, t, at))

to_delete = []
for rid, ev, u, flat, t, fin, end, at in cands:
    v = valid.get((ev, u, flat))
    if not v:
        continue  # only-record-for-slot; leave alone
    best = min(v, key=lambda x: x[1])
    to_delete.append((rid, ev, u, flat, fin, at, best))

to_delete.sort()
print(f'window = last {days} days   spurious shadowing zero-runs = {len(to_delete)}   mode={"APPLY" if APPLY else "DRY-RUN"}')
for rid, ev, u, flat, fin, at, (vid, vt, vat) in to_delete:
    print(f'   del run#{rid}  {ev}  {u:<14} flat={flat:>2}  zero-run(fin={fin})@{at}  (shadows valid #{vid} t={vt}@{vat})')

if not to_delete:
    print('NOTHING TO DO — no shadowing zero-runs in window.')
    sys.exit(0)

if not APPLY:
    print('\nDRY RUN — nothing deleted. Re-run with --apply to commit.')
    sys.exit(0)

ids = [r[0] for r in to_delete]
fmt = ','.join(['%s'] * len(ids))
cur.execute(f'DELETE FROM stage_runs WHERE id IN ({fmt}) AND time_ms=0', ids)
conn.commit()
print(f'\nAPPLIED: deleted {cur.rowcount} spurious zero-run(s).')
EOF
