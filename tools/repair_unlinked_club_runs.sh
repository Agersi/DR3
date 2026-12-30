#!/bin/bash
# Repair the unlinked run data found by tools/scan_unlinked_club_runs.sh:
#   1. TWIN GROUPS - one run filed as multiple stage_runs rows (the
#      stale-snapshot collapse bug, fixed 2026-12-30 in 212e417). Keep the row
#      best_times.run_id points at (else the most complete row), backfill the
#      fields only the siblings have (event_id, flat_stage_index, track,
#      splits, conditions, penalties, comp damage, source), re-point any
#      best_times.run_id that referenced a deleted row, delete the rest.
#   2. NO-EVENT    - club row without event_id: backfill event_id from the
#      challenge_id -> event_id map (same challenge, any user).
#   3. BT-ORPHAN   - best_times row with NULL/dangling run_id: set run_id when
#      exactly one candidate stage_runs row matches (user + car + track +
#      <=1 s; a candidate deleted by step 1 maps to its survivor).
#
# Safety: clustering replicates the census exactly (same user/challenge/
# event_index/vehicle, <=1 s time drift, <=120 s received gap, track
# compatible). A group is ABORTED (left untouched) if its rows carry
# conflicting event_ids or more than 1 s total time spread. Flat-stage
# conflicts are never invented: a survivor without a flat only gets one when
# all siblings agree.
#
# 4. FLAT OVERRIDE - optional third argument, comma-separated run_id=flat
#    pairs: sets the survivor's flat_stage_index to a value verified against
#    the championship layout (legs_json) when the sibling rows disagreed.
#
# Default is DRY RUN (prints the plan, changes nothing). Pass APPLY as the
# second argument to commit (one transaction per group).
# Idempotent: a second run finds nothing to do.
# Usage: repair_unlinked_club_runs.sh [DAYS] [APPLY] [FLAT_OVERRIDES]
cd /opt/dr3/web
DAYS="${1:-7}"
APPLY="${2:-dry}"
FLAT_OVERRIDES="${3:-}"
/opt/dr3/.venv/bin/python - "$DAYS" "$APPLY" "$FLAT_OVERRIDES" <<'EOF'
import re, sys
from datetime import timedelta
from collections import defaultdict
days = int(sys.argv[1])
APPLY = sys.argv[2] == 'APPLY'
flat_overrides = {}
for pair in sys.argv[3].split(','):
    pair = pair.strip()
    if not pair:
        continue
    rid, flat = pair.split('=')
    flat_overrides[int(rid)] = int(flat)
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

# --- window rows (same clustering input as the census, plus the fields a
#     merge can backfill)
cur.execute("SELECT id, username, received_at, source_type, event_id, challenge_id, "
            "event_index, stage_index, track_model_id, vehicle_id, time_ms, "
            "player_finished, conditions_id, penalties_ms, flat_stage_index, "
            "splits_json, comp_damage_json "
            "FROM stage_runs WHERE received_at >= NOW() - INTERVAL %s DAY "
            "ORDER BY received_at", (days,))
COLS = ("id username received_at source_type event_id challenge_id event_index "
        "stage_index track_model_id vehicle_id time_ms player_finished "
        "conditions_id penalties_ms flat_stage_index splits_json "
        "comp_damage_json").split()
runs = [dict(zip(COLS, r)) for r in cur.fetchall()]
run_ids = {r['id'] for r in runs}
by_id = {r['id']: r for r in runs}
print(f"window: last {days}d | stage_runs rows: {len(runs)} | mode: "
      + ("APPLY" if APPLY else "DRY RUN"))

# best_times pointers at ANY window row (bt row may predate the window edge)
bt_pointers = defaultdict(list)   # run_id -> [bt ids]
if runs:
    ph = ",".join(str(i) for i in sorted(run_ids))
    cur.execute(f"SELECT id, run_id FROM best_times WHERE run_id IN ({ph})")
    for bid, rid in cur.fetchall():
        bt_pointers[rid].append(bid)

# challenge_id -> event_id map (window rows + whole table, as in the census)
chal2evt = {}
for r in runs:
    if r['challenge_id'] and r['event_id']:
        chal2evt.setdefault(r['challenge_id'], set()).add(r['event_id'])
cur.execute("SELECT DISTINCT challenge_id, event_id FROM stage_runs "
            "WHERE challenge_id IS NOT NULL AND event_id IS NOT NULL")
for c, e in cur.fetchall():
    chal2evt.setdefault(c, set()).add(e)

# --- twin clustering (identical to the census)
by_user_run = defaultdict(list)
for r in runs:
    if r['challenge_id']:
        by_user_run[(r['username'], r['challenge_id'], r['event_index'],
                     r['vehicle_id'])].append(r)
parent = {}
def find(x):
    root = x
    while parent.get(root, root) != root:
        root = parent.get(root, root)
    while parent.get(x, x) != root:
        parent[x], x = root, parent.get(x, x)
    return root
def union(a, b):
    ra, rb = find(a), find(b)
    if ra != rb:
        parent[ra] = rb
