#!/bin/bash
# Backfill flat_stage_index on club stage_runs rows that carry an event_id but
# no flat position (full-table census, not a window — the shape spans the whole
# table). The board's per-run join (app/results_view.event_board) keys run rows
# on (event_id, username, flat_stage_index), so a NULL-flat row is invisible:
# its splits / tyres / input / camera columns never show on the results page.
#
# Resolution rule (evidence: tools/probe_flat_null_evidence.sh, Dec 30 2026 —
# every one of the 46 affected rows is a DNF close-out / fallback row whose
# (event_index, stage_index) is a stale close-out index, while the snapshot's
# track_model_id is the stage actually being driven, corroborated 46/46 by the
# driver's club_results DNF/partial entry at exactly that layout position):
#   1. UNIQUE-TRACK - the row's track_model_id occurs exactly once in the
#      event's legs_json layout -> that flat.
#      - a res entry at the flat matching the row's time within 2 s
#        (t + penalties + repair) -> res-confirmed (finished or partial DNF);
#      - a res match at a DIFFERENT flat instead -> RES-CONFLICT, skip;
#      - otherwise (cap-DNF 900000/1800000 close-out, no time to match) ->
#        apply with a note.
#   2. FALLBACK (track NULL or not unique in layout): (event_index,
#      stage_index) through the layout, exactly like app.game_api.
#      _stage_position (leg 0 accepts a global index); out of bounds -> skip.
# When a row's ei/si were the stale close-out index (unique-track resolution
# with ei 0/NULL), stage_index is normalized to the flat (event_index 0) so
# the row stays self-consistent with _stage_position. A NULL location_id is
# backfilled from dr2server.game_data.Track; existing tracks are never
# overwritten.
#
# Default is DRY RUN (prints the plan, changes nothing). Pass APPLY as the
# first argument to commit (one transaction per row). Idempotent: a second
# run finds nothing to do.
# Usage: repair_null_flat_club_runs.sh [APPLY]
cd /opt/dr3/web
APPLY="${1:-dry}"
/opt/dr3/.venv/bin/python - "$APPLY" <<'EOF'
import json, re, sys
APPLY = sys.argv[1] == 'APPLY'
env = {}
for line in open('.env'):
    line = line.strip()
    if '=' in line and not line.startswith('#'):
        k, v = line.split('=', 1)
        env[k] = v
m = re.match(r'mysql\+pymysql://([^:]+):([^@]+)@([^:/]+):?(\d+)*/(\S+)',
             env['DATABASE_URL'])
import pymysql
conn = pymysql.connect(host=m.group(3), port=int(m.group(4) or 3306),
                       user=m.group(1), password=m.group(2),
                       database=m.group(5).split('?')[0])
cur = conn.cursor()

# --- championship layouts: eid -> (flat [track_model per position], per-leg
#     counts), parsed exactly like repair_unlinked_club_runs.sh
event_layout = {}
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

# track model -> location id (dr2server.game_data.Track, the app's own table)
sys.path.insert(0, '/opt/dr3')
from dr2server.game_data import Track
TRACK_LOC = {}
for t in Track:
    try:
        loc = t.location
    except (KeyError, AttributeError):
        continue
    TRACK_LOC[t.value] = int(loc.value)

def layout_pos(counts, ei, si):
    """Validated flat position for (event_index, stage_index), or None —
    mirrors app.game_api._stage_position (leg 0 accepts a global index)."""
    if si is None or si < 0:
        return None
    total = sum(counts)
    if ei is None or ei <= 0:
        return si if si < total else None
    if ei >= len(counts) or si >= counts[ei]:
        return None
    return sum(counts[:ei]) + si

# --- actionable rows: club rows with a NULL flat (entire table)
cur.execute("SELECT id, username, event_id, event_index, stage_index, "
            "track_model_id, location_id, time_ms, player_finished, "
            "player_end_status, received_at FROM stage_runs "
            "WHERE flat_stage_index IS NULL AND event_id IS NOT NULL "
            "ORDER BY received_at")
rows = cur.fetchall()
print(f"NULL-flat club rows: {len(rows)} | mode: "
      + ("APPLY" if APPLY else "DRY RUN"))

