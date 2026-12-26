#!/bin/bash
# Data repair (2026-12-26): LO 0.7.43's direct-REST DNF fallback POST keyed on
# the EgoNet StageComplete close-out index (= the leg's LAST stage on terminal
# damage) instead of the wrecked stage, so partial data (time_ms / percent_of_
# stage_completed / splits) landed in club_results on the wrong slot — either
# overwriting a DNF limit-time fill-in or polluting the resume / a future stage.
# DR3 stores exactly where it is told (pure pass-through of event_index +
# stage_index), so the rows are repaired here, not by code.
#
# Per affected slot:
#   'fillin' — slot sits INSIDE the DNF marker block (wrecked..resume-1):
#              restore the limit-time fill-in (limit from stage_limits for the
#              slot's track_id, race_status taken from the wrecked-stage
#              marker), drop splits/percent/submitted_at.
#   'clear'  — slot sits at/past the resume stage (never driven): reset to the
#              standard empty placeholder.
# total_time_ms is recomputed with the app's exact formula, and the phantom
# attempt burn from the mis-keyed POST is rolled back (markers never burn
# attempts; only the else-branch percent POST did).
#
# DonDiEGO66 / evt-9bccdd8e pos 41 is deliberately EXCLUDED: his wreck was on
# the leg-final stage, so the close-out index WAS the wrecked stage — that row
# is a correct DNF record and stays as-is.
#
# Guards: a slot is only touched if it still carries percent_of_stage_
# completed (a later genuine run overwrites it naturally -> skip). Rows are
# SELECT ... FOR UPDATE'd so a concurrent submission can't interleave.
# Idempotent: re-running after the repair skips every row.
#
# Usage:  python tools/vps.py --run-script tools/repair_dnf_fallback_rows.sh          # dry run
#         python tools/vps.py --run-script tools/repair_dnf_fallback_rows.sh --apply  # commit
cd /opt/dr3/web || exit 1
/opt/dr3/.venv/bin/python - "${@:-dry}" <<'PYEOF'
import json, re, sys

mode = sys.argv[1] if len(sys.argv) > 1 else 'dry'
assert mode in ('dry', '--apply'), f'unexpected argv: {sys.argv[1:]}'
APPLY = mode == '--apply'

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

sys.path.insert(0, '/opt/dr3')
from dr2server.stage_limits import stage_limit_ms

# (event_id, username, global_pos, action) — derived from the 2026-12-26 audit
# of every club_results row carrying percent_of_stage_completed (see
# tools/inspect_dnf_percent.sh + docs/notes/dnf_fallback_index_bug_report.md).
PLAN = [
    ('evt-9bccdd8e', 'Agersi',     41, 'fillin'),  # Flight School Poland L5: wrecked L4, no service after -> block 40..41
    ('evt-a4b40dda', 'Agersi',     14, 'clear'),   # No Deg Scotland L4 = resume stage (only service); block 10..13 intact
    ('evt-9bccdd8e', 'GS540',      41, 'clear'),   # Flight School Poland L5: wrecked L2, resume L3 -> 41 is a future stage
    ('evt-a4b40dda', 'DomingoTis', 14, 'clear'),   # No Deg Scotland: same layout as Agersi above
    ('evt-a564cae5', 'Dobri',      15, 'clear'),   # DR2 by Agersi Monte Carlo L3: wrecked L0, resume L2 (pos 14) -> 15 future
    ('evt-02f8519f', 'DomingoTis', 7,  'clear'),   # Terminal Velocity Wales L3 = resume stage; wrecked L1, block 5..6 intact
    ('evt-a564cae5', 'bears40',    15, 'clear'),   # DR2 by Agersi Monte Carlo: same as Dobri
    ('evt-a4b40dda', 'PhilTact',   14, 'clear'),   # No Deg Scotland: same layout as Agersi above
    ('evt-2078c0c9', 'Filipe411',  2,  'fillin'),  # Test Club Pikes Peak L2: wrecked L0, no service after -> block 0..2
    ('evt-de666875', 'DomingoTis', 19, 'clear'),   # Cross Karting Germany leg L3 = resume stage; wrecked L0, block 16..18 intact
    ('evt-13bf5f83', 'DomingoTis', 2,  'fillin'),  # Full Deg Pikes Peak (Gravel) L2: wrecked L0, no service after -> block 0..2
    ('evt-9bccdd8e', 'DomingoTis', 41, 'clear'),   # Flight School Poland L5: same as GS540 above
]
# Intentionally untouched (correct DNF record — wreck on the leg-final stage):
SKIP_NOTE = [('evt-9bccdd8e', 'DonDiEGO66', 41)]

