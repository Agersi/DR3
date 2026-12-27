#!/bin/bash
# Read-only probe (2026-12-27): Filipe reports LO sends the partial splits of a
# wrecked stage in its direct-REST /api/game/stage-complete POST (stored by DR3
# in club_results stage entries, never copied into stage_runs). Cross-reference
# every club DNF row in stage_runs against the matching club_results entry:
#   1. the DNF rows that DO carry splits_json (the 3 anomalies) — full dump;
#   2. every DNF row with a flat_stage_index: does the club_results entry at
#      that position carry a 'splits' list, and how many segments?
#   3. aggregate counts for the backfill decision.
# Usage:  python tools/vps.py --run-script tools/inspect_dnf_wreck_splits_crossref.sh [LIMIT]
cd /opt/dr3/web || exit 1

LIMIT="${1:-200}"

/opt/dr3/.venv/bin/python - "$LIMIT" <<'PYEOF'
import json, re, sys

limit = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 200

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

print('== 1. club DNF rows that DO carry splits_json (full dump) ==')
cur.execute("""SELECT event_id, username, flat_stage_index, event_index, stage_index,
                      player_end_status, time_ms, distance_m, splits_json, received_at
               FROM stage_runs
               WHERE source_type='club' AND player_finished=0 AND splits_json IS NOT NULL
               ORDER BY received_at DESC""")
rows = cur.fetchall()
for r in rows:
    print('  ', r)
print(f'  ({len(rows)} rows)')

print(f'\n== 2. cross-reference: club DNF rows vs club_results entries (limit {limit}) ==')
cur.execute("""SELECT sr.event_id, sr.username, sr.flat_stage_index, sr.time_ms,
                      sr.player_end_status, sr.splits_json IS NOT NULL, sr.received_at,
                      cr.stages_json
               FROM stage_runs sr
               LEFT JOIN club_results cr
                 ON cr.event_id = sr.event_id AND cr.username = sr.username
               WHERE sr.source_type='club' AND sr.player_finished=0
                 AND sr.event_id IS NOT NULL AND sr.flat_stage_index IS NOT NULL
               ORDER BY sr.received_at DESC LIMIT %s""", (limit,))
rows = cur.fetchall()
n_total = n_with_cr = n_entry_splits = 0
for eid, uname, flat, t_ms, endst, row_has, ts, stages_json in rows:
    n_total += 1
    if not stages_json:
        continue
    n_with_cr += 1
    try:
        stages = json.loads(stages_json)
    except ValueError:
        print(f'  {ts} evt={eid} {uname} flat={flat}: BAD stages_json')
        continue
    entry = stages[flat] if isinstance(stages, list) and flat < len(stages) else None
    if not isinstance(entry, dict):
        print(f'  {ts} evt={eid} {uname} flat={flat}: NO ENTRY (len={len(stages) if isinstance(stages, list) else "?"})')
        continue
    sp = entry.get('splits')
    tag = 'ROW-ALSO-HAS' if row_has else 'row-none'
    if isinstance(sp, list) and sp:
        n_entry_splits += 1
        etime = entry.get('time_ms')
        print(f'  {ts} evt={eid} {uname} flat={flat} endst={endst} sr_t={t_ms}ms '
              f'entry_segs={len(sp)} entry_t={etime}ms percent={entry.get("percent_of_stage_completed")} [{tag}]')
    # rows without entry splits are the quiet majority — skip printing them

print(f'\n== 3. aggregate ==')
print(f'  DNF stage_runs rows (club, with event+flat): {n_total}')
print(f'  with a club_results row:                    {n_with_cr}')
print(f'  whose entry carries splits:                 {n_entry_splits}')

conn.close()
PYEOF
