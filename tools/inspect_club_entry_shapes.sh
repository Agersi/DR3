#!/bin/bash
# Read-only probe (2026-12-27): shape census of club_results stage entries +
# where stage_runs gets its splits. Answers three questions for the DNF
# partial-splits discussion:
#   1. How many club_results entries are DNF-shaped (race_status != 0 or
#      percent_of_stage_completed present), with/without splits? Sample of
#      full DNF-shaped entries (the fallback POSTs' stored shape).
#   2. Do CLEAN-finish club stage_runs rows carry splits_json at all (i.e. is
#      the /lo/ merge path or a retro patch feeding them)?
#   3. Optional case dump: argv EVENT_ID USERNAME -> every stage_runs row of
#      that user in the event + the full matching club_results entries.
# Usage:  python tools/vps.py --run-script tools/inspect_club_entry_shapes.sh [EVENT_ID] [USERNAME]
cd /opt/dr3/web || exit 1

/opt/dr3/.venv/bin/python - "${1:-}" "${2:-}" <<'PYEOF'
import json, re, sys

eid_arg = sys.argv[1] if len(sys.argv) > 1 else ''
uname_arg = sys.argv[2] if len(sys.argv) > 2 else ''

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

dnf_no_split = []
dnf_with_split = 0
clean_with_split = 0
total = 0
cur.execute("SELECT event_id, username, stages_json FROM club_results")
for eid, uname, sj in cur.fetchall():
    if not sj:
        continue
    try:
        stages = json.loads(sj)
    except ValueError:
        continue
    for i, s in enumerate(stages):
        if not isinstance(s, dict) or not s.get('time_ms'):
            continue
        total += 1
        rs = s.get('race_status', 0) or 0
        pct = s.get('percent_of_stage_completed')
        sp = s.get('splits')
        has_sp = isinstance(sp, list) and bool(sp)
        if rs != 0 or pct is not None:
            if has_sp:
                dnf_with_split += 1
            else:
                dnf_no_split.append((eid, uname, i, dict(s)))
        elif has_sp:
            clean_with_split += 1

print('== 1. club_results entry shape census ==')
print(f'  entries with time_ms: {total}')
print(f'  DNF-shaped (rs!=0 or percent): {dnf_with_split + len(dnf_no_split)} '
      f'(with splits: {dnf_with_split}, without: {len(dnf_no_split)})')
print(f'  clean-shaped with splits: {clean_with_split}')

print('\n== sample DNF-shaped entries (full JSON, up to 12) ==')
for eid, uname, i, s in dnf_no_split[:12]:
    print(f'  evt={eid} {uname} pos={i}: {json.dumps(s, sort_keys=True)}')

print('\n== 2. clean-finish club stage_runs rows: splits census ==')
cur.execute("""SELECT COUNT(*), SUM(splits_json IS NOT NULL) FROM stage_runs
               WHERE source_type='club' AND player_finished=1""")
tot, with_s = cur.fetchone()
print(f'  {with_s}/{tot} carry splits_json')
cur.execute("""SELECT username, flat_stage_index, time_ms, splits_json, received_at
               FROM stage_runs
               WHERE source_type='club' AND player_finished=1 AND splits_json IS NOT NULL
               ORDER BY received_at DESC LIMIT 10""")
for r in cur.fetchall():
    print('   ', r)

if eid_arg and uname_arg:
    print(f'\n== 3. case dump: {eid_arg} / {uname_arg} ==')
    cur.execute("""SELECT flat_stage_index, event_index, stage_index, player_finished,
                          player_end_status, time_ms, distance_m, splits_json, received_at
                   FROM stage_runs WHERE event_id=%s AND username=%s
                   ORDER BY received_at""", (eid_arg, uname_arg))
    print('  stage_runs rows:')
    for r in cur.fetchall():
        print('   ', r)
    cur.execute("SELECT stages_json FROM club_results WHERE event_id=%s AND username=%s",
                (eid_arg, uname_arg))
    row = cur.fetchone()
    if row:
        stages = json.loads(row[0] or '[]')
        print(f'  club_results entries ({len(stages)}):')
        for i, s in enumerate(stages):
            if not isinstance(s, dict) or not s.get('time_ms'):
                continue
            sp = s.get('splits')
            segs = len(sp) if isinstance(sp, list) else None
            print(f'    pos={i} t={s.get("time_ms")}ms rs={s.get("race_status", 0)} '
                  f'percent={s.get("percent_of_stage_completed")} segs={segs} '
                  f'sum={round(sum(sp), 1) if isinstance(sp, list) and sp else None}')

conn.close()
PYEOF
