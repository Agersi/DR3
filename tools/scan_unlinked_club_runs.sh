#!/bin/bash
# Census of unlinked / unmerged run data: walk every stage_runs row in the
# window, cross-reference best_times, and categorize what can be repaired:
#   TWIN GROUPS - multiple stage_runs rows for one run (unmerged halves):
#                 the stage-complete event half (event_id set, no track/
#                 splits) + the snapshot half (track/splits, event_id NULL).
#                 Left by the stale-snapshot collapse bug (fixed in code
#                 2026-12-30, 212e417) - everything before that deploy is
#                 suspect. Groups are clustered via transitive closure.
#   NO-EVENT    - row without event_id and no twin (any source_type):
#                 candidate event_id from sibling rows (any user) sharing the
#                 challenge_id PLUS the deterministic club-challenge reverse
#                 map (base = 200000 + md5(event_id) % 90000, leg i = base + i).
#   NO-TRACK    - event-linked row with track_model_id NULL (DNF close-out
#                 snapshots drop the track): resolvable from the event's
#                 legs_json layout at the row's flat position.
#   BT-ORPHAN   - best_times row whose run_id is NULL or dangles, with a
#                 candidate stage_runs row (username + car + track + <=1 s).
# Read-only. Full output also written to /tmp/scan_unlinked_<DAYS>d.txt.
# Usage: scan_unlinked_club_runs.sh [DAYS]
cd /opt/dr3/web
DAYS="${1:-7}"
OUT="/tmp/scan_unlinked_${DAYS}d.txt"
/opt/dr3/.venv/bin/python - "$DAYS" <<'EOF' 2>&1 | tee "$OUT"
import hashlib, json, re, sys
from datetime import timedelta
from collections import defaultdict
days = int(sys.argv[1])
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

cur.execute("SELECT id, username, received_at, source_type, event_id, challenge_id, "
            "event_index, stage_index, track_model_id, location_id, vehicle_id, "
            "time_ms, player_finished, tyre_compound, conditions_id, "
            "flat_stage_index, LENGTH(splits_json) AS splits_len, "
            "camera_position, input_method "
             "FROM stage_runs WHERE received_at >= NOW() - INTERVAL %s DAY "
            "ORDER BY received_at", (days,))
COLS = ("id username received_at source_type event_id challenge_id event_index "
        "stage_index track_model_id location_id vehicle_id time_ms "
        "player_finished tyre_compound conditions_id flat_stage_index "
        "splits_len camera_position input_method").split()
runs = [dict(zip(COLS, r)) for r in cur.fetchall()]
run_ids = {r['id'] for r in runs}
print(f"window: last {days}d | stage_runs rows: {len(runs)}")

# challenge_id -> event_id map from any row that carries both (any user),
# window rows + whole table (challenges may predate the window)
chal2evt = {}
for r in runs:
    if r['challenge_id'] and r['event_id']:
        chal2evt.setdefault(r['challenge_id'], set()).add(r['event_id'])
cur.execute("SELECT DISTINCT challenge_id, event_id FROM stage_runs "
            "WHERE challenge_id IS NOT NULL AND event_id IS NOT NULL")
for c, e in cur.fetchall():
    chal2evt.setdefault(c, set()).add(e)

# --- deterministic club-challenge reverse map (mirrors
#     dispatcher._stable_int_id / app.game_api._club_event_from_challenge)
#     + each event's flat track layout (legs_json, top-level stages fallback).
def _stable_int_id(string_id, base):
    h = int.from_bytes(hashlib.md5(string_id.encode()).digest()[:4], 'little')
    return base + (h % 90000)

event_layout = {}   # eid -> (flat [track_model per position, None gaps], per-leg counts)
cur.execute("SELECT id, legs_json, stages_json FROM events")
for eid, legs_j, stages_j in cur.fetchall():
    try:
        legs = json.loads(legs_j or '[]')
    except ValueError:
        legs = []
    if not legs:
        try:
            legs = [{'stages': json.loads(stages_j or '[]')}]
        except ValueError:
            legs = []
    flat, counts = [], []
    for leg in legs:
        st = leg.get('stages') or []
        counts.append(len(st))
        for s in st:
            tid = s.get('track_id')
            flat.append(int(tid) if tid is not None else None)
    if flat:
        event_layout[eid] = (flat, counts)

chal2evt_det = {}
for eid in event_layout:
    base = _stable_int_id(eid, 200000)
    n = max(len(event_layout[eid][1]), 1)
    for cid in {base} | set(range(base, base + n)):
        chal2evt_det.setdefault(cid, set()).add(eid)