def legs_of(eid):
    cur.execute("SELECT legs_json FROM events WHERE id=%s", (eid,))
    row = cur.fetchone()
    if not row:
        raise RuntimeError(f'event {eid} not found')
    return json.loads(row[0] or '[]')

def slot_limit(legs, pos):
    """stage_limit_ms for the stage at global position ``pos``."""
    g = 0
    for leg in legs:
        stages = leg.get('stages') or []
        if g <= pos < g + len(stages):
            st = stages[pos - g] or {}
            tid = int(st.get('track_id') or 0)
            laps = leg.get('rx_laps')
            return stage_limit_ms(tid, laps=laps), st.get('service_area'), len(stages)
        g += len(stages)
    raise RuntimeError(f'pos {pos} outside legs')

def recompute_total(stages):
    # Exact formula from game_api.py (stage-complete handler).
    return sum((s.get('time_ms') or 0) + (s.get('penalties_ms') or 0)
               for s in stages if (s.get('time_ms') or 0) > 0)

print(f'== repair_dnf_fallback_rows ({mode}) ==\n')
changed, skipped = [], []
try:
    conn.begin()
    for eid, uname, pos, action in PLAN:
        cur.execute("SELECT id, stages_json, attempts_used, total_time_ms FROM club_results "
                    "WHERE event_id=%s AND username=%s FOR UPDATE", (eid, uname))
        row = cur.fetchone()
        if not row:
            print(f'!! {eid} {uname}: NO ROW — aborting all (state mismatch)')
            conn.rollback()
            sys.exit(1)
        rid, sj, att, tot = row
        stages = json.loads(sj or '[]')
        slot = stages[pos] if pos < len(stages) else None
        if not isinstance(slot, dict) or slot.get('percent_of_stage_completed') is None:
            print(f'-- {eid} {uname} pos={pos}: SKIP (no percent left — naturally overwritten)')
            skipped.append((eid, uname, pos))
            continue
        legs = legs_of(eid)
        limit_ms, _svc, n_leg = slot_limit(legs, pos)
        new_att = max(0, (att or 0) - 1)
        if action == 'fillin':
            # race_status of the wrecked-stage marker: first entry at/pos-1..leg start
            # with rs != 0 AND a submitted_at stamp (the plan's first target).
            block_rs = 5
            g = 0
            for leg in legs:
                n = len(leg.get('stages') or [])
                if g <= pos < g + n:
                    for j in range(pos - g, -1, -1):
                        e = stages[g + j]
                        if isinstance(e, dict) and (e.get('race_status') or 0) \
                                and e.get('submitted_at'):
                            block_rs = int(e['race_status'])
                            break
                    break
                g += n
            new_slot = {k: v for k, v in slot.items()
                        if k not in ('splits', 'percent_of_stage_completed')}
            new_slot['time_ms'] = limit_ms
            new_slot['race_status'] = block_rs
            new_slot['submitted_at'] = None
            new_slot['penalties_ms'] = new_slot.get('penalties_ms') or 0
            stages[pos] = new_slot
        else:
            stages[pos] = {'time_ms': 0, 'penalties_ms': 0, 'submitted_at': None}
        new_tot = recompute_total(stages)
        print(f'>> {eid} {uname} pos={pos} [{action}]')
        print(f'   before: time_ms={slot.get("time_ms")} percent={slot.get("percent_of_stage_completed")}'
              f' rs={slot.get("race_status", 0)} total={tot} attempts={att or 0}')
        if action == 'fillin':
            print(f'   after : time_ms={limit_ms} (stage limit) rs={block_rs} total={new_tot} attempts={new_att}')
        else:
            print(f'   after : <empty placeholder> total={new_tot} attempts={new_att}')
        if APPLY:
            cur.execute("UPDATE club_results SET stages_json=%s, total_time_ms=%s, attempts_used=%s "
                        "WHERE id=%s", (json.dumps(stages), new_tot, new_att, rid))
        changed.append((eid, uname, pos))
    for eid, uname, pos in SKIP_NOTE:
        print(f'== {eid} {uname} pos={pos}: left as-is (wreck on leg-final stage — correct record)')
    if APPLY:
        conn.commit()
        print(f'\nAPPLIED: {len(changed)} rows repaired, {len(skipped)} skipped')
    else:
        conn.rollback()
        print(f'\nDRY RUN (nothing written): {len(changed)} rows would be repaired, '
              f'{len(skipped)} skipped — re-run with --apply to commit')
except SystemExit:
    raise
except Exception as exc:
    conn.rollback()
    print(f'!! aborted, rolled back: {exc!r}')
    sys.exit(1)
finally:
    conn.close()
PYEOF