for r in runs:
    parent.setdefault(r['id'], r['id'])
for key, group in by_user_run.items():
    for i in range(len(group)):
        for j in range(i + 1, len(group)):
            a, b = group[i], group[j]
            if abs((a['time_ms'] or 0) - (b['time_ms'] or 0)) > 1000:
                continue
            if abs(a['received_at'] - b['received_at']) > timedelta(seconds=120):
                continue
            ta, tb = a['track_model_id'], b['track_model_id']
            if ta is not None and tb is not None and ta != tb:
                continue
            union(a['id'], b['id'])
clusters = {}
for r in runs:
    clusters.setdefault(find(r['id']), []).append(r)
twin_groups = [sorted(v, key=lambda x: x['id']) for v in clusters.values()
               if len(v) >= 2]
twin_groups.sort(key=lambda g: (g[0]['username'], g[0]['received_at']))

def row_desc(r):
    return (f"#{r['id']}: event={r['event_id']} track={r['track_model_id']} "
            f"ms={r['time_ms']} fin={int(r['player_finished'])} "
            f"splits={'y' if r['splits_json'] else 'n'} "
            f"flat={r['flat_stage_index']} src={r['source_type']}")

def completeness(r):
    return (1 if r['player_finished'] else 0,
            1 if r['splits_json'] else 0,
            1 if r['track_model_id'] is not None else 0,
            1 if r['event_id'] else 0,
            1 if r['flat_stage_index'] is not None else 0)

def distinct(values):
    return sorted({v for v in values if v is not None})

n_merged = n_deleted = n_abort = 0
deleted_to_survivor = {}   # deleted run id -> survivor id (for bt step)

for g in twin_groups:
    r0 = g[0]
    print(f"\n=== group [{len(g)} rows] {r0['username']} "
          f"recv={r0['received_at']} chal={r0['challenge_id']} "
          f"eidx={r0['event_index']} vid={r0['vehicle_id']} ===")
    for r in g:
        ptrs = bt_pointers.get(r['id']) or []
        p = f" bt->" + ",".join(f"bt#{b}" for b in ptrs) if ptrs else ""
        print(f"    {row_desc(r)}{p}")
    # --- safety: conflicting event halves or >1 s spread -> abort
    evts = distinct([r['event_id'] for r in g])
    spread = max(r['time_ms'] or 0 for r in g) - min(r['time_ms'] or 0 for r in g)
    if len(evts) > 1:
        print(f"  ABORT: conflicting event_ids {evts} — left untouched")
        n_abort += 1
        continue
    if spread > 1000:
        print(f"  ABORT: time spread {spread} ms > 1000 — left untouched")
        n_abort += 1
        continue
    # --- survivor
    pointed = {rid for rid in (r['id'] for r in g) if bt_pointers.get(rid)}
    if len(pointed) > 1:
        print(f"  ABORT: best_times points at {sorted(pointed)} (multiple) — "
              f"left untouched")
        n_abort += 1
        continue
    if len(pointed) == 1:
        keep = by_id[pointed.pop()]
    else:
        keep = max(g, key=lambda r: (completeness(r),
                                     0 if r['source_type'] == 'unknown' else 1,
                                     -r['id']))
    dead = [r for r in g if r['id'] != keep['id']]
    # --- backfill fields the survivor lacks (consensus only)
    sets, notes = [], []
    if keep['event_id'] is None and len(evts) == 1:
        sets.append(("event_id", evts[0]))
    if keep['flat_stage_index'] is None:
        flats = distinct([r['flat_stage_index'] for r in dead])
        if len(flats) == 1:
            sets.append(("flat_stage_index", flats[0]))
        elif flats:
            notes.append(f"flat conflict {flats}, kept NULL")
    if keep['track_model_id'] is None:
        tracks = distinct([r['track_model_id'] for r in dead])
        if len(tracks) == 1:
            sets.append(("track_model_id", tracks[0]))
    for field in ("splits_json", "conditions_id", "penalties_ms",
                  "comp_damage_json"):
        if keep[field] is None:
            vals = [r[field] for r in dead if r[field] is not None]
            if vals and len(set(vals)) == 1:
                sets.append((field, vals[0]))
    if keep['source_type'] == 'unknown':
        srcs = {r['source_type'] for r in dead if r['source_type'] != 'unknown'}
        if len(srcs) == 1:
            sets.append(("source_type", srcs.pop()))
    repoint = sorted({rid for rid in (r['id'] for r in dead)
                      if bt_pointers.get(rid)})
    print(f"  KEEP #{keep['id']}  DELETE {[r['id'] for r in dead]}"
          + (f"  BACKFILL "
             + ", ".join(f"{f}={v if not isinstance(v, str) or len(str(v)) < 24 else str(v)[:24] + '...'}"
                         for f, v in sets) if sets else "")
          + (f"  RE-POINT {repoint} -> #{keep['id']}" if repoint else "")
          + (f"  NOTE {'; '.join(notes)}" if notes else ""))
    for f, v in sets:      # keep in-memory state in sync for steps 2-3
        keep[f] = v
    if APPLY:
        if sets:
            assigns = ", ".join(f"{f}=%s" for f, _ in sets)
            cur.execute(f"UPDATE stage_runs SET {assigns} WHERE id=%s",
                        [v for _, v in sets] + [keep['id']])
        if repoint:
            ph = ",".join(str(i) for i in repoint)
            cur.execute(f"UPDATE best_times SET run_id=%s WHERE run_id IN ({ph})",
                        (keep['id'],))
        if dead:
            ph = ",".join(str(r['id']) for r in dead)
            cur.execute(f"DELETE FROM stage_runs WHERE id IN ({ph})")
        conn.commit()
    for r in dead:
        deleted_to_survivor[r['id']] = keep['id']
    n_merged += 1
    n_deleted += len(dead)