for c in [c for c, s in chal2evt_det.items() if len(s) > 1]:
    del chal2evt_det[c]

sys.path.insert(0, '/opt/dr3')
from dr2server.game_data import Track
TRACK_LOC = {}
for t in Track:
    try:
        TRACK_LOC[t.value] = int(t.location.value)
    except (KeyError, AttributeError):
        pass

def layout_pos(counts, ei, si):
    """Validated flat position for (event_index, stage_index), or None."""
    if si is None or si < 0:
        return None
    total = sum(counts)
    if ei is None or ei <= 0:
        return si if si < total else None
    if ei >= len(counts) or si >= counts[ei]:
        return None
    return sum(counts[:ei]) + si

def layout_track(flat, pos):
    if pos is None or pos < 0 or pos >= len(flat):
        return None, None
    model = flat[pos]
    if model is None:
        return None, None
    return model, TRACK_LOC.get(model)

def det_candidates(chal):
    c = set(chal2evt.get(chal, set())) | (chal2evt_det.get(chal) or set())
    return c

# index runs for twin clustering + best-matching lookups
by_user_run = defaultdict(list)   # (username, challenge_id, event_index, vehicle_id)
by_run_key = defaultdict(list)    # (username, vehicle_id, track_model_id)
for r in runs:
    if r['challenge_id']:
        by_user_run[(r['username'], r['challenge_id'], r['event_index'],
                     r['vehicle_id'])].append(r)
    if r['track_model_id'] and r['vehicle_id']:
        by_run_key[(r['username'], r['vehicle_id'], r['track_model_id'])].append(r)

def track_of(run):
    return str(run['track_model_id']) if run['track_model_id'] is not None else None

# --- best_times: rows updated in the window + pointer map for twin rows
cur.execute("SELECT id, username, vehicle_id, track, conditions, category, "
            "stage_time_ms, tyre_compound, physics, LENGTH(ghost_data_b64) AS ghost_len, "
            "LENGTH(splits_json) AS splits_len, run_id, submitted_at "
            "FROM best_times WHERE submitted_at >= NOW() - INTERVAL %s DAY "
            "ORDER BY submitted_at", (days,))
BTS = ("id username vehicle_id track conditions category stage_time_ms "
       "tyre_compound physics ghost_len splits_len run_id submitted_at").split()
bts = [dict(zip(BTS, r)) for r in cur.fetchall()]
print(f"best_times rows (updated in window): {len(bts)}")
bt_by_run = defaultdict(list)     # run_id -> [bt rows]
for b in bts:
    if b['run_id']:
        bt_by_run[b['run_id']].append(b)

# --- twin clustering (union-find within each (user,chal,eidx,vid) bucket)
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
twin_groups = {k: sorted(v, key=lambda x: x['id']) for k, v in clusters.items() if len(v) >= 2}
twin_ids = {r['id'] for v in twin_groups.values() for r in v}

# --- no-event rows, any source_type (not part of a twin group):
#     candidates = observed siblings + deterministic club-challenge map
no_event = []
for r in runs:
    if not r['event_id'] and r['challenge_id'] and r['id'] not in twin_ids:
        no_event.append((r, det_candidates(r['challenge_id'])))
no_event.sort(key=lambda p: p[0]['received_at'])

# --- event-linked rows with a NULL track model (DNF close-out shape):
#     resolvable from the event's layout at the row's flat position
no_track = []
for r in runs:
    if r['event_id'] and r['track_model_id'] is None and r['id'] not in twin_ids:
        layout = event_layout.get(r['event_id'])
        pos = r['flat_stage_index']
        if pos is None and layout:
            pos = layout_pos(layout[1], r['event_index'], r['stage_index'])
        if layout:
            model, loc = layout_track(layout[0], pos)
        else:
            model, loc = None, None
        no_track.append((r, pos, model, loc))
no_track.sort(key=lambda p: p[0]['received_at'])

# --- best_times rows with a NULL / dangling run pointer (LEFT JOIN)
cur.execute("SELECT b.id, b.username, b.vehicle_id, b.track, b.conditions, "
            "b.category, b.stage_time_ms, b.tyre_compound, b.physics, "
            "LENGTH(b.ghost_data_b64) AS ghost_len, "
            "LENGTH(b.splits_json) AS splits_len, b.run_id, b.submitted_at "
            "FROM best_times b LEFT JOIN stage_runs r ON b.run_id = r.id "
            "WHERE b.submitted_at >= NOW() - INTERVAL %s DAY "
            "AND (b.run_id IS NULL OR r.id IS NULL) ORDER BY b.submitted_at",
            (days,))
bt_orphans = [dict(zip(BTS, b)) for b in cur.fetchall()]