res_cache = {}
def res_stages(eid, user):
    key = (eid, user)
    if key not in res_cache:
        cur.execute("SELECT stages_json FROM club_results "
                    "WHERE event_id=%s AND username=%s", (eid, user))
        r = cur.fetchone()
        try:
            res_cache[key] = json.loads(r[0] or '[]') if r else []
        except (ValueError, IndexError):
            res_cache[key] = []
    return res_cache[key]

def entry_score(se):
    """Penalised total a run row stores for this entry, or None."""
    if not isinstance(se, dict):
        return None
    t = int(se.get('time_ms', 0) or 0)
    if t <= 0:
        return None
    return t + int(se.get('penalties_ms', 0) or 0) + \
        int(se.get('repair_penalty_ms', 0) or 0)

n_flat = n_skip = n_conf = 0
for (rid, user, eid, ei, si, trk, loc, ms, fin, pes, recv) in rows:
    layout = event_layout.get(eid)
    tag = (f"#{rid} {user} evt={eid} ei={ei} si={si} trk={trk} ms={ms} "
           f"fin={int(fin)} pes={pes}")
    if not layout:
        print(f"\n{tag} recv={recv}\n  NO LAYOUT for the event — left as-is")
        n_skip += 1
        continue
    flat_tracks, counts = layout

    # --- 1. unique-track resolution (the evidence-backed primary rule)
    pos, how = None, None
    if trk is not None:
        trk_flats = [i for i, t in enumerate(flat_tracks) if t == trk]
        if len(trk_flats) == 1:
            pos, how = trk_flats[0], "unique-track"
    # --- 2. fallback: (ei, si) through the layout
    if pos is None:
        pos = layout_pos(counts, ei, si)
        if pos is not None:
            how = "ei/si fallback"

    seg = res_stages(eid, user)
    mine = entry_score(seg[pos]) if pos is not None and pos < len(seg) else None
    if pos is None:
        print(f"\n{tag} recv={recv}\n  UNRESOLVED (track not unique in "
              "layout, (ei,si) outside it) — left as-is")
        n_skip += 1
        continue

    # --- res cross-check at the resolved flat, and elsewhere
    confirmed, conflict = False, None
    if mine is not None and abs((ms or 0) - mine) <= 2000:
        confirmed = True
    else:
        for j, se in enumerate(seg):
            if j == pos:
                continue
            sc = entry_score(se)
            if sc is None:
                continue
            if abs((ms or 0) - sc) <= 2000 and (
                    mine is None or abs((ms or 0) - sc) < abs((ms or 0) - mine)):
                conflict = j
                break
    if conflict is not None:
        print(f"\n{tag} recv={recv}\n  RES-CONFLICT: time matches slot "
              f"{conflict} better than resolved slot {pos} — left as-is")
        n_conf += 1
        continue

    # --- plan the UPDATE
    sets = [('flat_stage_index', pos)]
    stale_si = how == "unique-track" and (ei is None or ei == 0)
    if stale_si and si != pos:
        sets += [('event_index', 0), ('stage_index', pos)]
    if trk is None:
        layout_trk = flat_tracks[pos] if pos < len(flat_tracks) else None
        if layout_trk is not None:
            sets.append(('track_model_id', layout_trk))
    if loc is None and trk is not None and trk in TRACK_LOC:
        sets.append(('location_id', TRACK_LOC[trk]))

    note = ("res-confirmed" if confirmed else "no res time match (cap-DNF "
            "close-out or superseded attempt — track is authoritative)")
    print(f"\n{tag} recv={recv}\n  -> flat={pos} via {how}"
          + (f"  BACKFILL " + ", ".join(f"{f}={v}" for f, v in sets[1:])
             if len(sets) > 1 else "") + f"\n  {note}")
    if APPLY:
        assigns = ", ".join(f"{f}=%s" for f, _ in sets)
        cur.execute(f"UPDATE stage_runs SET {assigns} WHERE id=%s",
                    [v for _, v in sets] + [rid])
        conn.commit()
    n_flat += 1

print(f"\nSUMMARY ({'APPLIED' if APPLY else 'dry run'}): "
      f"flat backfilled {n_flat}, res-conflicts {n_conf}, skipped {n_skip}")
EOF
