#!/bin/bash
# Repair the unmerged stage-run twin pairs left by the stale-snapshot merge
# bug (fixed in code 2026-12-30): one run filed as TWO stage_runs rows — the
# stage-complete event half (event_id set, no track/splits) and the snapshot
# half (track + splits, event_id NULL) — because the collapse query under the
# GET_LOCK read a REPEATABLE READ snapshot pinned before the lock was granted.
# Per pair "TARGET SOURCE": TARGET is the snapshot row (the one
# best_times.run_id points at), SOURCE is the event twin. The merge copies
# the missing event half (event_id, flat index) onto TARGET, re-points any
# best_times.run_id that still references SOURCE, and deletes SOURCE.
# Refuses any pair that fails its safety checks (same run, event half on the
# source side, snapshot half on the target side).
# Usage: repair_split_stage_run_twins.sh [TARGET SOURCE ...]
# Defaults: the four DonDiEGO66 Dec-30-2026 pairs in WRC 2010's.
cd /opt/dr3/web
ARGS=("$@")
[ ${#ARGS[@]} -eq 0 ] && ARGS=(4480 4479 4466 4465 4464 4463 4459 4458)
/opt/dr3/.venv/bin/python - "${ARGS[@]}" <<'EOF'
import re, sys
ids = [int(a) for a in sys.argv[1:]]
if len(ids) % 2:
    sys.exit("odd number of ids — expected TARGET SOURCE pairs")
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

COLS = ("id, username, received_at, source_type, event_id, challenge_id, "
        "event_index, stage_index, track_model_id, vehicle_id, time_ms, "
        "player_finished, tyre_compound, conditions_id, flat_stage_index, "
        "LENGTH(splits_json) AS splits_len, LENGTH(comp_damage_json) AS dmg_len")
IDX = {c: i for i, c in enumerate(
    "id username received_at source_type event_id challenge_id event_index "
     "stage_index track_model_id vehicle_id time_ms player_finished "
     "tyre_compound conditions_id flat_stage_index splits_len dmg_len".split())}

def row_for(rid):
    cur.execute(f"SELECT {COLS} FROM stage_runs WHERE id=%s", (rid,))
    r = cur.fetchone()
    return dict(zip(IDX, r)) if r else None

def show(r):
    if not r:
        print("  row MISSING")
        return
    print(f"  row#{r['id']}: user={r['username']} recv={r['received_at']} "
          f"src={r['source_type']} event={r['event_id']} chal={r['challenge_id']} "
          f"eidx={r['event_index']} track={r['track_model_id']} vid={r['vehicle_id']} "
          f"ms={r['time_ms']} fin={r['player_finished']} comp={r['tyre_compound']} "
          f"cond={r['conditions_id']} flat={r['flat_stage_index']} "
          f"splits={'yes(%d)' % r['splits_len'] if r['splits_len'] else 'no'}")

ok = True
for i in range(0, len(ids), 2):
    t_id, s_id = ids[i], ids[i + 1]
    print(f"\n=== pair: target #{t_id} <- source #{s_id} ===")
    t, s = row_for(t_id), row_for(s_id)
    if not t or not s:
        print("  ABORT pair: missing row — no change")
        ok = False
        continue
    show(t); show(s)
    checks = [
        (t['username'] == s['username'], "username mismatch"),
        (t['challenge_id'] == s['challenge_id'], "challenge_id mismatch"),
        (t['event_index'] == s['event_index'], "event_index mismatch"),
        (t['vehicle_id'] == s['vehicle_id'], "vehicle_id mismatch"),
        (t['track_model_id'] == s['track_model_id']
         or t['track_model_id'] is None or s['track_model_id'] is None,
         "track_model_id mismatch"),
        (s['event_id'] is not None, "source has no event_id (not the event half)"),
        (t['event_id'] is None, "target already has an event_id (not the snapshot half)"),
        (abs((t['time_ms'] or 0) - (s['time_ms'] or 0)) <= 1000, "time drift > 1 s"),
    ]
    bad = [msg for passed, msg in checks if not passed]
    if bad:
        print(f"  ABORT pair: {', '.join(bad)} — no change")
        ok = False
        continue
    cur.execute("SELECT id, username, run_id FROM best_times WHERE run_id IN (%s, %s)",
                (s_id, t_id))
    for bid, bu, run in cur.fetchall():
        print(f"  best_times#{bid} ({bu}) run_id={run}")
    # Merge the event half onto the snapshot row.
    cur.execute(
        "UPDATE stage_runs SET event_id=%s, "
        "flat_stage_index=COALESCE(flat_stage_index, %s) WHERE id=%s",
        (s['event_id'], s['flat_stage_index'], t_id))
    # Re-point any best_times pointer that still references the twin.
    cur.execute("UPDATE best_times SET run_id=%s WHERE run_id=%s", (t_id, s_id))
    if cur.rowcount:
        print(f"  best_times.run_id re-pointed #{s_id} -> #{t_id} ({cur.rowcount} rows)")
    cur.execute("DELETE FROM stage_runs WHERE id=%s", (s_id,))
    conn.commit()
    show(row_for(t_id))
    print("  MERGED + twin deleted")
print("\nRESULT:", "OK" if ok else "SOME PAIRS ABORTED")
EOF