def row_desc(r):
    return (f"#{r['id']}: event={r['event_id']} track={r['track_model_id']} "
            f"ms={r['time_ms']} fin={r['player_finished']} "
            f"splits={'y' if r['splits_len'] else 'n'} flat={r['flat_stage_index']} "
            f"src={r['source_type']}")

n_linkable = sum(1 for _, c in no_event if len(c) == 1)
n_resolv = sum(1 for _, _, m, _ in no_track if m is not None)
print("\nSUMMARY")
print(f"  twin groups: {len(twin_groups)} (rows involved: {len(twin_ids)})")
print(f"  no-event rows (any source): {len(no_event)} (linkable: {n_linkable}, "
      f"ambiguous: {sum(1 for _, c in no_event if len(c) > 1)}, no-candidate: "
      f"{sum(1 for _, c in no_event if not c)})")
print(f"  no-track event rows (DNF shape): {len(no_track)} (resolvable: {n_resolv})")
print(f"  bt orphans (run_id NULL/dangling): {len(bt_orphans)}")

print(f"\n=== TWIN GROUPS: {len(twin_groups)} ===")
for root, rows in sorted(twin_groups.items(), key=lambda p: (p[1][0]['username'], p[1][0]['received_at'])):
    r0 = rows[0]
    print(f"  [{len(rows)} rows] {r0['username']} recv={r0['received_at']} "
          f"chal={r0['challenge_id']} eidx={r0['event_index']} vid={r0['vehicle_id']}")
    for r in rows:
        ptrs = bt_by_run.get(r['id']) or []
        p = f" bt->" + ",".join(f"bt#{x['id']}" for x in ptrs) if ptrs else ""
        print(f"    {row_desc(r)}{p}")

print(f"\n=== NO-EVENT (row, any source, no event_id, no twin): {len(no_event)} ===")
for r, cands in no_event:
    c = ','.join(sorted(cands)) if len(cands) == 1 else \
        (f'AMBIGUOUS({len(cands)})' if cands else 'none')
    print(f"  {r['username']} recv={r['received_at']} #{r['id']} chal="
          f"{r['challenge_id']} eidx={r['event_index']} vid={r['vehicle_id']} "
          f"track={r['track_model_id']} ms={r['time_ms']} src={r['source_type']} "
          f"-> {c}")

print(f"\n=== NO-TRACK (event row, track_model_id NULL): {len(no_track)} ===")
for r, pos, model, loc in no_track:
    st = (f"track={model} loc={loc}" if model is not None
          else f"unresolvable (flat={pos}, layout="
               f"{len(event_layout.get(r['event_id'], (None,))[0] or [])})")
    print(f"  {r['username']} recv={r['received_at']} #{r['id']} evt="
          f"{r['event_id']} flat={r['flat_stage_index']} "
          f"eidx={r['event_index']} stidx={r['stage_index']} ms={r['time_ms']} "
          f"-> {st}")

print(f"\n=== BT-ORPHAN (best_times run_id NULL / dangling): {len(bt_orphans)} ===")
for b in bt_orphans:
    tr = int(b['track']) if b['track'].isdigit() else -1
    cands = [r for r in by_run_key.get((b['username'], b['vehicle_id'], tr), [])
             if abs(b['stage_time_ms'] - (r['time_ms'] or 0)) <= 1000]
    if not cands:
        # run row may predate the window - search the full table
        cur.execute("SELECT id, time_ms, player_finished, LENGTH(splits_json), "
                    "event_id, received_at FROM stage_runs WHERE username=%s AND "
                    "vehicle_id=%s AND track_model_id=%s AND ABS(time_ms - %s) <= 1000",
                    (b['username'], b['vehicle_id'], tr, b['stage_time_ms']))
        cands = [{'id': c[0], 'time_ms': c[1], 'player_finished': c[2],
                  'splits_len': c[3], 'event_id': c[4], 'received_at': c[5]}
                 for c in cur.fetchall()]
    clist = ", ".join(
        f"#{r['id']}(ms={r['time_ms']} fin={r['player_finished']} "
        f"splits={'y' if r.get('splits_len') else 'n'} event={r.get('event_id')})"
        for r in cands) or 'none'
    print(f"  {b['username']} bt#{b['id']} track={b['track']} vid={b['vehicle_id']} "
          f"ms={b['stage_time_ms']} comp={b['tyre_compound']} phy={b['physics']} "
          f"run_id={b['run_id']} sub={b['submitted_at']} -> {clist}")
print("\n(census done)")
EOF
echo "full output: $OUT ($(wc -l < "$OUT") lines)"
