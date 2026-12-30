#!/bin/bash
# Census of club stage_runs rows with player_finished=0, cross-referenced against
# the authoritative club_results.stages_json entry at the row's flat position.
#
# The EgoNet StageEnded snapshot is the ONLY source of stage_runs.player_finished
# (and track_id). A buggy/lost snapshot can carry player_finished=0 + no track
# even for a stage the driver actually finished — the stage-complete RPC half
# (which writes club_results with the true race_status) does not carry those
# fields, so the row is never corrected. club_results.stages_json[flat].
# race_status (0 = clean finish) is the authoritative finish signal.
#
# A row is FIXABLE (should be player_finished=1) when the club_results entry at
# the flat position is a real submitted clean finish for THIS attempt:
#   race_status == 0, time_ms > 0 (and not a DNF cap marker 900000/1800000),
#   submitted_at not null, AND the row is the same physical run as that entry
#   (row.distance_m == entry.distance_driven within 2 m). The distance gate is
#   what separates a genuine finished run from a DNF row that merely shares a
#   flat with a later, different clean-finish attempt (re-drive): a DNF row has
#   a small distance / end_status 4/5 while the res entry holds the full
#   completion. When the res entry lacks distance_driven, the row must have
#   end_status 0, a near-exact time match (<=5 ms vs res time+penalties) and a
#   timestamp within 10 min of the snapshot.
# Placeholders ({penalties_ms,submitted_at:null,time_ms:0}) and real DNF close-
# outs (race_status 4/5/6) are left untouched.
#
# Read-only census by default. Pass APPLY to commit player_finished=1 on the
# fixable rows. No other column is touched (track_id backfill is separate).
#
# Usage: scan_player_finished_club_runs.sh [APPLY]
cd /opt/dr3/web
/opt/dr3/.venv/bin/python - "$@" <<'EOF'
import datetime, json, re, sys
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
apply = len(sys.argv) > 1 and sys.argv[1] == 'APPLY'

# 1) all club rows with player_finished=0
cur.execute(
    "SELECT id, username, event_id, flat_stage_index, track_id, track_model_id,"
    " location_id, time_ms, player_end_status, distance_m, splits_json, received_at"
    " FROM stage_runs WHERE source_type='club' AND player_finished=0 ORDER BY id")
rows = cur.fetchall()
cols = ['id', 'username', 'event_id', 'flat', 'track_id', 'model', 'loc',
        'time_ms', 'end', 'dist', 'splits', 'at']
runs = [dict(zip(cols, r)) for r in rows]

# 2) fetch club_results for every (event_id, username) pair present
pairs = {(r['event_id'], r['username']) for r in runs if r['event_id']}
res_map = {}
for eid, uname in sorted(pairs):
    cur.execute("SELECT stages_json FROM club_results WHERE event_id=%s AND username=%s",
                (eid, uname))
    r = cur.fetchone()
    stages = []
    if r and r[0]:
        try:
            stages = json.loads(r[0])
        except Exception:
            stages = []
    res_map[(eid, uname)] = stages

fixable, legit_dnf, no_entry, no_flat, diff_attempt = [], [], [], [], []
for r in runs:
    if r['flat'] is None or not r['event_id']:
        no_flat.append(r)
        continue
    stages = res_map.get((r['event_id'], r['username']), [])
    if r['flat'] >= len(stages):
        no_entry.append(r)
        continue
    s = stages[r['flat']]
    rs = s.get('race_status')
    t = int(s.get('time_ms') or 0)
    p = int(s.get('penalties_ms') or 0) + int(s.get('repair_penalty_ms') or 0)
    sa = s.get('submitted_at')
    dd = s.get('distance_driven')
    if rs != 0 or t <= 0 or not sa or t in (900000, 1800000):
        legit_dnf.append((r, rs, t, sa, dd))
        continue
    # entry is a clean finish — is it THIS physical attempt?
    dist = r['dist']
    if dist is not None and dd is not None:
        same = abs(int(dist) - int(dd)) <= 2
    elif dd is None and dist is not None and r['end'] == 0:
        # res entry lacks a distance: fall back to exact time match (<=5 ms
        # vs res time+penalties) + close timestamps (res within 10 min of
        # the snapshot) — a DNF row has end 4/5, a re-drive a different time
        try:
            ra = datetime.datetime.strptime(str(sa)[:19], '%Y-%m-%dT%H:%M:%S')
            dt = abs((r['at'] - ra).total_seconds())
        except Exception:
            dt = 9999
        same = abs(r['time_ms'] - (t + p)) <= 5 and dt <= 600
    elif dist is None and dd is None:
        same = r['end'] == 0 and abs(r['time_ms'] - (t + p)) <= 5
    else:
        diff_attempt.append((r, rs, t, sa, dd))  # one side missing: stay hands-off
        continue
    if same:
        fixable.append((r, rs, t, sa, dd))
    else:
        diff_attempt.append((r, rs, t, sa, dd))

def _split_n(v):
    if v is None:
        return 0
    try:
        a = json.loads(v)
        return len(a) if isinstance(a, list) else 0
    except Exception:
        return 0

print(f'club rows with player_finished=0: {len(runs)}')
print(f'  FIXABLE (finished per club_results, pf should be 1): {len(fixable)}')
print(f'  legit DNF / close-out (race_status!=0 or no finish): {len(legit_dnf)}')
print(f'  same flat, different attempt (distance/time mismatch): {len(diff_attempt)}')
print(f'  no res entry at flat: {len(no_entry)}')
print(f'  no flat / no event: {len(no_flat)}')

def _line(r, rs, t, sa, dd):
    print(f"    run={r['id']} {r['username'][:16]:16} evt={r['event_id']} flat={r['flat']}"
          f" model={r['model']} track_id={r['track_id']} time={r['time_ms']}ms"
          f" end={r['end']} dist={r['dist']} splits={_split_n(r['splits'])} "
          f"res_rs={rs} res_t={t} res_dd={dd} res_at={str(sa)[:19]} at={r['at']}")

print('\n-- FIXABLE (pf 0 -> 1) --')
for r, rs, t, sa, dd in fixable:
    _line(r, rs, t, sa, dd)
print('\n-- legit DNF / no finish (no change) --')
for r, rs, t, sa, dd in legit_dnf:
    _line(r, rs, t, sa, dd)
print('\n-- same flat, different attempt (no change) --')
for r, rs, t, sa, dd in diff_attempt:
    _line(r, rs, t, sa, dd)
print('\n-- no res entry at flat (no change) --')
for r in no_entry:
    print(f"    run={r['id']} {r['username'][:16]:16} evt={r['event_id']} flat={r['flat']}"
          f" model={r['model']} track_id={r['track_id']} time={r['time_ms']}ms at={r['at']}")
print('\n-- no flat / no event (no change) --')
for r in no_flat:
    print(f"    run={r['id']} {r['username'][:16]:16} evt={r['event_id']} flat={r['flat']}"
          f" model={r['model']} track_id={r['track_id']} time={r['time_ms']}ms at={r['at']}")

if apply:
    ids = [r['id'] for r, *_ in fixable]
    if ids:
        fmt = ','.join(['%s'] * len(ids))
        cur.execute(f"UPDATE stage_runs SET player_finished=1 WHERE id IN ({fmt})", ids)
        conn.commit()
        print(f'\nAPPLIED: player_finished=1 on {cur.rowcount} rows (ids {ids})')
    else:
        print('\nAPPLY: nothing to fix')
else:
    print('\n[dry run] re-run with APPLY to commit the fixable rows')
EOF
