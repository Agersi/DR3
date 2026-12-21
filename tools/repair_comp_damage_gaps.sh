#!/bin/bash
# Backfill club_stage_states.comp_damage_json for the pre-2026-12-21
# stage-complete 500 (null penalties_ms). That crash rolled back the
# upsert_stage_state(comp_damage=...) call, so the tyre-damage image is missing
# on the board even though the paired /api/game/stage-detail call already
# persisted the identical comp_damage_json into the append-only stage_runs row.
#
# For every recent clean finished stage_run that carries comp_damage_json whose
# (event,user,flat) club_stage_states slot is NULL/empty, copy that run's
# comp_damage_json into the slot — writing ONLY comp_damage_json (tuning/mud
# untouched), exactly like upsert_stage_state. Source = latest clean run with
# damage for the slot. Idempotent: slots already holding damage are skipped.
#
# DRY-RUN by default; pass --apply to commit.
# usage: repair_comp_damage_gaps.sh [days] [--apply]   (default 3)
cd /opt/dr3/web
D="${1:-3}"
M="${2:-}"

/opt/dr3/.venv/bin/python - "$D" "$M" <<'EOF'
import json, re, sys
from datetime import timedelta
days = int(sys.argv[1])
mode = sys.argv[2] if len(sys.argv) > 2 else ''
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
cur = conn.cursor()

# clean club runs in window carrying damage
cur.execute("""SELECT event_id, username, flat_stage_index, id, time_ms, comp_damage_json, received_at
               FROM stage_runs
               WHERE player_finished=1 AND player_end_status=0 AND time_ms>0
                 AND flat_stage_index IS NOT NULL AND comp_damage_json IS NOT NULL
                 AND received_at >= NOW() - INTERVAL %s DAY
               ORDER BY event_id, username, flat_stage_index, id""", (days,))
# source = latest clean run with damage per slot
src = {}
for ev, u, flat, rid, t, cd, at in cur.fetchall():
    key = (ev, u, flat)
    if key not in src or rid > src[key][0]:
        src[key] = (rid, t, cd, at)

# which slots already have damage?
cur.execute('SELECT event_id, username, flat_stage_index FROM club_stage_states WHERE comp_damage_json IS NOT NULL AND comp_damage_json <> ""')
have = set((e, u, f) for e, u, f in cur.fetchall())

plan = []
for (ev, u, flat), (rid, t, cd, at) in src.items():
    if (ev, u, flat) in have:
        continue
    plan.append((ev, u, flat, rid, t, cd, at))
plan.sort()

print(f'window = last {days} days   gaps to fill = {len(plan)}   mode={"APPLY" if APPLY else "DRY-RUN"}')
for ev, u, flat, rid, t, cd, at in plan:
    print(f'   {ev}  {u:<14} flat={flat:>2}  <- run#{rid} t={t} dmg_len={len(cd)} at={at}')

if not plan:
    print('NOTHING TO DO — no comp_damage gaps in window.')
    sys.exit(0)

if not APPLY:
    print('\nDRY RUN — nothing written. Re-run with --apply to commit.')
    sys.exit(0)

for ev, u, flat, rid, t, cd, at in plan:
    cur.execute('SELECT id FROM club_stage_states WHERE event_id=%s AND username=%s AND flat_stage_index=%s', (ev, u, flat))
    row = cur.fetchone()
    if row:
        cur.execute("""UPDATE club_stage_states SET comp_damage_json=%s
                       WHERE id=%s AND (comp_damage_json IS NULL OR comp_damage_json='')""", (cd, row[0]))
    else:
        cur.execute("""INSERT INTO club_stage_states (event_id, username, flat_stage_index, comp_damage_json)
                       VALUES (%s,%s,%s,%s)""", (ev, u, flat, cd))
conn.commit()
print(f'\nAPPLIED: {len(plan)} slots filled.')
EOF
