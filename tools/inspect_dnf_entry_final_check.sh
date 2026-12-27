#!/bin/bash
# Read-only probe (2026-12-27): final verification for the Filipe reply on DNF
# partial splits. Prints:
#   1. DonDiEGO66 / evt-9bccdd8e pos 41 — the full raw entry JSON (the row his
#      reply cites as proof that LO's fallback POST carried splits; check
#      submitted_at to confirm nothing has touched it since the Dec-24 POST).
#   2. Re-scan of EVERY club_results entry: any entry carrying BOTH 'splits'
#      AND a DNF shape (race_status != 0 or percent_of_stage_completed) —
#      expected: none.
#   3. The three '[0.0]' stage_runs rows with their best_times ghost siblings
#      (same user + track, ghost_data_b64 present?) to confirm the degenerate
#      ghost-decode writer.
# Usage:  python tools/vps.py --run-script tools/inspect_dnf_entry_final_check.sh
cd /opt/dr3/web || exit 1

/opt/dr3/.venv/bin/python <<'PYEOF'
import json, re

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

print('== 1. DonDiEGO66 / evt-9bccdd8e pos 41 — raw entry ==')
cur.execute("SELECT stages_json FROM club_results WHERE event_id=%s AND username=%s",
            ('evt-9bccdd8e', 'DonDiEGO66'))
row = cur.fetchone()
stages = json.loads(row[0] or '[]')
print(json.dumps(stages[41], sort_keys=True, indent=2))

print('\n== 2. entries with splits AND DNF shape (expected: none) ==')
hits = 0
cur.execute("SELECT event_id, username, stages_json FROM club_results")
for eid, uname, sj in cur.fetchall():
    if not sj:
        continue
    try:
        stages = json.loads(sj)
    except ValueError:
        continue
    for i, s in enumerate(stages):
        if not isinstance(s, dict):
            continue
        sp = s.get('splits')
        if not (isinstance(sp, list) and sp):
            continue
        rs = s.get('race_status', 0) or 0
        pct = s.get('percent_of_stage_completed')
        if rs != 0 or pct is not None:
            hits += 1
            print(f'  evt={eid} {uname} pos={i}: {json.dumps(s, sort_keys=True)}')
print(f'  ({hits} hits)')

print('\n== 3. the three [0.0] rows + best_times ghost siblings ==')
cur.execute("""SELECT event_id, username, flat_stage_index, time_ms, splits_json, received_at
               FROM stage_runs WHERE source_type='club' AND player_finished=0
                 AND splits_json IS NOT NULL ORDER BY received_at""")
for eid, uname, flat, t, sj, ts in cur.fetchall():
    print(f'  {ts} evt={eid} {uname} flat={flat} t={t}ms splits={sj}')
    # sibling best_times row for the same user on the event's stage track:
    # check whether a ghost blob was stored for this user at all recently.
    cur.execute("""SELECT COUNT(*) FROM best_times WHERE username=%s
                   AND ghost_data_b64 IS NOT NULL""", (uname,))
    n_gh = cur.fetchone()[0]
    print(f'      best_times rows with a ghost blob for {uname}: {n_gh}')

conn.close()
PYEOF