# --- 1b. layout-verified flat overrides (survivors only)
n_flat = 0
for rid, flat in flat_overrides.items():
    if rid not in by_id:
        print(f"\nFLAT #{rid}: not in window — SKIPPED")
        continue
    if rid in deleted_to_survivor:
        print(f"\nFLAT #{rid}: deleted by its merge (survivor "
              f"#{deleted_to_survivor[rid]}) — SKIPPED")
        continue
    row = by_id[rid]
    if row['flat_stage_index'] == flat:
        continue
    print(f"\nFLAT #{rid} {row['username']} track={row['track_model_id']}: "
          f"flat {row['flat_stage_index']} -> {flat}")
    if APPLY:
        cur.execute("UPDATE stage_runs SET flat_stage_index=%s WHERE id=%s",
                    (flat, rid))
        conn.commit()
    row['flat_stage_index'] = flat
    n_flat += 1

# --- 2. no-event club rows: backfill event_id from the challenge map
noevent = [r for r in runs
           if r['source_type'] == 'club' and r['event_id'] is None
           and r['id'] not in deleted_to_survivor]
n_evt = 0
for r in noevent:
    cands = chal2evt.get(r['challenge_id'], set())
    if len(cands) != 1:
        print(f"\nNO-EVENT #{r['id']} {r['username']} chal={r['challenge_id']}: "
              + (f"AMBIGUOUS {sorted(cands)} — left as-is" if cands
                 else "no candidate — left as-is"))
        continue
    target = next(iter(cands))
    print(f"\nNO-EVENT #{r['id']} {r['username']} chal={r['challenge_id']} "
          f"-> {target}")
    if APPLY:
        cur.execute("UPDATE stage_runs SET event_id=%s WHERE id=%s",
                    (target, r['id']))
        conn.commit()
    n_evt += 1

# --- 3. bt orphans: set run_id on a single unambiguous candidate
cur.execute("SELECT b.id, b.username, b.vehicle_id, b.track, b.stage_time_ms, "
            "b.run_id FROM best_times b LEFT JOIN stage_runs r ON b.run_id=r.id "
            "WHERE b.submitted_at >= NOW() - INTERVAL %s DAY "
            "AND (b.run_id IS NULL OR r.id IS NULL) ORDER BY b.submitted_at",
            (days,))
orphans = cur.fetchall()
by_run_key = defaultdict(list)   # (username, vehicle_id, track_model_id)
for r in runs:
    if r['track_model_id'] is not None and r['vehicle_id'] is not None:
        by_run_key[(r['username'], r['vehicle_id'], r['track_model_id'])].append(r)
n_bt = 0
for bid, user, vid, track, tms, rid in orphans:
    tr = int(track) if str(track).isdigit() else -1
    cands = [r['id'] for r in by_run_key.get((user, vid, tr), [])
             if abs(tms - (r['time_ms'] or 0)) <= 1000]
    if not cands:
        cur.execute("SELECT id FROM stage_runs WHERE username=%s AND "
                    "vehicle_id=%s AND track_model_id=%s AND ABS(time_ms - %s) <= 1000",
                    (user, vid, tr, tms))
        cands = [c[0] for c in cur.fetchall()]
    # a candidate deleted above maps to its survivor
    cands = [deleted_to_survivor.get(c, c) for c in cands]
    uniq = sorted(set(cands))
    if len(uniq) != 1:
        print(f"BT-ORPHAN bt#{bid} {user} track={track} run_id={rid}: "
              + (f"candidates {uniq} — left as-is" if uniq
                 else "no candidate — left as-is"))
        continue
    print(f"BT-ORPHAN bt#{bid} {user} track={track} run_id={rid} -> #{uniq[0]}")
    if APPLY:
        cur.execute("UPDATE best_times SET run_id=%s WHERE id=%s",
                    (uniq[0], bid))
        conn.commit()
    n_bt += 1

print(f"\nSUMMARY ({'APPLIED' if APPLY else 'dry run'}): "
      f"groups merged {n_merged} (rows deleted {n_deleted}), "
      f"groups aborted {n_abort}, flat overrides {n_flat}, "
      f"event_id backfilled {n_evt}, bt run_id set {n_bt}")
EOF
